"""The marked catalog servers this user seems to use and has not allowed.

`pmcp trust list-servers`, the gateway's log at start and `pmcp doctor` show the
one command that allows them. Nothing here decides a start: `pmcp.provision_gate`
does. The answers name servers and variables, never a value.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pmcp import env_store
from pmcp.config.loader import load_provisioned_registry, provisioned_registry_usable
from pmcp.credential_state import CredentialUnavailableError
from pmcp.manifest.loader import Manifest, ServerConfig, credential_lookup_keys
from pmcp.provision_gate import (
    APPROVE_SERVER_COMMAND,
    ServerOff,
    manifest_refusal,
    server_off,
)

if TYPE_CHECKING:
    from pmcp.policy.policy import PolicyManager


@dataclass
class ServersOff:
    #: Every server that is off, by name.
    all: dict[str, ServerConfig] = field(default_factory=dict)
    #: Those the user seems to use, with what says so.
    in_use: dict[str, str] = field(default_factory=dict)
    #: Those with a key only in a project's files, which the user may not have
    #: put there, and the key's variable.
    project_key: dict[str, str] = field(default_factory=dict)
    #: A key store or the list of installed servers could not be read.
    incomplete: bool = False


def find_servers_off(
    manifest: Manifest,
    configured: Collection[str],
    auto_start: Collection[str],
    *,
    policy: PolicyManager | None = None,
    project_root: Path | None = None,
) -> ServersOff:
    """``configured``: the names with an entry in the user's MCP config, which are
    on. ``policy``: a server it refuses is not in use, for an approval alone would
    not start it."""
    found = ServersOff()
    for name, server in manifest.servers.items():
        if name in configured:
            continue
        if server_off(server, project_root=project_root) is not None:
            found.all[name] = server

    def refused(server: ServerConfig) -> bool:
        return policy is not None and not (
            policy.is_server_allowed(server.name)
            and isinstance(manifest_refusal(server, policy), ServerOff)
        )

    provisioned = load_provisioned_registry()
    tenants = env_store.tenant_store_names(project_root)
    home: frozenset[str] = frozenset()
    try:
        home = env_store.home_dotenv_names()
    except CredentialUnavailableError:
        found.incomplete = True
    if (
        env_store.user_store_state() == "unreadable"
        or not provisioned_registry_usable()
    ):
        found.incomplete = True

    for name, server in found.all.items():
        why = ["in autoStart"] if name in auto_start else []
        project_key: str | None = None
        if name in provisioned:
            why.append("installed before")
        for key in credential_lookup_keys(server):
            layers = env_store.credential_layers(
                key, root=project_root, tenants=tenants
            )
            if "user store" in layers:
                why.append(f"{key} is in pmcp's store")
            elif "environment (external)" in layers:
                why.append(f"{key} is in the environment")
            elif "environment (home_dotenv)" in layers or key in home:
                why.append(f"{key} is in ~/.env")
            elif layers:
                project_key = key
        if not (why or project_key) or refused(server):
            continue
        if why:
            found.in_use[name] = ", ".join(why)
        elif project_key:
            found.project_key[name] = project_key
    return found


def approve_command(names: Iterable[str]) -> str:
    """The finished command that allows ``names``, catalog names all."""
    return f"{APPROVE_SERVER_COMMAND} {' '.join(sorted(names))}"


def servers_off_message(names: Iterable[str]) -> str:
    """One line for a log or for `pmcp doctor`."""
    return (
        "These catalog servers are off until you allow them. For those you use, "
        f"run: {approve_command(names)} (why: pmcp trust list-servers)"
    )
