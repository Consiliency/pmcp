"""Secrets command handlers for PMCP CLI."""

from __future__ import annotations

import argparse
import contextlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, urlsplit

from pmcp.config.loader import (
    configured_requires_credential,
    exported_lines,
    is_held_back,
    load_configs,
    load_disabled_auto_start,
    load_enabled_auto_start,
    load_provisioned_registry,
    manifest_server_to_config,
    manifest_servers_in_use,
    missing_vars,
    only_keys_from_project,
    project_decides,
    var_hint,
    was_looked_up,
    withheld_beside_project,
    withheld_hint,
)
from pmcp.credential_state import HELD_NAME_REASONS, next_step_for
from pmcp.display import display_safe
from pmcp.env_store import (
    CredentialUnavailableError,
    check_store_write,
    copyable_from_repository,
    resolve_project_root,
    credential_lookup,
    environment_holds,
    passes_exported,
    read_store,
    read_store_for_update,
    resolve_scope_path,
    scope_confinement,
    scope_store_name,
    scope_write_lock,
    store_refusal,
    set_env_value,
    validate_env_entry,
    validate_env_var_name,
    write_env_file,
)
from pmcp.manifest.loader import (
    child_credential_names,
    credential_lookup_keys,
    credential_storage_key,
    is_usable_credential_value,
    load_manifest,
)
from pmcp.package_approvals import list_package_approvals
from pmcp.package_keys import (
    describe_storage_name,
    is_package_key_name,
    looks_like_a_key,
    storage_name,
)
from pmcp.remote_auth import collect_remote_header_env_vars
from pmcp.secret_refs import is_reference_shaped
from pmcp.server_approvals import server_approvals
from pmcp.trust_store import TrustStoreError
from pmcp.types import (
    LocalMcpServerConfig,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
)
from pmcp.validation import (
    discovered_env_var_allowed,
    discovered_env_var_refusal_reason,
    is_valid_package_name,
)


def _mask(value: str) -> str:
    """Return a redacted representation for secret values."""
    if not value:
        return ""
    return "*" * min(8, len(value))


def manifest_secret_metadata(server: Any) -> tuple[dict[str, object], set[str]]:
    """A manifest server's auth metadata and remote-header env keys.

    The per-server half of ``_extract_required_keys``, shared with the overlay
    check so an entry it would fail on is skipped at parse time
    (Consiliency/pmcp#342 rev 4).
    """
    metadata: dict[str, object] = {
        key: value
        for key, value in {
            "protected_resource_metadata_url": server.protected_resource_metadata_url,
            "authorization_server_metadata_url": server.authorization_server_metadata_url,
            "oidc_issuer_url": server.oidc_issuer_url,
            "oidc_discovery_url": server.oidc_discovery_url,
            "client_id_metadata_document_url": server.client_id_metadata_document_url,
            "declared_scopes": server.declared_scopes,
            "supports_url_elicitation": server.supports_url_elicitation,
        }.items()
        if value
    }
    return metadata, set(collect_remote_header_env_vars(server.headers))


def _manifest_for(project_root: Path | None) -> Any:
    """``load_manifest`` for ``project_root``; ``None`` is the served project.

    The project overlay follows the same root as the credentials
    (Consiliency/pmcp#372 round 12). With no project the call stays
    ``load_manifest()``, which reads the served project's overlay.
    """
    if project_root is None:
        return load_manifest()
    return load_manifest(project_root=project_root)


def _is_looked_up(config: ResolvedServerConfig, name: str) -> bool:
    """Is ``name`` a variable that pmcp looks up for the server?"""
    own = config.credential_lookup
    return name in config.further_vars or (own is not None and name in own.fills)


def _empty_value_hint(name: str) -> str:
    shown = display_safe(name)
    return (
        f'gets {shown} empty: its env has "{shown}": "", and {shown} is not exported '
        "where you run this command. Write the value there, or leave the line out if "
        f"the server does not need it. If the line is to keep a {shown} that is exported "
        "where pmcp starts away from the server, nothing is missing"
    )


def servers_in_use(
    configs: list[ResolvedServerConfig], root: Path, custom: Path | None
) -> tuple[list[ResolvedServerConfig], dict[str, str]]:
    """``configs``, and the catalog's servers without an entry there that the user
    turned on (in ``autoStart``, provisioned or allowed) or a project configures, and
    that have their key. Then why the others of these start nothing: held, or a value
    cannot be read."""
    used = load_enabled_auto_start(project_root=root, custom_config_path=custom)
    used = used - load_disabled_auto_start(project_root=root, custom_config_path=custom)
    used |= set(load_provisioned_registry())
    with contextlib.suppress(Exception):  # an unreadable list allows nothing
        used |= set(server_approvals(project_root=root))
    found = list(configs)
    failed: dict[str, str] = {}
    with contextlib.suppress(Exception):
        servers = _manifest_for(root).servers
        used |= {name for name, server in servers.items() if project_decides(server)}
        for name in sorted(used & servers.keys() - {c.name for c in configs}):
            try:
                config = manifest_server_to_config(servers[name], root)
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


