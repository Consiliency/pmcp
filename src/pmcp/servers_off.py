"""The marked catalog servers this user seems to use and has not allowed.

`pmcp trust list-servers`, the gateway's log at start and `pmcp doctor` show the
one command that allows them. Nothing here decides a start: `pmcp.provision_gate`
does. The answers name servers and variables, never a value.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from pmcp import env_store
from pmcp.config.loader import load_provisioned_registry, provisioned_registry_usable
from pmcp.credential_state import CredentialUnavailableError
from pmcp.manifest.loader import (
    Manifest,
    ServerConfig,
    credential_lookup_keys,
    is_usable_credential_value,
)
from pmcp.provision_gate import (
    APPROVE_SERVER_COMMAND,
    ServerOff,
    manifest_refusal,
    marked_catalog_servers,
    server_off,
)
from pmcp.remote_auth import collect_remote_header_env_vars

if TYPE_CHECKING:
    from pmcp.types import ResolvedServerConfig
    from pmcp.policy.policy import PolicyManager


#: Keys of marked servers that people also have for other programs: a model's key,
#: the address of a database, a key that a vendor's own command-line tool reads.
#: One of them alone does not say that the server is used.
GENERAL_KEYS = frozenset(
    {
        "API_TOKEN",
        "AZURE_SUBSCRIPTION_ID",
        "CLOUDFLARE_API_TOKEN",
        "DATABRICKS_TOKEN",
        "GITLAB_TOKEN",
        "HEROKU_API_KEY",
        "MAPBOX_ACCESS_TOKEN",
        "NEO4J_URL",
        "NEON_API_KEY",
        "OPENAI_API_KEY",
        "POSTGRES_URL",
        "RAILWAY_API_TOKEN",
        "REDIS_URL",
    }
)

#: Marked servers with a key that 4.0.1 did not have. A key for one that is not in
#: pmcp's own store was there for something else.
NEW_SERVERS = frozenset(
    {
        "digitalocean",
        "intercom",
        "monday-com",
        "motherduck",
        "netlify",
        "resend-email",
    }
)

#: Where `env_store` found a key -> how the list says it. The others are a project's.
_WHERE = {
    "environment": "in the environment",
    "home_dotenv": "in ~/.env",
    "user_store": "in pmcp's store",
    "interpolated": "in pmcp's store",
}


@dataclass
class ServersOff:
    #: Every server that is off, by name.
    all: dict[str, ServerConfig] = field(default_factory=dict)
    #: Those the user seems to use, with what says so.
    in_use: dict[str, str] = field(default_factory=dict)
    #: Those with only a key that could also be for something else, and the key.
    unsure: dict[str, str] = field(default_factory=dict)
    #: Those with a key only in a project's files, which the user may not have
    #: put there, and the key.
    project_key: dict[str, str] = field(default_factory=dict)
    #: What could not be read, so that servers can be missing.
    unread: list[str] = field(default_factory=list)


def _own_keys(configured: Iterable[ResolvedServerConfig]) -> set[str]:
    """The keys that the user's own entries explain: those they name, and those of
    the catalog's server with the same package or address."""
    keys: set[str] = set()
    for config in configured:
        run = config.config
        env, headers = getattr(run, "env", None), getattr(run, "headers", None)
        keys.update(env or {}, collect_remote_header_env_vars(env))
        keys.update(collect_remote_header_env_vars(headers))
        command, args = getattr(run, "command", ""), getattr(run, "args", [])
        url = getattr(run, "url", None)
        entry = ServerConfig("", "", [], {}, command or "", list(args), url=url)
        for server in marked_catalog_servers(entry):
            keys.update(credential_lookup_keys(server))
    return keys


def _key_source(key: str, root: Path | None) -> str | None:
    """Where the gateway would find a value for ``key``, else ``None``."""
    try:
        value = env_store.credential_value_sourced(key, root=root)
    except CredentialUnavailableError:
        return None
    if value is None or not is_usable_credential_value(str(value)):
        return None
    return value.source


def find_servers_off(
    manifest: Manifest,
    configured: Collection[ResolvedServerConfig],
    auto_start: Collection[str],
    *,
    policy: PolicyManager | None = None,
    project_root: Path | None = None,
) -> ServersOff:
    """``configured``: the entries of the user's MCP config, which are on.
    ``policy``: a server it refuses is not in use, for an approval alone would not
    start it."""
    found = ServersOff()
    own = {config.name for config in configured}
    for name, server in manifest.servers.items():
        if name in own:
            continue
        if server_off(server, project_root=project_root) is not None:
            found.all[name] = server

    def refused(server: ServerConfig) -> bool:
        return policy is not None and not (
            policy.is_server_allowed(server.name)
            and isinstance(manifest_refusal(server, policy), ServerOff)
        )

    provisioned: Collection[str] = ()
    if provisioned_registry_usable():
        provisioned = load_provisioned_registry()
    else:
        found.unread.append("~/.config/pmcp/provisioned.json")
    if env_store.user_store_state() == "unreadable":
        found.unread.append("pmcp's key store")
    try:
        env_store.home_dotenv_names()
    except CredentialUnavailableError:
        found.unread.append("~/.env")

    holders = Counter(
        key
        for server in manifest.servers.values()
        for key in credential_lookup_keys(server)
    )
    unsure = GENERAL_KEYS | _own_keys(configured)
    unsure |= {key for key, count in holders.items() if count > 1}

    for name, server in found.all.items():
        why = ["in autoStart"] if name in auto_start else []
        if name in provisioned:
            why.append("installed before")
        other: str | None = None
        project: str | None = None
        for key in credential_lookup_keys(server):
            source = _key_source(key, project_root)
            if source is None:
                continue
            if source not in _WHERE:
                project = key
            elif key in unsure or (
                name in NEW_SERVERS and source in ("environment", "home_dotenv")
            ):
                other = key
            else:
                why.append(f"{key} is {_WHERE[source]}")
        if not (why or other or project) or refused(server):
            continue
        if why:
            found.in_use[name] = ", ".join(why)
        elif other:
            found.unsure[name] = other
        elif project:
            found.project_key[name] = project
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
