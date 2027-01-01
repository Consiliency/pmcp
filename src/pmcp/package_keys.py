"""Keys of the servers that an agent found: stored per npm package, not per name.

A key for one belongs to the npm package that runs, which the user approves. It is
stored in the user's store under a name that pmcp derives from the package
(:func:`storage_name`), and only a server that runs this package gets it
(``env_store.package_key_values``).

These names are in the ``PMCP_`` namespace: no project file supplies one
(``env_store.repository_may_supply``) and no server declares one. The general
credential lookup never answers one either.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from collections.abc import Collection, Iterable, Mapping

from pmcp.display import display_safe

_NAME = re.compile(r"PMCP_PKG_(\w*?)_([0-9a-f]{32})__(\w+)", re.ASCII)
_NAMESPACE = re.compile(r"PMCP_PKG_", re.IGNORECASE)


def _digest(package: str) -> str:
    # The registry is part of it. Only npm packages can be registered.
    return hashlib.sha256(f"npm\0{package}".encode()).hexdigest()[:32]


def storage_name(package: str, variable: str) -> str:
    """The name in the user's store of ``variable``'s value for ``package``.

    The readable part can be the same for two packages; the hash decides.
    """
    label = re.sub(r"[^A-Z0-9]+", "_", package.upper()).strip("_")
    return f"PMCP_PKG_{label}_{_digest(package)}__{variable}"


def is_package_key_name(name: str) -> bool:
    """Is this a name for a package's key, in any case?"""
    return _NAMESPACE.match(name) is not None


def describe_storage_name(name: str, packages: Iterable[str]) -> tuple[str, str]:
    """``(package, variable)`` of a stored name, to show. A package that is not
    among the known ``packages`` is named by the readable part of the name."""
    match = _NAME.fullmatch(name)
    if match is None:
        return "unknown", name
    label, digest, variable = match.groups()
    known = next((p for p in packages if _digest(p) == digest), None)
    return known or f"{label} (no approval recorded)", variable


def store_key_command(package: str, variable: str) -> str:
    """The command with which the user stores ``variable`` for ``package``. It
    asks for the value."""
    return f"pmcp secrets set {variable} --package {shlex.quote(display_safe(package))}"


#: A name that looks like a key's. Wide on purpose: a found server that misses a
#: setting says so, one that gets a key does not.
_KEY_LIKE = re.compile(
    r"TOKEN|SECRET|PASSW|PASSPHRASE|CREDENTIAL|WEBHOOK|COOKIE|JWT|KEYS?\d*(?:_|$)"
    r"|(?:^|_)(?:PATS?|DSN|AUTH|AUTHORIZATION)(?:_|$)|\w_PWD$"
    r"|(?<!ASK)PASS(?:_|$)|CONNECTION_STRING|BW_SESSION"
    # Headers for a request often have a login in them.
    r"|_(?:HEADERS|PW|CREDS)$",
    re.IGNORECASE,
)
_PROXY = re.compile(r"\w*_PROXY", re.IGNORECASE)
_URL_WITH_LOGIN = re.compile(r"://[^/?#\s@]+@")


def looks_like_a_key(name: str, value: str) -> bool:
    """Does a variable look like a key: by its name, or as a URL with a login?
    A proxy setting does not."""
    return bool(
        _KEY_LIKE.search(name)
        or (_URL_WITH_LOGIN.search(value) and not _PROXY.fullmatch(name))
    )


def withheld_from_found(
    env: Mapping[str, str],
    known: Collection[str],
    in_files: Collection[tuple[str, str]],
) -> list[str]:
    """The variables of pmcp's own environment ``env`` that a found server does
    not get: what :func:`looks_like_a_key`, is pmcp's own, is ``known`` as the
    name of a catalog server's key, or has the value that a ``.env`` file sets for
    it (``in_files``)."""
    names = {name.upper() for name in known}
    copies = {(name.upper(), value) for name, value in in_files}
    return [
        name
        for name, value in env.items()
        if name.upper() in names
        or (name.upper(), value) in copies
        or name.upper().startswith("PMCP_")
        or looks_like_a_key(name, value)
    ]