def _extract_required_keys(
    project_root: Path,
    configs: list[ResolvedServerConfig] | None = None,
    custom_config_path: Path | None = None,
) -> tuple[
    list[str], dict[str, list[str]], dict[str, dict[str, object]], dict[str, str]
]:
    """Extract required env keys from discovered MCP server configs.

    Returns (all_keys, per_server, auth_metadata, credential_fallbacks) where
    credential_fallbacks maps a required namespaced storage key to the legacy
    runtime env_var that also satisfies it — so `pmcp secrets check` accepts a
    credential stored under either the namespaced secret_key or the legacy key.

    The variables in a shipped manifest entry's headers are required only while
    the operator uses that server (``manifest_servers_in_use``): pmcp ships
    many, and a key for one nobody uses is not missing.

    ``configs``: those already loaded for ``project_root`` and
    ``custom_config_path`` (the global ``-c``).
    """
    from pmcp.config.loader import (
        is_unresolved_reference,
        listed_for,
        may_need_stored_key,
    )

    if configs is None:
        configs = load_configs(
            project_root=project_root, custom_config_path=custom_config_path
        )
    auto_started = load_enabled_auto_start(
        project_root=project_root, custom_config_path=custom_config_path
    ) - load_disabled_auto_start(
        project_root=project_root, custom_config_path=custom_config_path
    )

    try:
        manifest_by_name = _manifest_for(project_root).servers
    except Exception:
        manifest_by_name = {}

    per_server: dict[str, set[str]] = {}
    all_keys: set[str] = set()
    auth_metadata_by_server: dict[str, dict[str, object]] = {}
    credential_fallbacks: dict[str, str] = {}
    for cfg in configs:
        if cfg.credential_unavailable in HELD_NAME_REASONS:
            # No key helps it; `run_secrets_check` says what does.
            continue
        if isinstance(cfg.config, RemoteMcpServerConfig):
            remote_header_keys = set(collect_remote_header_env_vars(cfg.config.headers))
            if remote_header_keys:
                per_server[cfg.name] = remote_header_keys
                all_keys.update(remote_header_keys)
            remote_metadata: dict[str, object] = {
                key: value
                for key, value in {
                    "protected_resource_metadata_url": cfg.config.protected_resource_metadata_url,
                    "authorization_server_metadata_url": cfg.config.authorization_server_metadata_url,
                    "oidc_issuer_url": cfg.config.oidc_issuer_url,
                    "oidc_discovery_url": cfg.config.oidc_discovery_url,
                    "client_id_metadata_document_url": cfg.config.client_id_metadata_document_url,
                    "declared_scopes": cfg.config.declared_scopes,
                    "supports_url_elicitation": cfg.config.supports_url_elicitation,
                }.items()
                if value
            }
            if remote_metadata:
                auth_metadata_by_server[cfg.name] = remote_metadata
            continue
        if not isinstance(cfg.config, LocalMcpServerConfig):
            continue

        manifest_server = listed_for(manifest_by_name.get(cfg.name), cfg)
        env_map = cfg.config.env or {}
        server_keys: set[str] = set()
        credential_names = (
            set(child_credential_names(manifest_server)) if manifest_server else set()
        ).union(name for name in cfg.further_vars if was_looked_up(cfg, name))

        # The credential requirement is INTRINSIC to a configured server that
        # matches a manifest api-key server — it holds whether or not a credential
        # is currently resolved into env_map. (A fresh configured entry has no env
        # until the credential is stored; deriving the requirement only from the
        # env map would falsely report "ok" for a missing credential.) Require the
        # namespaced storage key with the legacy runtime env_var as a fallback.
        credential_var: str | None = None
        if (
            manifest_server
            and may_need_stored_key(
                manifest_server, cfg, auto_started=cfg.name in auto_started
            )
            and manifest_server.env_var
            and configured_requires_credential(manifest_server, cfg)
        ):
            credential_var = manifest_server.env_var
            storage_key = credential_storage_key(manifest_server) or credential_var
            server_keys.add(storage_key)
            all_keys.add(storage_key)
            if credential_var in credential_lookup_keys(manifest_server)[1:]:
                credential_fallbacks[storage_key] = credential_var

        # Manifest-supplied non-secrets (e.g. a self-hosted base URL from
        # extra_env) are not credentials the operator must store — reported
        # missing here they'd flip `secrets check`'s ok to false for a value
        # that is already present via the manifest, not the secret store.
        # Skipped only when the configured env_map still carries the exact
        # manifest literal; a `.mcp.json` override to a different value is not
        # skipped. A `${VAR}` names nothing to store: pmcp fills in only an exported
        # variable (`run_secrets_check` lists those).
        manifest_extra_env = getattr(manifest_server, "extra_env", None) or {}

        for env_key, env_value in env_map.items():
            # Credential values are opaque, even when optional or relaxed.
            # Required credentials are listed via the storage-key mapping above.
            if env_key in credential_names:
                continue
            if (
                env_key in manifest_extra_env
                and manifest_extra_env[env_key] == env_value
            ):
                continue
            # It keeps an exported variable away from the server.
            if not env_value and environment_holds(env_key) == "external":
                continue
            # What the entry sets itself is there; no store has to hold it.
            usable = is_usable_credential_value(env_value, env_key)
            if not usable or is_unresolved_reference(cfg, env_value):
                server_keys.add(env_key)
                all_keys.add(env_key)

        if server_keys:
            per_server[cfg.name] = server_keys

    try:
        manifest_servers = list(_manifest_for(project_root).servers.values())
    except Exception:
        manifest_servers = []
    in_use = manifest_servers_in_use(
        manifest_servers,
        configs,
        project_root=project_root,
        custom_config_path=custom_config_path,
    )
    for server in manifest_servers:
        # Per server: one entry must not drop every later server's metadata
        # (Consiliency/pmcp#342 rev 4; the overlay check normally skips it first).
        try:
            manifest_metadata, header_keys = manifest_secret_metadata(server)
        except Exception:
            continue
        if manifest_metadata:
            auth_metadata_by_server.setdefault(server.name, manifest_metadata)
        if header_keys and server.name in in_use:
            per_server.setdefault(server.name, set()).update(header_keys)
            all_keys.update(header_keys)

    server_required = {
        server_name: sorted(keys) for server_name, keys in per_server.items()
    }
    return (
        sorted(all_keys),
        server_required,
        auth_metadata_by_server,
        credential_fallbacks,
    )


