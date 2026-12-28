"""``pmcp secrets migrate-op`` (Consiliency/pmcp#487 plan 3.10).

Replaces plain values in the USER store with ``op://`` references, all or
nothing: every reference is resolved and compared with the current value
before anything is written, and any refusal changes nothing. Value-free: the
output holds names, short reference fingerprints, match/mismatch and typed
reasons -- never a value, a reference's text, ``op``'s output or an argument
pmcp could not parse.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pmcp import credential_state as cs
from pmcp import secret_refs
from pmcp.argument_errors import exception_text
from pmcp.config.loader import (
    config_source_unusable,
    load_config_sources,
    load_configs,
    manifest_servers_in_use,
    provisioned_registry_usable,
)
from pmcp.credential_state import CredentialUnavailableError
from pmcp.env_store import (
    TENANT_SCAN_MAX_BYTES,
    StoreRewriteError,
    TenantStoreNames,
    UserStoreSnapshot,
    backup_user_store,
    copy_allowed,
    credential_layers,
    current_store_values,
    declared_credential_names,
    ensure_startup_load,
    home_dotenv_names,
    names_interpolated_by,
    replace_store_values,
    repository_may_supply,
    require_unchanged,
    rewrite_user_store,
    store_entries,
    tenant_store_names,
    user_store_snapshot,
    validate_env_var_name,
)
from pmcp.manifest.loader import Manifest, credential_lookup_keys, load_manifest
from pmcp.remote_auth import collect_remote_header_env_vars
from pmcp.secret_registry import register_secret_value
from pmcp.store_lock import StoreLockError, store_write_lock_async
from pmcp.waits import bounded_wait

COMMAND = "secrets.migrate-op"

#: The total time one question to the gateway may take: shorter than any
#: writer's wait for the lock the last one is asked under.
GATEWAY_DEADLINE_SECONDS = 5.0

#: A 1Password object id: 26 lower-case letters and digits.
_OBJECT_ID = re.compile(r"[a-z0-9]{26}")


@dataclass
class _Mapping:
    name: str
    reference: str = field(repr=False)
    result: str = "not_checked"
    reason: str | None = None
    notes: list[str] = field(default_factory=list)

    def report(self) -> dict[str, object]:
        out: dict[str, object] = {
            "name": self.name,
            "reference_id": secret_refs.reference_fingerprint(self.reference),
            "result": self.result,
        }
        if self.reason is not None:
            out["reason"] = self.reason
        if self.notes:
            out["notes"] = list(self.notes)
        return out


class _Refused(Exception):
    """Nothing is written: a typed reason and a fixed, value-free sentence."""

    def __init__(self, reason: str, message: str = "nothing was written") -> None:
        super().__init__(reason)
        self.reason = reason
        self.sentence = message


def reference_is_id_based(reference: str) -> bool:
    """Does the reference name its vault and item by 1Password id (one read
    per lookup) rather than by name (about three; plan 3.9)?"""
    parts = reference[len("op://") :].split("/")
    return all(_OBJECT_ID.fullmatch(part) for part in parts[:2])


def _parse_maps(raw: Iterable[str]) -> list[_Mapping]:
    mappings: list[_Mapping] = []
    for position, entry in enumerate(raw, 1):
        # A malformed entry is named by its position, never quoted: it may
        # be a value pasted in the wrong place.
        name, equals, reference = entry.partition("=")
        try:
            if not equals:
                raise ValueError
            validate_env_var_name(name)
        except ValueError:
            raise _Refused(
                "map_invalid",
                f"--map entry {position} is not NAME=op://<vault>/<item>/<field>",
            ) from None
        mappings.append(_Mapping(name, reference))
    if not mappings:
        raise _Refused("map_invalid", "at least one --map NAME=op://... is required")
    names = [mapping.name for mapping in mappings]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise _Refused(
            "duplicate_name",
            f"--map names {', '.join(duplicates)} more than once",
        )
    return mappings


def _refuse(mapping: _Mapping, reason: str) -> None:
    if mapping.result != "refused":
        mapping.result = "refused"
        mapping.reason = reason


def _any_refused(mappings: Iterable[_Mapping]) -> bool:
    return any(mapping.result == "refused" for mapping in mappings)


def _refused_names(
    mappings: Iterable[_Mapping], gateway_url: str | None = None
) -> _Refused:
    """The one refusal of a run whose mappings carry their own reasons, and
    the gateway whose report gave them, if one did."""
    refused = [m for m in mappings if m.result == "refused"]
    reason = refused[0].reason or "refused"
    listed = "; ".join(f"{m.name}: {m.reason}" for m in refused)
    asked = "" if gateway_url is None else f" (gateway asked: {gateway_url})"
    return _Refused(reason, f"refused: {listed}{asked}; nothing was written")


def _check_names(mappings: list[_Mapping]) -> None:
    declared = declared_credential_names()
    for mapping in mappings:
        name = mapping.name
        if (
            name.upper().startswith("OP_")
            or secret_refs.is_op_control_name(name)
            or name.upper() in ("HOME", "USERPROFILE")
        ):
            _refuse(mapping, "name_never_loaded")
        elif not copy_allowed(name, declared):
            # The same rule `pmcp secrets set NAME op://...` applies: pmcp's
            # own variables, proxies and code-loading names among them.
            _refuse(mapping, "name_not_a_credential")
        elif secret_refs.parse_reference(mapping.reference) is None:
            _refuse(mapping, cs.REFERENCE_UNSUPPORTED)


async def _check_gateway(
    mappings: list[_Mapping], out: dict[str, object]
) -> str | None:
    """The gate of ``pmcp secrets set NAME op://...``, for every name, and the
    names the running gateway's remote servers use in headers. The URL asked:
    returned, and reported as ``gateway_url`` (Consiliency/pmcp#501)."""
    from pmcp.cli_commands import secrets as secrets_command

    url = secrets_command.queried_gateway_url()
    out["gateway_url"] = url
    try:
        # The whole answer, not each of its reads: a gateway that trickles
        # one cannot hold this command -- or the writer lock -- longer.
        health = await bounded_wait(
            secrets_command.fetch_gateway_health(), timeout=GATEWAY_DEADLINE_SECONDS
        )
    except asyncio.TimeoutError:
        raise _Refused(
            "gateway_unreachable",
            f"the gateway asked at {url} did not answer in time; nothing was written",
        ) from None
    for mapping in mappings:
        refusal = secrets_command.gateway_reference_refusal(health, mapping.name, url)
        if refusal is None:
            continue
        reason, message = refusal
        if reason != "name_shadowed":
            raise _Refused(reason, message)
        _refuse(mapping, reason)
    remote = _gateway_remote_names(health)
    if remote is None:
        raise _Refused(
            "gateway_names_hidden",
            f"the gateway asked at {url} does not list the names its remote servers use "
            "in headers (a config or manifest file it could not read, an older "
            "pmcp, or its /health hides names: while HTTP auth is on, or when "
            "PMCP_GATEWAY_URL names an address that a gateway without a login does "
            "not serve); nothing was written",
        )
    for mapping in mappings:
        if mapping.name in remote:
            _refuse(mapping, cs.REMOTE_REFERENCE_UNSUPPORTED)
    return url


def _gateway_remote_names(health: object) -> set[str] | None:
    """The gateway's ``remote_header_names``, or ``None`` when it lists none."""
    node = health
    for key in ("gateway_diagnostics", "secret_refs", "remote_header_names"):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    if not isinstance(node, list) or not all(isinstance(n, str) for n in node):
        return None
    return set(node)


def _check_home_dotenv(mappings: list[_Mapping]) -> None:
    """Refuse names ``~/.env`` sets, whatever this process's environment holds:
    the file outranks the store at the gateway's next start."""
    try:
        names = home_dotenv_names()
    except CredentialUnavailableError:
        raise _Refused(
            "home_dotenv_unreadable",
            "~/.env exists and cannot be read, so pmcp cannot tell which names "
            "it shadows; nothing was written",
        ) from None
    for mapping in mappings:
        if mapping.name in names:
            _refuse(mapping, "name_shadowed")


def _config_unreadable() -> _Refused:
    return _Refused(
        "config_unreadable",
        "an MCP config file is missing, cannot be read or is not valid, so pmcp "
        "cannot tell which names remote servers use; nothing was written",
    )


def _provisioned_unreadable() -> _Refused:
    return _Refused(
        "provisioned_unreadable",
        "the list of provisioned servers (~/.config/pmcp/provisioned.json) cannot "
        "be read or is not valid, so pmcp cannot tell which names remote servers "
        "use; nothing was written",
    )


def _remote_header_names(
    project: Path | None, custom: Path | None, manifest: Manifest
) -> tuple[set[str], dict[str, set[str]], set[str]]:
    """Every ``${NAME}`` the headers of a remote server in use hold, in every
    config source and in the manifest; by server, those of the catalog entries
    nobody uses; and which of these a config entry that cannot be started keeps
    from starting (``HELD_NAME_REASONS``). Names only.

    An unused entry refuses nothing: pmcp ships many, and one of them may share
    its key with a local server. Started later, it fails with
    ``remote_reference_unsupported`` and sends nothing, so the run names it.

    A source that exists and cannot be read refuses the run, and so does the
    list of provisioned servers: what the remote servers use is unknown. (A
    project file that is not approved is not served, and not read.)
    """
    names: set[str] = set()
    entries: list[object] = []
    try:
        for source in load_config_sources(
            project_root=project, custom_config_path=custom
        ):
            if config_source_unusable(source):
                raise _config_unreadable()
            if source.config is not None:
                entries.extend((source.config.mcpServers or {}).values())
        # Also the configs as the gateway merges them; and this load records
        # the operator's own ``op_path`` (plan 3.4).
        configs = load_configs(project_root=project, custom_config_path=custom)
        entries.extend(config.config for config in configs)
        if not provisioned_registry_usable():
            raise _provisioned_unreadable()
        in_use = manifest_servers_in_use(
            manifest.servers.values(),
            configs,
            project_root=project,
            custom_config_path=custom,
        )
    except OSError:
        raise _config_unreadable() from None
    unused: dict[str, set[str]] = {}
    for server in manifest.servers.values():
        if server.name in in_use:
            entries.append(server)
        elif found := collect_remote_header_env_vars(_headers(server)):
            unused[server.name] = set(found)
    for entry in entries:
        names.update(collect_remote_header_env_vars(_headers(entry)))
    held = {c.name for c in configs if c.credential_unavailable in cs.HELD_NAME_REASONS}
    return names, unused, held


def _manifest(project: Path | None) -> Manifest:
    manifest: Manifest | None = None
    try:
        manifest = (
            load_manifest() if project is None else load_manifest(project_root=project)
        )
    except Exception:  # noqa: BLE001 - its text can quote overlay input
        pass
    if manifest is None or manifest.incomplete:
        raise _Refused(
            "manifest_unreadable",
            "the server manifest or an overlay of it cannot be loaded, so pmcp "
            "cannot tell which names remote servers use; nothing was written",
        )
    return manifest


def _headers(entry: object) -> Mapping[str, str] | None:
    headers = getattr(entry, "headers", None)
    return headers if isinstance(headers, Mapping) else None


def _check_store(
    mappings: list[_Mapping], snapshot: UserStoreSnapshot
) -> dict[str, str]:
    """Judge every name against the store; the CURRENT values, by name."""
    raw = store_entries(snapshot.data)
    expanded = current_store_values(snapshot.data)
    users = names_interpolated_by(raw)
    current: dict[str, str] = {}
    for mapping in mappings:
        name = mapping.name
        value = expanded.get(name)
        if raw.get(name) is None or value is None:
            # Nothing to compare with: `pmcp secrets set` adds a reference.
            _refuse(mapping, "absent_from_store")
        elif secret_refs.is_reference_shaped(
            raw[name]
        ) or secret_refs.is_reference_shaped(value):
            _refuse(mapping, "already_a_reference")
        elif name in users:
            # Another entry expands ${NAME}: it would expand to the
            # reference's text.
            _refuse(mapping, "used_by_another_entry")
        else:
            # Exact-value redaction for the rest of this process, in case
            # anything below logs or raises with it.
            register_secret_value(value)
            current[name] = value
    return current


def _notes(
    mappings: list[_Mapping],
    project: Path | None,
    manifest: Manifest,
    unused: Mapping[str, set[str]],
    held: set[str],
) -> None:
    """Advice, names only: catalog servers that nobody uses, or that a config
    entry (``held``) keeps from starting, and that could not
    use the key as a reference; a second key for the same credential, name-based
    references. A tenant store too large to read may hold the second key too,
    so each one is named."""
    tenants: TenantStoreNames | None = None
    for mapping in mappings:
        if not reference_is_id_based(mapping.reference):
            mapping.notes.append(
                "name_based_reference: an id-based reference costs fewer 1Password reads"
            )
        senders = {server for server, names in unused.items() if mapping.name in names}
        cannot_use = sorted(senders - held)
        if blocked := sorted(senders & held):
            mapping.notes.append(
                f"blocked_catalog_servers: {', '.join(blocked)}: your MCP config has "
                "an entry of this name that cannot be started, and nothing else starts "
                "in its place. "
                "If you remove the entry to use the hosted server, that server "
                f"cannot use {mapping.name} once it is a reference; store the plain "
                "value again first"
            )
        if cannot_use:
            mapping.notes.append(
                f"unused_catalog_servers: {', '.join(cannot_use)}: not in use, and "
                f"cannot use {mapping.name} once it is a reference, because pmcp "
                "does not resolve one in a remote server's header; to use one "
                "later, store the plain value again"
            )
        for server in manifest.servers.values():
            keys = credential_lookup_keys(server)
            if mapping.name not in keys:
                continue
            for other in keys:
                if other == mapping.name:
                    continue
                if tenants is None:
                    tenants = tenant_store_names(project)
                layers = credential_layers(other, root=project, tenants=tenants)
                notes = []
                if layers:
                    notes.append(
                        f"second_key: {other} also holds this credential "
                        f"({', '.join(layers)}); migrating or deleting one does "
                        "not revoke the other"
                    )
                if repository_may_supply(other):
                    notes.extend(
                        f"unchecked_store: .pmcp/tenants/{tenant_id}/pmcp.env is "
                        f"larger than {TENANT_SCAN_MAX_BYTES} bytes and was not "
                        f"read; {other} may hold another copy of this credential "
                        "there"
                        for tenant_id in tenants.too_large
                    )
                mapping.notes.extend(n for n in notes if n not in mapping.notes)


def _same(left: str, right: str) -> bool:
    """Constant-time equality, whatever the lengths."""

    def digest(value: str) -> bytes:
        return hashlib.sha256(value.encode("utf-8", "surrogatepass")).digest()

    return hmac.compare_digest(digest(left), digest(right))


def resolution_deadline(count: int) -> float:
    """When ``count`` lookups must be done: each may use its full ``op``
    budget, at the resolver's concurrency cap."""
    rounds = -(-count // secret_refs.MAX_CONCURRENT_OP) + 1
    return time.monotonic() + rounds * secret_refs.OP_TIMEOUT_SECONDS


async def _compare(
    mappings: list[_Mapping], current: Mapping[str, str], accepted: set[str]
) -> None:
    deadline = resolution_deadline(len(mappings))

    async def one(mapping: _Mapping) -> None:
        try:
            value = await secret_refs.resolve_reference(mapping.reference, deadline)
        except CredentialUnavailableError as exc:
            mapping.result, mapping.reason = "failed", exc.reason
            return
        if _same(value, current[mapping.name]):
            mapping.result = "match"
        elif mapping.name in accepted:
            mapping.result = "mismatch_accepted"
        else:
            mapping.result, mapping.reason = "mismatch", "mismatch"

    # Every mapping, not the first failure: the operator sees all of them.
    await asyncio.gather(*(one(mapping) for mapping in mappings))


async def _write(
    snapshot: UserStoreSnapshot,
    data: bytes,
    mappings: list[_Mapping],
    outcome: dict[str, object],
) -> None:
    """Under the writer lock: the gateway's gate and ``~/.env`` once more, the
    store's identity, backup, atomic replace."""
    async with store_write_lock_async(snapshot.path) as lock:
        # One bounded request (5 s), shorter than any writer's wait.
        url = await _check_gateway(mappings, outcome)
        _check_home_dotenv(mappings)
        if _any_refused(mappings):
            raise _refused_names(mappings, url)
        require_unchanged(snapshot)
        outcome["backup"] = backup_user_store(snapshot, held=lock)
        rewrite_user_store(snapshot, data, held=lock)


def _store_state(snapshot: UserStoreSnapshot, data: bytes) -> str:
    """What the store holds after a failed write, as far as can be read."""
    try:
        now = user_store_snapshot()
    except CredentialUnavailableError:
        return "unknown"
    if now is None:
        return "unknown"
    if now.data == snapshot.data:
        return "unchanged"
    return "written" if now.data == data else "changed_by_another_writer"


async def run_secrets_migrate_op(args: argparse.Namespace) -> dict[str, object]:
    """Replace user-store values with ``op://`` references, or refuse it all."""
    check = bool(getattr(args, "check", False))
    backup = bool(getattr(args, "backup", False))
    out: dict[str, object] = {
        "ok": False,
        "command": COMMAND,
        "mode": "check" if check else "backup",
        "written": False,
    }
    mappings: list[_Mapping] = []
    try:
        mappings = _parse_maps(getattr(args, "map", None) or [])
        await _migrate(args, check, backup, mappings, out)
        out["ok"] = True
    except _Refused as refused:
        out["reason"] = refused.reason
        out["error"] = refused.sentence
    if mappings:
        out["mappings"] = [mapping.report() for mapping in mappings]
    return out


async def _migrate(
    args: argparse.Namespace,
    check: bool,
    backup: bool,
    mappings: list[_Mapping],
    out: dict[str, object],
) -> None:
    project: Path | None = getattr(args, "project", None)
    custom: Path | None = getattr(args, "config", None)
    accepted = set(getattr(args, "accept_mismatch", None) or [])

    if check == backup:
        raise _Refused("mode_required", "exactly one of --check and --backup")
    if getattr(args, "scope", "user") != "user":
        raise _Refused(
            "project_scope",
            "a secret reference (op://...) is written only to the user store "
            "(--scope user)",
        )
    if not secret_refs._platform_supported():
        raise _Refused(
            cs.PLATFORM_UNSUPPORTED, "secret references are supported on POSIX only"
        )
    if accepted - {mapping.name for mapping in mappings}:
        raise _Refused(
            "accept_mismatch_not_mapped", "--accept-mismatch names a NAME not in --map"
        )

    # The operator's environment, ``~/.env`` and the store as a start reads
    # them: idempotent, and already run by the CLI's own main().
    ensure_startup_load()
    _check_names(mappings)
    if _any_refused(mappings):
        raise _refused_names(mappings)

    url = await _check_gateway(mappings, out)
    if _any_refused(mappings):
        raise _refused_names(mappings, url)
    try:
        secret_refs.read_service_account_token()
    except CredentialUnavailableError as exc:
        raise _Refused(
            exc.reason,
            "this command cannot read the 1Password service-account token "
            f"({exc.reason}); see `pmcp doctor`",
        ) from None

    _check_home_dotenv(mappings)
    if _any_refused(mappings):
        raise _refused_names(mappings)

    manifest = _manifest(project)
    remote, unused, held = _remote_header_names(project, custom, manifest)
    for mapping in mappings:
        if mapping.name in remote:
            _refuse(mapping, cs.REMOTE_REFERENCE_UNSUPPORTED)
    try:
        snapshot = user_store_snapshot()
        if snapshot is None:
            raise _Refused("store_absent", "there is no user store to migrate")
        current = _check_store(mappings, snapshot)
    except CredentialUnavailableError as exc:
        raise _Refused(exc.reason, "the user store cannot be read") from None
    if _any_refused(mappings):
        raise _refused_names(mappings)
    try:
        # Judged before anything is resolved, so a store that cannot be
        # rewritten safely costs no 1Password read.
        data = replace_store_values(
            snapshot.data, {m.name: m.reference for m in mappings}
        )
    except StoreRewriteError as exc:
        for mapping in mappings:
            if mapping.name == exc.key:
                _refuse(mapping, exc.reason)
        if _any_refused(mappings):
            raise _refused_names(mappings) from None
        raise _Refused(
            exc.reason, "the user store cannot be rewritten byte for byte"
        ) from None
    _notes(mappings, project, manifest, unused, held)

    await _compare(mappings, current, accepted)
    bad = [m for m in mappings if m.result in ("failed", "mismatch")]
    if bad:
        listed = "; ".join(f"{m.name}: {m.reason}" for m in bad)
        # A lookup failure outranks a mismatch: it cannot be accepted.
        first = next((m for m in bad if m.result == "failed"), bad[0])
        raise _Refused(
            first.reason or "failed",
            f"not every reference resolves to the current value ({listed}); "
            "nothing was written",
        )
    if check:
        return

    failure: tuple[str, str] | None = None
    try:
        await _write(snapshot, data, mappings, out)
    except StoreLockError as exc:
        failure = exc.reason, exception_text(exc)
    except StoreRewriteError as exc:
        failure = exc.reason, _REWRITE_FAILURES.get(exc.reason, "the write failed")
    except (OSError, ValueError):
        failure = "write_failed", "the write failed"
    if failure is not None:
        reason, what = failure
        state = _store_state(snapshot, data)
        out["store"] = state
        out["written"] = state == "written"
        raise _Refused(reason, f"pmcp.env was not migrated: {what} (store: {state})")
    out["written"] = True
    out["migrated"] = [mapping.name for mapping in mappings]
    out["next_step"] = (
        "restart the servers that use these names (gateway.restart_server); "
        "restart the gateway to drop the plain values it loaded at startup"
    )


_REWRITE_FAILURES = {
    "store_changed": "it changed while the references were being checked",
    "backup_exists": "the backup's name is taken; run the command again",
    "backup_failed": "the backup could not be created beside it",
}


__all__ = [
    "reference_is_id_based",
    "resolution_deadline",
    "run_secrets_migrate_op",
]
