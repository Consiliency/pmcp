"""Doctor command helpers for PMCP CLI."""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, TYPE_CHECKING, cast
from urllib.parse import urlparse

from pmcp.auth import (
    is_verified_public_auth_url,
    redact_auth_url,
    sanitize_auth_diagnostic,
    sanitize_public_auth_url,
)
from pmcp.argument_errors import plain_name
from pmcp.credential_state import (
    CONFIG_UNREADABLE,
    HELD_NAME_REASONS,
    OWN_COMMAND_LINE,
    PROJECT_CONFIGURED,
    VariableReason,
    next_step_for,
    with_next_step,
)
from pmcp.provision_gate import operator_safe
from pmcp.remote_auth import build_remote_header_env_lookup, resolve_remote_headers
from pmcp.validation import is_key_name


if TYPE_CHECKING:
    from pmcp.client.probe import ProbeReport
    from pmcp.manifest.loader import ServerConfig
    from pmcp.types import ResolvedServerConfig


async def probe_eligible_target(
    config: ResolvedServerConfig,
    *,
    timeout: float,
    project_root: Path | None,
) -> ProbeReport:
    """Resolve only the approved target, then probe a disposable effective copy."""
    from pmcp.client.probe import ProbeReport, probe_modern_server, probe_server
    from pmcp.config.loader import listed_for, missing_vars
    from pmcp.manifest.loader import (
        is_usable_credential_value,
        load_manifest,
        requires_credential,
    )
    from pmcp.secret_refs import (
        CredentialUnavailableError,
        apply_overlay,
        is_reference_shaped,
        resolve_spawn_env,
    )
    from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

    if config.modern_refusal is not None:
        return ProbeReport(config.name, "unknown", reason="unavailable")

    deadline = asyncio.get_running_loop().time() + timeout
    if config.modern_definition is not None:
        from pmcp.client.manager import _GATEWAY_INBOUND_CREDENTIALS

        if config.source not in ("user", "custom"):
            return ProbeReport(config.name, "streamable-http", reason="unavailable")
        from pmcp.env_store import credential_value
        from pmcp.secret_registry import register_secret_value

        definition = config.modern_definition
        credential = None
        if definition.credential_ref is not None:
            # Match the serving adapter: never borrow inbound gateway auth or
            # project/startup credentials for an operator-selected peer.
            if definition.credential_ref in _GATEWAY_INBOUND_CREDENTIALS:
                return ProbeReport(
                    config.name, "streamable-http", reason="credential_unavailable"
                )
            try:
                credential = credential_value(
                    definition.credential_ref, root=project_root, startup_files=False
                )
            except CredentialUnavailableError:
                credential = None
            if not credential or is_reference_shaped(credential):
                return ProbeReport(
                    config.name, "streamable-http", reason="credential_unavailable"
                )
            register_secret_value(credential)
        return await probe_modern_server(
            definition,
            credential=credential,
            timeout=max(0.0, deadline - asyncio.get_running_loop().time()),
        )
    if isinstance(config.config, LocalMcpServerConfig):
        try:
            overlay = await resolve_spawn_env(config, timeout=timeout)
        except CredentialUnavailableError:
            return ProbeReport(config.name, "stdio", reason="credential_unavailable")
        # Never mutate the loaded definition or persist the resolved credential.
        effective = LocalMcpServerConfig.model_validate(
            {**dict(config.config), "env": apply_overlay(config.config.env, overlay)}
        )
        # The loader merges manifest credentials into the runtime env slot,
        # but an absent value is not a typed lookup failure. Gate the effective
        # child env too, including the shared optional-credential predicate.
        servers = load_manifest(project_root=project_root).servers
        server = listed_for(servers.get(config.name), config)
        if (
            server is not None
            and requires_credential(server, child_env=effective.env)
            and not is_usable_credential_value(
                (effective.env or {}).get(server.env_var or ""), server.env_var or ""
            )
        ) or missing_vars(config):
            return ProbeReport(config.name, "stdio", reason="credential_unavailable")
        # dict(model) retains loader-only excluded fields; validation preserves
        # those provenance fields while checking the new effective config.
        config = ResolvedServerConfig.model_validate(
            {**dict(config), "config": effective}
        )
    return await probe_server(
        config,
        timeout=max(0.0, deadline - asyncio.get_running_loop().time()),
        project_root=project_root,
    )