#: What a wrong or missing report can mean besides the gateway's own state.
PROXY_LOGIN = "a proxy there may want a login, which pmcp does not send"


class NoHealthReport(dict[str, Any]):
    """Something answered ``/health``, but not with a gateway's report. Empty
    where a report is read; ``status`` is the HTTP status, if there was one."""

    def __init__(self, status: int | None = None) -> None:
        super().__init__()
        self.status = status


#: How to write a gateway URL that pmcp refuses to read.
_URL_ENCODING = (
    "in a login, `/`, `#`, `?` and `@` must be percent-encoded, but not the `@` "
    "before the host; after the host, `@` must be written `%40`"
)


def _gateway_url_variable() -> str:
    return (
        "PMCP_GATEWAY_URL"
        if "PMCP_GATEWAY_URL" in os.environ
        else "PMCP_STATUS_SSE_URL"
    )


def unusable_gateway_url() -> str:
    """Why no gateway was asked: the variable that holds the URL, not its text."""
    return (
        f"{_gateway_url_variable()} is not a usable http(s) URL, so no gateway was "
        f"asked ({_URL_ENCODING}; pmcp does not send the login anyway)"
    )


def shown_gateway_url() -> str:
    """The configured gateway URL as ``pmcp status`` prints it: what
    ``queried_gateway_url`` lets through, with the gateway's own ``/mcp`` path
    or a note that there is another one, which can hold a token. When the URL is
    not fit to print, the variable's name."""
    from pmcp.cli import _get_gateway_url

    url = queried_gateway_url()
    if url is None:
        return f"{_gateway_url_variable()}, not shown: {_URL_ENCODING}"
    path = urlsplit(_get_gateway_url()).path
    return url.removesuffix("/health") + (
        path if path in ("", "/", "/mcp") else ", path not shown"
    )


def _may_be_a_piece_of_a_login(configured: SplitResult) -> bool:
    """Is the host of ``configured`` perhaps not a host?

    An unescaped ``/``, ``#`` or ``?`` in a login ends the netloc early: the
    ``@`` before the real host then stands after the netloc. And with that
    ``@`` percent-encoded, a login without any of the three is all taken for
    the host, where no ``%`` belongs outside an IPv6 address."""
    host = configured.netloc.rpartition("@")[2]
    if "%" in host and not host.startswith("["):
        return True
    # Known limit: a login cut that way whose own ``@`` is percent-encoded too
    # still shows its first part. An encoded ``@`` after the host is ordinary
    # (an e-mail address in a path or a query), so it refuses nothing.
    return "@" in configured.path + configured.query + configured.fragment


def queried_gateway_url() -> str | None:
    """The ``/health`` URL ``fetch_gateway_health`` asks, or ``None`` when the
    configured gateway URL is not one that can be asked.

    Fit to print: scheme, host, port and ``/health`` only. The answer is not
    authenticated, so ``pmcp secrets set`` and ``migrate-op`` say whom they
    asked (Consiliency/pmcp#501). A URL httpx cannot ask is never quoted: where
    its credentials end is unknown. Nor is one whose "host" can be a piece of
    the credential (``_may_be_a_piece_of_a_login``).
    """
    import httpx

    from pmcp.cli import _get_gateway_health_url, _get_gateway_url

    try:
        configured = urlsplit(_get_gateway_url())
        if _may_be_a_piece_of_a_login(configured):
            return None
        url = httpx.URL(_get_gateway_health_url())
        if url.scheme not in ("http", "https") or not url.host:
            return None
        return str(url.copy_with(userinfo=b"", query=None, fragment=None))
    except Exception:  # noqa: BLE001 - its text can quote the URL
        return None


async def fetch_gateway_health(timeout_s: float = 5.0) -> dict[str, Any] | None:
    """The serving gateway's ``/health`` JSON, ``None`` when nothing answered,
    or an empty ``NoHealthReport`` when what answered gave no JSON object.

    A seam: tests replace it. Never sends a credential -- not the gateway
    URL's userinfo either, which httpx would send as Basic auth: what answers
    is not known to be the operator's gateway (Consiliency/pmcp#501).
    """
    import httpx

    url = queried_gateway_url()
    if url is None:
        return None
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(timeout=timeout_s), follow_redirects=False
        ) as client:
            response = await client.get(url)
    except (httpx.ConnectError, httpx.TimeoutException):
        return None
    except Exception:  # noqa: BLE001 - an answer that is not HTTP: no report
        return NoHealthReport()
    if response.status_code != 200:
        return NoHealthReport(response.status_code)
    try:
        payload = response.json()
    except Exception:  # noqa: BLE001 - not JSON: no report
        payload = None
    return payload if isinstance(payload, dict) else NoHealthReport(200)


async def _reference_write_refusal(
    scope: str, key: str, value: str, asked: dict[str, object]
) -> str | None:
    """Why ``pmcp secrets set KEY op://...`` must not write, or ``None``.

    Consiliency/pmcp#487 plan 3.2.5: user scope only; a supported reference
    (plan 3.3); a credential name (``copy_allowed``); and the SERVING gateway
    -- never this CLI's own version -- reports ``secret_refs`` and does not
    report KEY as coming from its environment or ``~/.env`` (a reference
    written under such a name would never be the answer, or would arrive
    through an untrusted source). Value-free. ``asked`` gets the
    ``gateway_url``, once a gateway is asked.
    """
    from pmcp.env_store import copy_allowed, declared_credential_names
    from pmcp.secret_refs import parse_reference

    if scope != "user":
        return (
            "a secret reference (op://...) is written only to the user store "
            "(--scope user)"
        )
    if parse_reference(value) is None:
        return (
            "the secret reference is not in the supported form "
            "op://<vault>/<item>/[<section>/]<field> (reference_unsupported)"
        )
    try:
        declared = declared_credential_names()
    except Exception:  # noqa: BLE001
        declared = frozenset()
    if not copy_allowed(key, declared):
        return f"{key} is not a credential name a reference may be written under"
    url = queried_gateway_url()
    asked["gateway_url"] = url
    refusal = gateway_reference_refusal(await fetch_gateway_health(), key, url)
    return None if refusal is None else refusal[1]