def collect_remote_header_diagnostics(
    config_data: dict | None,
    project_root: Path | None = None,
) -> list[tuple[str, str, str]]:
    """Validate remote server URL/header interpolation in local config.

    ``project_root`` is the project whose ``.mcp.json`` this is (``pmcp doctor
    --project``); its headers are judged against that project's credentials,
    never the launch directory's (Consiliency/pmcp#372 round 9, grok F001).
    """
    checks: list[tuple[str, str, str]] = []

    if not isinstance(config_data, dict):
        return checks

    servers = config_data.get("mcpServers")
    if not isinstance(servers, dict):
        return checks

    env_lookup = build_remote_header_env_lookup(project_root)

    for raw_name, server_cfg in servers.items():
        if not isinstance(server_cfg, dict):
            continue
        # A `.mcp.json` key is named as the operator wrote it (D9), but
        # through `operator_safe`: a checkout's file may hold a tab, a bell or
        # an ANSI escape in it (Consiliency/pmcp#297 implementation, F001).
        server_name = operator_safe(str(raw_name))
        if server_cfg.get("type") not in {"remote", "sse", "http", "streamable-http"}:
            continue

        raw_url = server_cfg.get("url")
        if not isinstance(raw_url, str) or not raw_url.strip():
            checks.append(
                (
                    "remote",
                    "fail",
                    f"{server_name}: remote server is missing a valid url field.",
                )
            )
            continue

        # A parse failure is caught here, at the parse site: `urlparse` (and
        # `.port`) raise a ValueError whose message quotes the URL -- control
        # characters and all -- and the CLI would print it (Consiliency/pmcp#388
        # round 2, codex F001). It reads as the same fixed "is invalid" line.
        try:
            parsed = urlparse(raw_url.strip())
            _ = parsed.port
            well_formed = bool(parsed.scheme and parsed.netloc)
        except ValueError:
            well_formed = False
        if not well_formed:
            checks.append(
                (
                    "remote",
                    "fail",
                    f"{server_name}: remote url {operator_safe(sanitize_auth_diagnostic(raw_url))} is invalid. Use an absolute URL (for example https://host/sse).",
                )
            )

        for metadata_key in (
            "protected_resource_metadata_url",
            "authorization_server_metadata_url",
            "oidc_issuer_url",
            "oidc_discovery_url",
            "client_id_metadata_document_url",
        ):
            metadata_url = server_cfg.get(metadata_key)
            if not isinstance(metadata_url, str) or not metadata_url:
                continue
            try:
                safe_metadata_url = sanitize_public_auth_url(metadata_url)
            except ValueError as exc:
                checks.append(
                    (
                        "remote",
                        "warn",
                        f"{server_name}: {metadata_key} {operator_safe(redact_auth_url(metadata_url))} is invalid: {sanitize_auth_diagnostic(exc)}",
                    )
                )
            else:
                # `sanitize_public_auth_url` succeeding means the URL's form is
                # valid and its host is not a private address literal -- not
                # that pmcp knows where it points. Reporting a bare `[OK] ...
                # configured at <name>` claimed the latter (#211).
                qualifier = (
                    ""
                    if is_verified_public_auth_url(metadata_url)
                    else " (host not verified; pmcp does not resolve names)"
                )
                checks.append(
                    (
                        "remote",
                        "ok",
                        f"{server_name}: {metadata_key} configured at "
                        f"{operator_safe(safe_metadata_url)}{qualifier}.",
                    )
                )

        headers = server_cfg.get("headers")
        if not isinstance(headers, dict):
            continue

        string_headers = {
            key: value
            for key, value in headers.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        resolution = resolve_remote_headers(string_headers, env_lookup)
        for raw_header, referenced_vars in sorted(
            resolution.referenced_env_vars_by_header.items()
        ):
            header_name = operator_safe(str(raw_header))
            for raw_var in referenced_vars:
                if raw_var not in resolution.missing_env_vars:
                    continue
                var_name = plain_name(raw_var)
                unavailable = resolution.unavailable_env_vars.get(raw_var)
                if unavailable is not None:
                    # Typed, not missing: a reference in a remote header is
                    # refused (plan 3.2.7), as is an unreadable store.
                    checks.append(
                        (
                            "remote",
                            "fail",
                            f"{server_name}: header '{header_name}' uses "
                            f"{var_name}, which is refused "
                            f"(credential_unavailable: {unavailable}); the server "
                            "is not connected.",
                        )
                    )
                    continue
                checks.append(
                    (
                        "remote",
                        "warn",
                        f"{server_name}: auth=missing_auth missing_env={var_name} "
                        f"next=gateway.auth_connect(server_name='{server_name}'); "
                        f"header '{header_name}' references ${{{var_name}}}, but "
                        f"{var_name} is not set in the local environment or PMCP env stores.",
                    )
                )

        for raw_header in sorted(string_headers):
            if f"<header:{raw_header}>" in resolution.unavailable_env_vars:
                checks.append(
                    (
                        "remote",
                        "fail",
                        f"{server_name}: header '{operator_safe(raw_header)}' holds "
                        "an op:// reference, which is refused "
                        "(credential_unavailable: remote_reference_unsupported); the "
                        "server is not connected.",
                    )
                )

    return checks


def collect_policy_diagnostics(
    project_root: Path | None = None,
) -> list[tuple[str, str, str]]:
    """The policy a gateway started from here would run with.

    Loaded as the gateway loads it (``cli.resolve_env_config_and_policy``): the
    file an exported ``PMCP_POLICY`` names, else the discovered ones. A file
    that stops the gateway is a ``fail`` line here, never an exception.
    """
    import logging

    from pmcp.argument_errors import exception_text
    from pmcp.env_store import env_key_is_operator_supplied
    from pmcp.policy.policy import PolicyManager

    named = os.environ.get("PMCP_POLICY")
    explicit = (
        Path(named) if named and env_key_is_operator_supplied("PMCP_POLICY") else None
    )
    # Its log lines are for a gateway's start; the checks below say the same.
    policy_logger = logging.getLogger("pmcp.policy.policy")
    was_disabled = policy_logger.disabled
    policy_logger.disabled = True
    try:
        policy = PolicyManager(explicit, project_root=project_root)
    except Exception as exc:
        return [("policy", "fail", f"pmcp does not start: {exception_text(exc)}")]
    finally:
        policy_logger.disabled = was_disabled

    checks: list[tuple[str, str, str]] = []
    if policy.project_policy_failure is not None:
        path, reason = policy.project_policy_failure
        checks.append(
            ("policy", "warn", f"{operator_safe(str(path))} is ignored: {reason}.")
        )
    checks.extend(("policy", "warn", text) for text in policy.file_warnings)
    if policy.loaded_files:
        named_files = ", ".join(operator_safe(str(p)) for p in policy.loaded_files)
        checks.append(("policy", "ok", f"Policy in effect: {named_files}."))
    else:
        checks.append(
            ("policy", "ok", "No policy file is in effect: nothing is denied.")
        )
    return checks


def collect_project_consent_diagnostics(
    project_root: Path | None = None,
) -> list[tuple[str, str, str]]:
    """Each project file pmcp ignores until the operator approves it.

    The three files the gateway gates, found where it looks for them. The
    consent gate reads and judges each one; its content is dropped here, never
    parsed or shown, and nothing is approved (Consiliency/pmcp#365).

    With ``PMCP_POLICY`` exported by the operator the gateway reads that policy
    and looks for no project one, so approving it would change nothing.
    """
    from pmcp.env_store import (
        env_key_is_operator_supplied,
        project_scope_root,
        resolve_project_root,
    )
    from pmcp.manifest.loader import _find_project_manifest
    from pmcp.policy.policy import PROJECT_POLICY_PATHS
    from pmcp.project_consent import ProjectSourceKind, read_and_gate

    candidates: list[tuple[Path, ProjectSourceKind]] = []
    # None for the home directory: its .mcp.json is the operator's own.
    config_root = project_scope_root(project_root)
    if config_root is not None:
        candidates.append((config_root / ".mcp.json", "project_mcp_json"))
    try:
        manifest = _find_project_manifest(project_root)
    except OSError:  # .pmcp may not be searched: pmcp loads nothing from it
        manifest = None
    if manifest is not None:
        candidates.append((manifest, "project_manifest"))
    root = resolve_project_root(project_root)
    # Only the first policy file present is ever used.
    policies = [root / name for name in PROJECT_POLICY_PATHS]
    policy = next((path for path in policies if os.path.exists(path)), None)
    checks: list[tuple[str, str, str]] = []
    # As the gateway decides it (``cli.resolve_env_config_and_policy``): empty is
    # unset, and a value from a file pmcp loaded does not count.
    named_policy = os.environ.get("PMCP_POLICY")
    if policy is not None:
        if not named_policy or not env_key_is_operator_supplied("PMCP_POLICY"):
            candidates.append((policy, "project_policy"))
        elif os.path.realpath(named_policy) != os.path.realpath(policy):
            checks.append(
                (
                    "trust",
                    "ok",
                    f"{operator_safe(str(policy))} is not used: PMCP_POLICY names "
                    "the policy in this environment.",
                )
            )

    for path, kind in candidates:
        # Regular files only: reading a fifo would wait for a writer.
        if not os.path.isfile(path):
            continue
        _content, decision = read_and_gate(path, kind, project_root=root)
        if decision.allowed:
            continue
        named = operator_safe(str(path))
        if decision.reason == "unreadable":
            message = f"{named} is ignored: pmcp could not read it."
        else:
            why = (
                "it changed since you approved it"
                if decision.reason == "content_changed"
                else "it is not approved"
            )
            message = (
                f"{named} is ignored: {why}. Review it, then run: "
                f"{decision.remediation}"
            )
        checks.append(("trust", "warn", message))
    if all(level == "ok" for _area, level, _message in checks):
        checks.append(("trust", "ok", "No project file is waiting for approval."))
    return checks


def _reference_shaped(value: object) -> bool:
    """Does ``value`` look like a 1Password secret reference (``op://``)?

    Leading ASCII whitespace is ignored and the scheme is matched in any case
    (Consiliency/pmcp#487 plan 3.3): ``" OP://v/i/f"`` counts.
    """
    return isinstance(value, str) and value.lstrip(" \t\r\n\f\v").lower().startswith(
        "op://"
    )


def _not_opt_in_able(value: object) -> str:
    """A note for an own-env ``op://`` value outside pmcp's grammar (plan 3.3)."""
    from pmcp.secret_refs import parse_reference

    if not isinstance(value, str) or parse_reference(value) is not None:
        return ""
    return (
        " It is not in the form pmcp resolves: a server that opts in is refused "
        "with it (reference_unsupported)."
    )


def _manifest_name(name: object) -> str:
    from pmcp.manifest.loader import entry_log_name

    return entry_log_name(name, manifest_derived=True)


def _overlay_opts_in(server: object) -> bool:
    """Does this manifest entry opt in, as a spawn decides it (plan 3.2.4)?"""
    from pmcp.config.loader import _OPERATOR_MANIFEST_ORIGINS

    return bool(getattr(server, "resolve_secret_refs", False)) and (
        getattr(server, "entry_origin", None) in _OPERATOR_MANIFEST_ORIGINS
    )


def collect_config_entry_diagnostics(
    project_root: Path | None = None, custom_config_path: Path | None = None
) -> list[tuple[str, str, str]]:
    """The entries of the MCP config files that pmcp cannot use, with what is
    wrong, and the names that start nothing until a file is edited.

    Fixed words about each, never a value (``McpConfigFile.unusable_entries``).
    """
    from pmcp.config.loader import (
        config_file_says_nothing,
        config_source_unusable,
        load_config_sources,
        load_configs,
        load_disabled_auto_start,
        load_enabled_auto_start,
        load_provisioned_registry,
        mixes_command_lines,
    )
    from pmcp.env_store import CredentialUnavailableError, credential_value
    from pmcp.manifest.loader import credential_lookup_keys
    from pmcp.secret_refs import url_failure

    def stored(key: str) -> bool:
        try:
            return bool(credential_value(key, root=project_root))
        except CredentialUnavailableError:
            return False

    checks: list[tuple[str, str, str]] = []
    for source in load_config_sources(
        project_root=project_root, custom_config_path=custom_config_path
    ):
        if source.source == "custom" and not source.exists and not source.error:
            # Only a file the operator named: the others need not be there.
            checks.append(
                (
                    "config",
                    "warn",
                    f"The config {operator_safe(str(source.path))} that PMCP_CONFIG "
                    "names does not exist, so none of its servers are loaded. "
                    "Correct the path, or unset PMCP_CONFIG.",
                )
            )
        if config_source_unusable(source) and not config_file_says_nothing(source.path):
            checks.append(
                (
                    "config",
                    "fail",
                    f"The {source.source} config {operator_safe(str(source.path))} "
                    "cannot be read or parsed, so none of its servers are loaded.",
                )
            )
        for name, problem in sorted(
            (source.config.unusable_entries if source.config else {}).items()
        ):
            checks.append(
                (
                    "config",
                    "warn",
                    f"{operator_safe(name)}: the entry in the {source.source} config "
                    f"{operator_safe(str(source.path))} is not used: {problem}.",
                )
            )
    held: dict[str, list[str]] = {}
    configs = load_configs(
        project_root=project_root, custom_config_path=custom_config_path
    )
    # A catalog server without an address: said only to somebody who uses it.
    used = set(load_provisioned_registry()) | (
        load_enabled_auto_start(project_root, custom_config_path=custom_config_path)
        - load_disabled_auto_start(project_root, custom_config_path=custom_config_path)
    )
    own = {config.name for config in configs}
    for name, server in _manifest_servers(project_root).items():
        reason = url_failure(server.url)
        if name not in own and mixes_command_lines(server):
            held[name] = [OWN_COMMAND_LINE, _manifest_name(name)]
        if reason is None or name in own:
            continue
        if name in used or any(map(stored, credential_lookup_keys(server))):
            held[name] = [reason, _manifest_name(name)]
    for config in configs:
        reason = config.credential_unavailable
        if reason in HELD_NAME_REASONS:
            # One unreadable file holds many names, for one reason.
            group = reason if reason == CONFIG_UNREADABLE else config.name
            held.setdefault(group, [reason]).append(operator_safe(config.name))
    for reason, *names in held.values():
        checks.append(
            (
                "config",
                "fail",
                f"{', '.join(names)}: not started (credential_unavailable: "
                f"{reason}). {next_step_for(reason)}",
            )
        )
    return checks


def collect_credential_diagnostics(
    project_root: Path | None = None,
) -> list[tuple[str, str, str]]:
    """Credential-layer checks for ``pmcp doctor`` (Consiliency/pmcp#487 P1).

    Names only, never a value:

    * the user store exists but cannot be read (every lookup that reaches it
      answers ``credential_unavailable``, reason ``store_unreadable``);
    * a manifest runtime ``env_var`` (``API_TOKEN``) set in pmcp's environment
      from OUTSIDE pmcp and not a user-store name: pmcp strips only
      user-store names and keys it loaded, so every server that is not in
      its catalog inherits that value;
    * every ``op://`` value and every ``OP_*`` key in a server's own ``env``,
      by server and config source, and every credential lookup that answers
      with an ``op://`` value, by server and layer;
    * a credential held in more than one place -- a legacy key next to its
      namespaced key, or one key in several layers -- so deleting one entry
      is not mistaken for revoking the credential;
    * how many tenant stores are too large to check for such a duplicate.
    """
    from pmcp.config.loader import (
        listed_for,
        load_config_sources,
        load_configs,
        main_key_lookup,
        may_hide_op_path,
    )
    from pmcp.env_store import (
        TENANT_SCAN_MAX_BYTES,
        CredentialUnavailableError,
        credential_layers,
        environment_holds,
        operator_managed_secret_keys,
        tenant_store_names,
        user_store_state,
    )
    from pmcp.manifest.loader import (
        credential_lookup_keys,
        own_overlay_key,
        credential_name,
        generic_env_var,
        load_manifest,
    )

    checks: list[tuple[str, str, str]] = []

    if user_store_state() == "unreadable":
        checks.append(
            (
                "credentials",
                "fail",
                "The user store ~/.config/pmcp/pmcp.env exists but cannot be read: "
                "every server whose credential lookup reaches it reports "
                "credential_unavailable (store_unreadable) and is not started. "
                "Its contents are unknown, so the duplicate-credential checks "
                "below cannot see it. Make it a readable regular file (mode 0600).",
            )
        )

    try:
        manifest = (
            load_manifest()
            if project_root is None
            else load_manifest(project_root=project_root)
        )
        servers = dict(manifest.servers)
    except Exception as exc:
        checks.append(
            (
                "credentials",
                "warn",
                f"Manifest unavailable for credential checks ({type(exc).__name__}).",
            )
        )
        servers = {}

    configured = {c.name: c for c in load_configs(project_root=project_root)}
    counted = {n: listed_for(s, configured.get(n)) for n, s in servers.items()}
    servers = {name: server for name, server in counted.items() if server is not None}
    user_names = operator_managed_secret_keys()
    leaking: dict[str, list[str]] = {}
    stored_only: set[str] = set()
    for name, server in sorted(servers.items()):
        env_var = credential_name(server)
        if env_var and generic_env_var(server):
            stored_only.add(env_var)
        if (
            isinstance(env_var, str)
            and environment_holds(env_var) == "external"
            and env_var not in user_names
        ):
            leaking.setdefault(env_var, []).append(_manifest_name(name))
    for env_var, names in sorted(leaking.items()):
        checks.append(
            (
                "credentials",
                "warn",
                f"{plain_name(env_var)} (the "
                f"{'stored key' if env_var in stored_only else 'runtime variable'} of "
                f"{', '.join(names)}) "
                "is set in pmcp's environment from outside pmcp and is not a "
                "user-store name, so every server that is not in pmcp's catalog "
                "inherits it. Store it "
                "with `pmcp secrets set` and remove it from the launcher's "
                "environment (EnvironmentFile=, a sourced file, the shell).",
            )
        )

    # Own env, by server and config source; and, in the order ``load_configs``
    # reads them, whether ``op_path`` is known (Consiliency/pmcp#501).
    op_path_decided = False
    for source in load_config_sources(project_root=project_root):
        config = source.config
        if source.source != "project" and not op_path_decided:
            if config is not None and config.op_path:
                op_path_decided = True
            elif may_hide_op_path(source.path, config):
                op_path_decided = True
                checks.append(
                    (
                        "credentials",
                        "fail",
                        f"The {source.source} config "
                        f"{operator_safe(str(source.path))} cannot be read or "
                        "parsed, so the op_path it may set is unknown: every op:// "
                        "reference is refused (credential_unavailable: "
                        "op_path_unknown). Fix the file, then run gateway.refresh.",
                    )
                )
        if config is None or not config.mcpServers:
            continue
        for raw_name, server_config in sorted(config.mcpServers.items()):
            env = getattr(server_config, "env", None) or {}
            for key, value in sorted(env.items()):
                what: str | None = None
                if _reference_shaped(value):
                    what = "an op:// value"
                elif isinstance(key, str) and key.upper().startswith("OP_"):
                    what = "an OP_* key"
                if what is None:
                    continue
                opted_in = bool(
                    getattr(server_config, "resolve_secret_refs", False)
                ) and source.source in ("user", "custom")
                checks.append(
                    (
                        "credentials",
                        "warn",
                        f"{operator_safe(str(raw_name))}: env {plain_name(key)} is "
                        f"{what} in the {source.source} config; "
                        + (
                            "the server opts in (resolve_secret_refs), so pmcp "
                            "resolves op:// values and refuses OP_* keys."
                            if opted_in
                            else "pmcp passes it to the server verbatim."
                        )
                        + (_not_opt_in_able(value) if _reference_shaped(value) else ""),
                    )
                )
    for name, server in sorted(servers.items()):
        extra_env = getattr(server, "extra_env", None) or {}
        for key, value in sorted(extra_env.items()):
            what = None
            if _reference_shaped(value):
                what = "an op:// value"
            elif isinstance(key, str) and key.upper().startswith("OP_"):
                what = "an OP_* key"
            if what is None:
                continue
            checks.append(
                (
                    "credentials",
                    "warn",
                    f"{_manifest_name(name)}: env {plain_name(key)} is {what} in "
                    "the manifest or an overlay; "
                    + (
                        "the server opts in (resolve_secret_refs), so pmcp "
                        "resolves op:// values and refuses OP_* keys."
                        if _overlay_opts_in(server)
                        else "pmcp passes it to the server verbatim."
                    )
                    + (_not_opt_in_able(value) if _reference_shaped(value) else ""),
                )
            )

    # Credential lookups: references, and credentials held more than once.
    # Each tenant store is read here, once for the whole run
    # (Consiliency/pmcp#498).
    tenants = tenant_store_names(project_root)
    if tenants.too_large:
        checks.append(
            (
                "credentials",
                "warn",
                f"{len(tenants.too_large)} tenant store file(s) under .pmcp/tenants are "
                f"larger than {TENANT_SCAN_MAX_BYTES} bytes and were not read: the "
                "duplicate-credential checks below cannot see them.",
            )
        )
    decided = _decided_by_a_project(servers, configured)
    for name, server in sorted(servers.items()):
        keys = credential_lookup_keys(server)
        if not keys or own_overlay_key(server, decides=name in decided) is not None:
            continue
        label = _manifest_name(name)
        layers = {
            key: credential_layers(key, root=project_root, tenants=tenants)
            for key in keys
        }
        by_project = decided.get(name)
        if name in decided and by_project is None:
            continue  # its entry sets the key: nothing is looked up
        find = main_key_lookup(keys, by_project, project_root)
        for key in keys:
            first = layers[key][0] if layers[key] else "unknown"
            try:
                value = find(key)
            except CredentialUnavailableError as exc:
                # A refused reference (or an unreadable store) is reported by
                # name, layer and reason, never dropped (plan 3.2.2,
                # #499 r1 F3).
                checks.append(
                    (
                        "credentials",
                        "fail",
                        f"{label}: credential {plain_name(key)} is unavailable "
                        f"(credential_unavailable: {exc.reason}; layer: {first}); "
                        "the server is not started.",
                    )
                )
                break
            if value is not None:
                if _reference_shaped(value):
                    trusted = getattr(value, "source", "") == "user_store"
                    checks.append(
                        (
                            "credentials",
                            "ok" if trusted else "fail",
                            f"{label}: credential {plain_name(key)} is an op:// "
                            f"reference (from {first}); "
                            + (
                                "pmcp resolves it with the 1Password service "
                                "account for each spawn."
                                if trusted
                                else "pmcp refuses it there "
                                "(reference_not_allowed_here)."
                            ),
                        )
                    )
                break
        if by_project is not None:  # the other places do not count for it
            counts = ("environment (external)", "project files")
            layers = {k: [each for each in layers[k] if each in counts] for k in keys}
        held = [key for key in keys if layers[key]]
        if len(held) > 1:
            parts = "; ".join(
                f"{plain_name(key)} in {', '.join(layers[key])}" for key in held
            )
            checks.append(
                (
                    "credentials",
                    "warn",
                    f"{label}: a namespaced key and its legacy key are both set "
                    f"({parts}). Deleting one does not revoke the credential: pmcp "
                    "falls back to the other.",
                )
            )
        for key in held:
            if len(layers[key]) > 1:
                checks.append(
                    (
                        "credentials",
                        "warn",
                        f"{label}: {plain_name(key)} is set in more than one place "
                        f"({', '.join(layers[key])}); the first wins. Deleting it "
                        "from one place does not revoke the credential while "
                        "another still holds it.",
                    )
                )
    return checks


def collect_token_diagnostics() -> list[tuple[str, str, str]]:
    """The 1Password service-account token, for ``pmcp doctor`` (plan 3.1).

    Every path searched, in order, whether each is absent, invalid or
    usable, which one pmcp uses (the first present one decides; an invalid
    one is NOT skipped), and whether the systemd credential copy differs
    from the credstore file -- an edited credstore needs a unit restart.
    Value-free: never the token, never a digest.
    """
    from pmcp.secret_refs import token_path_report

    checks: list[tuple[str, str, str]] = []
    report = token_path_report()
    searched = [entry for entry in report if entry.get("source") != "comparison"]
    if not searched:
        return [
            (
                "secret_refs",
                "ok",
                "1Password token: no path to search (no operator home directory).",
            )
        ]
    decided = False
    for entry in searched:
        state = entry.get("state")
        path = operator_safe(str(entry.get("path")))
        source = entry.get("source")
        if decided or state == "absent":
            note = "not used" if decided and state != "absent" else state
            checks.append(
                (
                    "secret_refs",
                    "ok",
                    f"1Password token: searched {source} {path}: {note}.",
                )
            )
            continue
        decided = True
        if state == "usable":
            checks.append(
                (
                    "secret_refs",
                    "ok",
                    f"1Password token: using {source} {path} (owner-only, valid).",
                )
            )
        else:
            checks.append(
                (
                    "secret_refs",
                    "fail",
                    f"1Password token: {source} {path} exists but is invalid "
                    "(token_invalid: it must be a regular file you own, mode 0600 "
                    "or 0400, not a symlink, starting ops_); op:// references "
                    "fail and later paths are not tried.",
                )
            )
    if not decided:
        checks.append(
            (
                "secret_refs",
                "ok",
                "1Password token: none found (op_not_configured); op:// "
                "references cannot be resolved.",
            )
        )
    if not any(entry.get("source") == "systemd_credential" for entry in searched):
        # Not silence that reads as "the copies match" (#499 r2 R2-N2):
        # systemd sets CREDENTIALS_DIRECTORY only inside the unit.
        checks.append(
            (
                "secret_refs",
                "ok",
                "1Password token: the systemd credential copy is not visible from "
                "this process ($CREDENTIALS_DIRECTORY is set only inside the "
                "unit), so it cannot be compared with the credstore file here; "
                "restart the unit after editing the credstore file.",
            )
        )
    for entry in report:
        if entry.get("source") == "comparison" and entry.get(
            "systemd_and_credstore_differ"
        ):
            checks.append(
                (
                    "secret_refs",
                    "warn",
                    "1Password token: the systemd credential copy differs from the "
                    "credstore file; systemd copies it when the unit starts, so "
                    "restart the unit after editing the credstore file.",
                )
            )
    return checks


def _manifest_servers(project_root: Path | None) -> dict[str, Any]:
    from pmcp.manifest.loader import load_manifest

    try:
        manifest = (
            load_manifest()
            if project_root is None
            else load_manifest(project_root=project_root)
        )
    except Exception:  # noqa: BLE001 - collect_credential_diagnostics reports it
        return {}
    return dict(manifest.servers)


#: What a lookup's answering layer is called here (``SourcedValue.source``).
_SOURCE_LABELS = {
    "environment": "environment (external)",
    "home_dotenv": "environment (home_dotenv)",
    "auth_connect_project": "environment (auth_connect_project)",
    "user_store": "user store",
    "interpolated": "user store (interpolated)",
    "project_files": "project files",
}


def _decided_by_a_project(
    servers: Mapping[str, ServerConfig],
    configured: Mapping[str, ResolvedServerConfig],
) -> dict[str, ResolvedServerConfig | ServerConfig | None]:
    """The servers that do not get a key the user stored (``project_decides``), with
    what says so: ``None`` for an entry whose key is not looked up."""
    from pmcp.config.loader import project_decides

    found: dict[str, ResolvedServerConfig | ServerConfig | None] = {
        name: server
        for name, server in servers.items()
        if name not in configured and project_decides(server)
    }
    for name, config in configured.items():
        if config.project_decides:
            found[name] = config if config.credential_lookup else None
    return found


def collect_credential_sources(
    project_root: Path | None = None,
) -> list[tuple[str, str, str]]:
    """Per server: where its credential comes from and what it is (plan 3.10).

    The layer that answers the lookup, and the class of what it holds -- a
    plain value, an ``op://`` reference (and whether by id or by name), an
    unsupported reference, or a typed refusal. Names only, never a value or a
    reference's text. Servers whose credential is nowhere are not listed.
    """
    from pmcp.cli_commands.migrate_op import reference_is_id_based
    from pmcp.config.loader import (
        NOT_BESIDE_YOURS,
        has_further_vars,
        listed_for,
        load_configs,
        main_key_lookup,
        manifest_server_to_config,
        missing_vars,
        mixes_command_lines,
        only_keys_from_project,
        project_decides,
        var_hint,
        was_looked_up,
        withheld_beside_project,
        withheld_hint,
    )
    from pmcp.env_store import (
        CredentialUnavailableError,
        SourcedValue,
        TenantStoreNames,
        credential_as_set,
        credential_layers,
    )
    from pmcp.manifest.loader import (
        credential_lookup_keys,
        is_usable_credential_value,
        own_overlay_key,
    )
    from pmcp.secret_refs import parse_reference, source_is_trusted

    checks: list[tuple[str, str, str]] = []

    def described(value: SourcedValue, key: str) -> tuple[str, str]:
        """The level and the class of what a lookup found."""
        if not is_usable_credential_value(value, key):
            return "warn", "blank or an unfilled placeholder, which is no key"
        if not _reference_shaped(value):
            return "ok", "a plain value"
        if not source_is_trusted(value.source):
            return "fail", (
                "an op:// reference, refused there "
                "(credential_unavailable: reference_not_allowed_here)"
            )
        if parse_reference(str(value)) is None:
            return "fail", (
                "an op:// reference, refused "
                "(credential_unavailable: reference_unsupported)"
            )
        if reference_is_id_based(str(value)):
            return "ok", "an op:// reference (id-based)"
        return "ok", (
            "an op:// reference (name-based: about three 1Password "
            "reads per lookup; prefer vault and item ids)"
        )

    # Nothing starts under these, whatever the credential is.
    configured = {c.name: c for c in load_configs(project_root=project_root)}
    held = {
        config.name
        for config in configured.values()
        if config.credential_unavailable in HELD_NAME_REASONS
    }
    for name, server in sorted(_manifest_servers(project_root).items()):
        config = configured.get(name)
        server = listed_for(server, config)
        if server is None or (config is None and mixes_command_lines(server)):
            continue
        decides = config.project_decides if config else project_decides(server)
        if name in held or own_overlay_key(server, decides=decides) is not None:
            continue
        try:
            if config is None and (decides or has_further_vars(name)):
                config = manifest_server_to_config(server, project_root)
            failed = config and config.credential_unavailable
        except CredentialUnavailableError as exc:
            failed = exc.reason
        answered = from_project = False
        keys = credential_lookup_keys(server)
        find = main_key_lookup(keys, config or server, project_root)
        only_keys = only_keys_from_project(config or server, project_root)
        if decides and config and config.credential_lookup is None and not failed:
            keys = []  # the entry sets the key: nothing is looked up
        # What it would get instead is said below.
        for key in () if failed == PROJECT_CONFIGURED else keys:
            if answered:
                break
            try:
                value = (
                    cast("SourcedValue | None", find(key))
                    if decides and (is_key_name(key) or not only_keys)
                    else credential_as_set(key, root=project_root)
                )
            except CredentialUnavailableError as exc:
                level, what = "fail", f"credential_unavailable ({exc.reason})"
                # Nothing answered: the first layer a server's lookup reads
                # (a tenant's store answers only that tenant's headers, so no
                # tenant file is read for it).
                where = next(
                    iter(
                        credential_layers(
                            key, root=project_root, tenants=TenantStoreNames()
                        )
                    ),
                    "user store" if exc.reason == "store_unreadable" else "unknown",
                )
            else:
                if value is None:
                    continue
                if only_keys and value.strip() and find(key) is None:
                    text = f"{_manifest_name(name)}: {plain_name(key)}"
                    text = f"{text}: {NOT_BESIDE_YOURS}."
                    checks.append(("credential-source", "warn", text))
                    continue
                where = _SOURCE_LABELS.get(value.source, "unknown")
                level, what = described(value, key)
                from_project = value.source == "project_files"
            checks.append(
                (
                    "credential-source",
                    level,
                    f"{_manifest_name(name)}: {plain_name(key)} from {where}: {what}.",
                )
            )
            if level != "warn":
                answered = True  # the lookup goes on after what is no key
        # What the server really gets of its further variables, as the loader says.
        if isinstance(failed, VariableReason):
            text = f"{_manifest_name(name)}: {failed.variable}"
            why = with_next_step(f"credential_unavailable ({failed})", failed)
            checks.append(("credential-source", "fail", f"{text}: {why}"))
        if config is None and from_project:
            with contextlib.suppress(CredentialUnavailableError):
                config = manifest_server_to_config(server, project_root)
        if config is None:
            continue
        if not failed and (left := withheld_beside_project(config, project_root)):
            text = f"{_manifest_name(name)} {withheld_hint(config, left)}."
            checks.append(("credential-source", "warn", text))
        missing = missing_vars(config) if answered and not failed else []
        for key in config.further_vars:
            level, text = "ok", f"{_manifest_name(name)}: {key}"
            found = (getattr(config.config, "env", None) or {}).get(key)
            if (unused := config.unused_vars.get(key)) is not None:
                level, text = "warn", f"{text}: {unused}."
            elif failed and (found is None or key == getattr(failed, "variable", "")):
                continue  # not known, or reported above
            elif found is None:
                if key in missing or name not in configured:
                    continue
                text = f"{text}: not set."
            elif not was_looked_up(config, key):
                text = f"{text} from the server's definition."
            else:
                source = config.credential_sources[key]
                level, what = described(SourcedValue(found, source), key)
                where = _SOURCE_LABELS.get(source, "unknown")
                text = f"{text} from {where}: {what}."
            checks.append(("credential-source", level, text))
        for key in missing:
            needs = f"{_manifest_name(name)} does not start without {key}"
            text = f"{needs}. {var_hint(config, key)}"
            checks.append(("credential-source", "warn", text))
    return checks


def collect_exported_keys(
    project_root: Path | None = None, custom_config_path: Path | None = None
) -> list[tuple[str, str, str]]:
    """Which exported keys the servers in use do not get. That is as it should be, so it
    is never a warning. It reads again what the checks before it read, so it logs nothing."""
    import logging

    from pmcp.config.loader import load_configs, turned_on
    from pmcp.env_store import resolve_project_root
    from pmcp.exported_keys import doctor_lines
    from pmcp.manifest.loader import load_manifest

    log = logging.getLogger("pmcp")
    level = log.level
    log.setLevel(logging.CRITICAL + 1)
    try:
        root = resolve_project_root(project_root)
        configs = load_configs(project_root=root, custom_config_path=custom_config_path)
        servers = load_manifest(project_root=root).servers
        on = turned_on(root, custom_config_path)
        lines = doctor_lines(configs, servers, on, root)
    except Exception:  # noqa: BLE001 - the other checks say what is wrong
        return []
    finally:
        log.setLevel(level)
    return [("exported-keys", "ok", line) for line in lines]


_TOKEN_STATES = frozenset(
    {"usable", "op_not_configured", "token_invalid", "platform_unsupported"}
)
_TOKEN_SOURCES = frozenset({"systemd_credential", "credstore", "pmcp_config"})


def collect_gateway_secret_refs(
    health: dict[str, Any] | None,
) -> list[tuple[str, str, str]]:
    """The serving gateway's ``secret_refs`` capability and token state.

    From its ``/health`` answer (which pmcp does not authenticate): only known
    enum values are shown, whatever the answer holds. ``None``: nothing
    answered, or the gateway URL is one that pmcp does not ask.
    """
    from pmcp.cli_commands.secrets import PROXY_LOGIN, queried_gateway_url
    from pmcp.secret_refs import SECRET_REFS_CAPABILITY

    diagnostics = (health or {}).get("gateway_diagnostics")
    report = diagnostics.get("secret_refs") if isinstance(diagnostics, dict) else None
    if not isinstance(diagnostics, dict) or not isinstance(report, dict):
        if health is not None:
            why = f"{PROXY_LOGIN}, or what answered is not a pmcp with op:// references"
        elif queried_gateway_url() is None:
            why = "the gateway URL is not usable, so no gateway was asked"
        else:
            why = "nothing answered there"
        return [
            (
                "secret_refs",
                "ok",
                f"Gateway: /health gave no secret_refs report ({why}).",
            )
        ]
    capabilities = diagnostics.get("capabilities")
    capable = (
        isinstance(capabilities, list)
        and SECRET_REFS_CAPABILITY in capabilities
        and report.get("capable") is True
    )
    state = report.get("token_state")
    source = report.get("token_source")
    shown_state = _enum(state, _TOKEN_STATES, "unknown")
    shown_source = _enum(source, _TOKEN_SOURCES, "none")
    detail = f"token {shown_state}, source {shown_source}"
    loaded = report.get("store_names_from_environment")
    if isinstance(loaded, int) and not isinstance(loaded, bool) and loaded > 0:
        detail += (
            f"; {loaded} user-store name(s) arrived through its environment "
            "(EnvironmentFile= or a sourced file)"
        )
    return [
        (
            "secret_refs",
            "ok",
            "Gateway: "
            + (
                "reports secret_refs"
                if capable
                else "does not report secret_refs, so `pmcp secrets set NAME op://...` "
                "and `pmcp secrets migrate-op` refuse to write references"
            )
            + f" ({detail}).",
        )
    ]


def _enum(value: object, allowed: frozenset[str], other: str) -> str:
    """``value`` when it is one of ``allowed``, else ``other``."""
    return value if isinstance(value, str) and value in allowed else other


async def collect_resolution_diagnostics(
    project_root: Path | None = None, custom_config_path: Path | None = None
) -> list[tuple[str, str, str]]:
    """``pmcp doctor --resolve``: look up every reference pmcp would resolve.

    What a spawn would resolve (``secret_refs.spawn_plan``) for every
    configured server and every other manifest server, each distinct
    reference once, through the resolver -- so at most its two ``op``
    processes at a time, within a bounded total. Each result is ``resolved``
    or a typed reason; the value is discarded at once and never shown.
    """
    from pmcp.cli_commands.migrate_op import resolution_deadline
    from pmcp.config.loader import load_configs, manifest_server_to_config
    from pmcp.secret_refs import (
        CredentialUnavailableError,
        read_service_account_token,
        reference_fingerprint,
        resolve_reference,
        spawn_plan,
    )

    wanted: dict[str, list[str]] = {}

    def add(label: str, config: Any) -> None:
        try:
            plan = spawn_plan(config)
        except CredentialUnavailableError:
            return  # a static refusal: plain `pmcp doctor` reports it
        for key, reference in sorted(plan.to_resolve.items()):
            wanted.setdefault(reference, []).append(f"{label}: {plain_name(key)}")

    configured: set[str] = set()
    for config in load_configs(
        project_root=project_root, custom_config_path=custom_config_path
    ):
        configured.add(config.name)
        add(operator_safe(config.name), config)
    for name, server in sorted(_manifest_servers(project_root).items()):
        if name in configured:
            continue
        try:
            manifest_config = manifest_server_to_config(server, project_root)
        except CredentialUnavailableError:
            continue
        except Exception:  # noqa: BLE001 - an unusable entry is not started either
            continue
        add(_manifest_name(name), manifest_config)

    if not wanted:
        return [("resolve", "ok", "No op:// reference pmcp would resolve.")]
    try:
        read_service_account_token()
    except CredentialUnavailableError as exc:
        # Static: no op process for any reference.
        return [
            (
                "resolve",
                "fail",
                f"{len(wanted)} reference(s) not looked up: the 1Password token is "
                f"not usable from this command ({exc.reason}).",
            )
        ]
    deadline = resolution_deadline(len(wanted))

    async def one(reference: str) -> str | None:
        try:
            await resolve_reference(reference, deadline)
        except CredentialUnavailableError as exc:
            return exc.reason
        return None

    references = list(wanted)
    reasons = await asyncio.gather(*(one(reference) for reference in references))
    checks: list[tuple[str, str, str]] = []
    for reference, reason in zip(references, reasons):
        shown = reference_fingerprint(reference)
        for label in wanted[reference]:
            checks.append(
                (
                    "resolve",
                    "ok" if reason is None else "fail",
                    f"{label}: reference {shown} "
                    + (
                        "resolved."
                        if reason is None
                        else f"failed (credential_unavailable: {reason})."
                    ),
                )
            )
    return checks