def gateway_reference_refusal(
    health: dict[str, Any] | None, key: str, url: str | None
) -> tuple[str, str] | None:
    """``(reason, message)``: why the SERVING gateway's report does not let a
    reference be written under ``key``, or ``None``. The one gate of ``pmcp
    secrets set NAME op://...`` and ``pmcp secrets migrate-op``. Value-free.

    The limit of the gate (Consiliency/pmcp#501): the report is whatever
    answers ``/health`` at the gateway URL; pmcp does not authenticate it, so
    every message names ``url`` (``queried_gateway_url``).
    """
    from pmcp.secret_refs import SECRET_REFS_CAPABILITY

    if url is None:
        return (
            "gateway_not_capable",
            f"{unusable_gateway_url()}; nothing was written",
        )
    if health is None:
        return (
            "gateway_not_capable",
            f"nothing answered at {url}, so no gateway can confirm that it resolves "
            "references; nothing was written",
        )
    if isinstance(health, NoHealthReport):
        what = (
            "no usable HTTP answer"
            if health.status is None
            else f"HTTP {health.status}"
        )
        return (
            "gateway_not_capable",
            f"what answered at {url} gave no gateway report ({what}): {PROXY_LOGIN}, "
            "or it is not a pmcp gateway; nothing was written",
        )
    diagnostics = health.get("gateway_diagnostics")
    if not isinstance(diagnostics, dict):
        diagnostics = {}
    capabilities = diagnostics.get("capabilities")
    if not isinstance(capabilities, list):
        capabilities = []
    report = diagnostics.get("secret_refs")
    if not isinstance(report, dict):
        report = {}
    if SECRET_REFS_CAPABILITY not in capabilities or not report.get("capable"):
        return (
            "gateway_not_capable",
            f"the gateway asked at {url} does not report the secret_refs capability "
            "(it must run a pmcp that resolves references, have its "
            "service-account token, and not load pmcp.env into its "
            f"environment; or {PROXY_LOGIN}); nothing was written",
        )
    shadowed = report.get("shadowed_names")
    from_environment = report.get("store_names_from_environment_names")
    if not isinstance(shadowed, list) or not isinstance(from_environment, list):
        return (
            "gateway_names_hidden",
            f"the gateway asked at {url} does not list name origins (its /health hides "
            "them while HTTP auth is on, or when PMCP_GATEWAY_URL names an address "
            "that a gateway without a login does not serve), so it cannot confirm that "
            f"{key} is not shadowed; nothing was written",
        )
    if key in shadowed or key in from_environment:
        return (
            "name_shadowed",
            f"the gateway asked at {url} answers {key} from its environment or "
            "~/.env, which outranks the user store; remove it there first",
        )
    return None


async def _set_package_key(args: argparse.Namespace) -> dict[str, object]:
    """Store one key for an npm package that an agent found (``--package``)."""
    refusal = None
    if not is_valid_package_name(args.package):
        refusal = "--package takes the name of an npm package, without a version"
    elif args.scope != "user":
        refusal = "a key for a package is stored only in the user's store"
    elif not discovered_env_var_allowed(args.key):
        why = discovered_env_var_refusal_reason(args.key)
        refusal = f"this is not a name a package may ask a key for ({why})"
    elif (
        is_reference_shaped(args.value)
        or "${" in args.value
        or not is_usable_credential_value(args.value, args.key)
    ):
        refusal = (
            "a package that an agent found gets no secret reference (op://...), no "
            "empty or placeholder value and none with '${'; store the key itself"
        )
    answer: dict[str, object] = {"ok": False, "command": "secrets.set", "scope": "user"}
    if refusal is not None:
        return {**answer, "error": f"nothing was stored: {refusal}"}
    name = storage_name(args.package, args.key)
    path = Path(scope_store_name("user"))
    try:
        path = resolve_scope_path("user")
        validate_env_entry(name, args.value)
        check_store_write("user", path, {name: args.value})
        with scope_write_lock("user", path) as lock:
            changed = read_store_for_update("user", path).get(name) != args.value
            path = set_env_value("user", name, args.value, held=lock)
    except (OSError, ValueError) as exc:
        return {**answer, "error": store_refusal(path, exc)}
    return {
        **answer,
        "ok": True,
        "path": str(path),
        "package": args.package,
        "key": args.key,
        "changed": changed,
        "value": _mask(args.value),
    }


def _package_keys(stored: Iterable[str]) -> list[dict[str, str]]:
    """The keys stored for packages that an agent found, to show. Never a value."""
    try:
        packages = {rec.name for rec in list_package_approvals()}
    except (TrustStoreError, OSError):
        packages = set()  # `pmcp trust list-packages` says why
    return [
        {"package": package, "key": key}
        for package, key in sorted(
            describe_storage_name(name, packages)
            for name in stored
            if is_package_key_name(name)
        )
    ]


async def run_secrets_set(args: argparse.Namespace) -> dict[str, object]:
    """Set one secret in user or project PMCP env file."""
    from pmcp.env_store import is_pmcp_environment_name
    from pmcp.secret_refs import is_op_control_name

    if getattr(args, "package", None) is not None:
        return await _set_package_key(args)
    project = getattr(args, "project", None)
    path = Path(scope_store_name(args.scope))
    # ``gateway_url``, when a gateway was asked: in every answer after that.
    asked: dict[str, object] = {}
    if is_op_control_name(args.key):
        return {
            "ok": False,
            "command": "secrets.set",
            "scope": args.scope,
            "error": (
                f"{args.key} not written: the 1Password service account is "
                "configured by its credential file, never through pmcp's stores"
            ),
        }
    if is_reference_shaped(args.value or ""):
        refusal = (
            f"{args.key} is pmcp's own variable, which is never a secret reference"
            if is_pmcp_environment_name(args.key)
            else await _reference_write_refusal(args.scope, args.key, args.value, asked)
        )
        if refusal is not None:
            return {
                "ok": False,
                "command": "secrets.set",
                "scope": args.scope,
                **asked,
                "error": f"refusing to write a secret reference: {refusal}",
            }
    # The rule of `gateway.auth_connect`. (A `${NAME}` in a store is expanded,
    # and an empty value is how a key is cleared.)
    value = args.value or ""
    if value and "${" not in value and not is_usable_credential_value(value, args.key):
        return {
            "ok": False,
            "command": "secrets.set",
            "scope": args.scope,
            "error": (
                f"{args.key} not written: the value is blank or an unfilled "
                "placeholder, which is no key"
            ),
        }
    # The read sits inside the same boundary as the write, and for the project
    # store it goes through the write's confined walk: a link the write would
    # refuse is refused before anything is read (read_store_for_update).
    # ValueError too: a store that is not UTF-8, a value with a newline, an
    # invalid key -- reported, never raised (store_refusal).
    try:
        # Resolving the project root can itself be refused (`missing/../x`).
        path = resolve_scope_path(args.scope, project)
        validate_env_entry(args.key, args.value)
        check_store_write(args.scope, path, {args.key: args.value})
        with scope_write_lock(args.scope, path) as lock:
            values = read_store_for_update(args.scope, path)
            existing_value = values.get(args.key)
            changed = existing_value != args.value
            path = set_env_value(args.scope, args.key, args.value, project, held=lock)
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "command": "secrets.set",
            "scope": args.scope,
            **asked,
            "error": store_refusal(path, exc),
        }

    return {
        "ok": True,
        "command": "secrets.set",
        "scope": args.scope,
        **asked,
        "path": str(path),
        "key": args.key,
        "changed": changed,
        "value": _mask(args.value),
    }


async def run_secrets_sync(args: argparse.Namespace) -> dict[str, object]:
    """Sync secrets from one scope file to another."""
    from_scope = args.from_scope
    to_scope = args.to_scope
    project = getattr(args, "project", None)

    if from_scope == to_scope:
        return {
            "ok": False,
            "command": "secrets.sync",
            "error": "Source and target scopes must differ",
            "from_scope": from_scope,
            "to_scope": to_scope,
        }

    source_path = Path(scope_store_name(from_scope))
    target_path = Path(scope_store_name(to_scope))
    try:
        source_path = resolve_scope_path(from_scope, project)
        target_path = resolve_scope_path(to_scope, project)
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "command": "secrets.sync",
            "from_scope": from_scope,
            "to_scope": to_scope,
            "error": store_refusal(
                target_path if from_scope == "user" else source_path, exc
            ),
        }

    # Both reads go through the confined walk for a project store and sit
    # inside the reported-refusal boundary, so a leaving or non-regular store is
    # refused before it is read, never raised.
    # The SOURCE is only read, so its refusal says "read" (verb="read").
    try:
        source_values = read_store_for_update(from_scope, source_path, verb="read")
        for key in source_values:
            validate_env_var_name(key)
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "command": "secrets.sync",
            "from_scope": from_scope,
            "to_scope": to_scope,
            "error": store_refusal(source_path, exc, verb="read"),
        }
    # Secret references and the 1Password control names never move between
    # stores (Consiliency/pmcp#487 plan 3.1, 3.2.5): a reference is written
    # only by `pmcp secrets set --scope user`, behind the gateway's gate.
    from pmcp.secret_refs import is_op_control_name

    reference_refused = sorted(
        key
        for key, value in source_values.items()
        # Nor a key of a package that an agent found: only the user's store
        # counts for one.
        if is_op_control_name(key)
        or is_reference_shaped(value)
        or is_package_key_name(key)
    )
    for key in reference_refused:
        source_values.pop(key, None)

    added: list[str] = []
    updated: list[str] = []
    skipped: list[str] = []
    refused: list[str] = []

    def read_target() -> dict[str, str]:
        values = read_store_for_update(to_scope, target_path)
        for key in values:
            validate_env_var_name(key)
        return values

    def changes(values: dict[str, str]) -> dict[str, str]:
        """The entries of the source this sync writes over ``values``."""
        return {
            key: value
            for key, value in source_values.items()
            if key not in values or (values[key] != value and args.overwrite)
        }

    try:
        target_values = read_target()

        # A project store is the repository's; what it may hand to another
        # store -- the user store, which loads into pmcp's environment at every
        # start -- is decided by the same rule a lookup uses
        # (env_store.copyable_from_repository, Consiliency/pmcp#372 round 5).
        # Refused names are reported, never copied.
        if from_scope == "project":
            source_values, refused = copyable_from_repository(
                source_values, source_path.name
            )

        # The target's read-modify-write holds the user store's writer lock
        # (Consiliency/pmcp#487 plan 3.10): what another writer stored in
        # between is never overwritten from an older read.
        check_store_write(to_scope, target_path, changes(target_values))
        with scope_write_lock(to_scope, target_path) as lock:
            target_values = read_target()
            written = changes(target_values)
            for key in source_values:
                if key not in written:
                    skipped.append(key)
                elif key in target_values:
                    updated.append(key)
                else:
                    added.append(key)
            target_values.update(written)
            write_env_file(
                target_path,
                target_values,
                confine_to=scope_confinement(to_scope, target_path),
                held=lock,
            )
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "command": "secrets.sync",
            "from_scope": from_scope,
            "to_scope": to_scope,
            "error": store_refusal(target_path, exc),
        }

    return {
        "ok": True,
        "command": "secrets.sync",
        "from_scope": from_scope,
        "to_scope": to_scope,
        "source_path": str(source_path),
        "target_path": str(target_path),
        "overwrite": bool(args.overwrite),
        "added": sorted(added),
        "updated": sorted(updated),
        "skipped": sorted(skipped),
        "refused": sorted({*refused, *reference_refused}),
        "target_key_count": len(target_values),
    }


async def run_secrets_check(args: argparse.Namespace) -> dict[str, object]:
    """Check available and missing secrets for discovered config requirements."""
    project_root = resolve_project_root(getattr(args, "project", None))
    user_path = resolve_scope_path("user")
    project_path = resolve_scope_path("project", project_root)

    # The project store is confined to the project (Consiliency/pmcp#367): a
    # link out of the checkout lists no keys and satisfies no requirement.
    user_values = read_store("user")
    project_values = read_store("project", project=project_root)
    # The diagnostic answers what the runtime will do: the same lookup a running
    # pmcp uses (env_store.credential_lookup) -- the environment first, an
    # exported empty value "unavailable" -- not the stores alone
    # (Consiliency/pmcp#372 round 5; tests/test_credential_parity.py).
    # The root the runtime answers for: the --project given, else the startup
    # load's directory -- not a re-derived project root.
    lookup = credential_lookup(getattr(args, "project", None))
    # Typed answers (an unreadable user store), by key: reported as such,
    # never as "missing" and never as a traceback (Consiliency/pmcp#487).
    unavailable: dict[str, str] = {}

    def _available(key: str) -> bool:
        try:
            return bool(lookup(key))
        except CredentialUnavailableError as exc:
            unavailable[key] = exc.reason
            return False

    # Loaded once, with the global ``-c`` file, as the gateway reads it.
    custom_config_path = getattr(args, "config", None)
    configs = load_configs(
        project_root=project_root, custom_config_path=custom_config_path
    )
    (
        required_keys,
        required_by_server,
        auth_metadata_by_server,
        credential_fallbacks,
    ) = _extract_required_keys(project_root, configs, custom_config_path)
    used, failed = servers_in_use(configs, project_root, custom_config_path)
    held = {name: (reason, next_step_for(reason)) for name, reason in failed.items()}

    def _satisfied(key: str) -> bool:
        if _available(key):
            return True
        if key in unavailable:
            # The lookup stops at the first typed answer: the legacy key is
            # never consulted after it.
            return False
        fallback = credential_fallbacks.get(key)
        return bool(fallback and _available(fallback))

    # Not judged by the lookup above: a server gets these from fewer places.
    further: set[str] = set()
    for config in used:
        missing = missing_vars(config)
        own_key = config.credential_lookup
        if (
            only_keys_from_project(config, project_root)
            and own_key
            and not {*own_key.fills} & {*config.credential_sources}
        ):
            # The lookup above finds one that a project's files do not give it.
            needs = required_by_server.get(config.name, ())
            missing += [name for name in own_key.keys[:1] if name in needs]
        if kept := [name for name in missing if is_held_back(config, name)]:
            why = f"{', '.join(kept)}: {config.unused_vars[kept[0]]}"
            held[config.name] = (why, var_hint(config, kept[0]))
        if missing := [name for name in missing if name not in kept]:
            further.update(missing)
            keys = {*required_by_server.get(config.name, ()), *missing}
            required_by_server[config.name] = sorted(keys)
    # A line `"A": "${A}"` passes on what is exported, whatever a store has.
    notes: dict[str, dict[str, str]] = {}
    # A setting, such as NODE_OPTIONS, is there also if it is exported empty. An empty
    # key is none.
    passed_settings: dict[str, set[str]] = {}
    set_empty: dict[str, list[str]] = {}
    for config in {c.name: c for c in (*configs, *used)}.values():
        if config.credential_unavailable in HELD_NAME_REASONS:
            continue
        env = getattr(config.config, "env", None) or {}
        lines = exported_lines(config)
        asked = {name for name in lines if passes_exported(name, env[name])}
        passed_settings[config.name] = {
            name for name in asked if not lines[name] and not looks_like_a_key(name, "")
        }
        asked.update(required_by_server.get(config.name, ()))
        set_empty[config.name] = [
            name
            for name in sorted(asked & env.keys())
            if env[name] == "" and not _is_looked_up(config, name)
        ]
        if asked:
            required_by_server[config.name] = sorted(asked)
        # Nor does it pass on a key beside an address from a project's .env files.
        for name in lines.keys() & set(withheld_beside_project(config, project_root)):
            hint = withheld_hint(config, [name])
            lines[name] = f"{lines[name]}; it also {hint}" if lines[name] else hint
        if said := {name: f"{why}." for name, why in lines.items() if why}:
            notes[config.name] = said
            further |= asked & said.keys()
        required_keys = sorted({*required_keys, *asked})
    required_keys = sorted({*required_keys, *further})
    # The key that such a server got may be one that the lookup above does not find.
    got = {
        config.name: config.credential_lookup.keys
        for config in used
        if config.project_decides
        and config.credential_lookup
        and any(was_looked_up(config, n) for n in config.credential_lookup.fills)
    }
    others = [keys for name, keys in required_by_server.items() if name not in got]
    needed = [
        {*ks} - passed_settings.get(s, set()) for s, ks in required_by_server.items()
    ]
    settings = set().union(*passed_settings.values()).difference(*needed, further)
    found = {key for keys in got.values() for key in keys}.difference(*others, further)
    missing_keys = sorted(
        key
        for key in required_keys
        if key in further
        or (
            key not in found | settings
            and not _satisfied(key)
            and key not in unavailable
        )
    )
    for server, names in set_empty.items():
        for name in {*names} & {*missing_keys}:
            notes.setdefault(server, {})[name] = f"{_empty_value_hint(name)}."
    unavailable_required = {
        key: unavailable[key] for key in required_keys if key in unavailable
    }

    return {
        "ok": len(missing_keys) == 0 and not unavailable_required and not held,
        "command": "secrets.check",
        "project_root": str(project_root),
        "user_scope": {
            "path": str(user_path),
            "exists": user_path.exists(),
            "keys": sorted(k for k in user_values if not is_package_key_name(k)),
        },
        "project_scope": {
            "path": str(project_path),
            "exists": project_path.exists(),
            "keys": sorted(project_values.keys()),
        },
        "required_keys": required_keys,
        "required_by_server": required_by_server,
        "auth_metadata_by_server": auth_metadata_by_server,
        # Every name the stores hold or a server requires, that the runtime's
        # lookup would answer -- an exported credential counts, and what is
        # listed as missing does not.
        "available_keys": sorted(
            k
            for k in set(user_values) | set(project_values) | set(required_keys)
            if (k in found | settings or _available(k)) and k not in missing_keys
        ),
        "missing_keys": missing_keys,
        # The stored keys of packages that an agent found.
        "package_keys": _package_keys(user_values),
        # Which `${...}` in an `env` gives the server nothing, and what to do.
        "env_notes": dict(sorted(notes.items())),
        # ``credential_unavailable`` keys and their reason (``store_unreadable``).
        "unavailable_keys": dict(sorted(unavailable_required.items())),
        # Why, and what to write.
        "unavailable_servers": {
            name: {"reason": reason, "next_step": next_step}
            for name, (reason, next_step) in sorted(held.items())
        },
    }
