"""The marked catalog servers the user has allowed, one record per name.

A server that pmcp's own catalog marks as able to send, spend, delete or reach
widely into the computer (``risk`` in the shipped manifest) stays off until the
user runs ``pmcp trust approve-server NAME``. This store holds those answers.
`pmcp.provision_gate` asks it at every start.

It is a file of its own, beside the package approvals and under the same rules
(`pmcp.package_approvals`): never inside a checkout, mode ``0600``, written in
one step under a lock, read again at every check. **Whatever is wrong with it
means "off"**, and so does a file that another user owns or can write.

An approval is for the catalog name. It holds for every version of the server.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pmcp import __version__
from pmcp.argument_errors import describe_value, exception_text
from pmcp.atomic_write import atomic_write, is_absent
from pmcp.package_approvals import _store_lock, approvals_path
from pmcp.parsing import load_json, parse_timestamp
from pmcp.trust_store import TrustStoreError

SERVER_APPROVALS_FILENAME = "server_approvals.json"

_STORE_VERSION = 1


class ServerApprovalError(TrustStoreError):
    """The server approval store cannot be used."""


@dataclass(frozen=True)
class ServerApproval:
    """The user allowed one catalog server."""

    name: str
    recorded_at: datetime
    #: The pmcp that wrote the record. Only information.
    pmcp_version: str


def server_approvals_path(*, project_root: Path | None = None) -> Path:
    """Where the store lives. Raises ``TrustStoreError`` if checkout-resident."""
    return approvals_path(
        SERVER_APPROVALS_FILENAME, "Server approvals", project_root=project_root
    )


def _foreign(info: os.stat_result) -> str | None:
    """Why the file may hold somebody else's answers, or ``None``.

    Not asked on Windows, which has neither of the two.
    """
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:
        return None
    if info.st_uid not in (geteuid(), 0):
        return "it belongs to another user"
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        return "other users can write to it (chmod 600 it)"
    return None


def _read_text(path: Path) -> str:
    """The store's text. The file that is judged is the one that is read."""
    failure: str | None = None
    try:
        # Non-blocking: a FIFO put there must not hang a start.
        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        try:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode):
                failure = _foreign(info)
            else:
                failure = "it is not a regular file"
            if failure is None:
                with os.fdopen(fd, encoding="utf-8", closefd=False) as handle:
                    return handle.read()
        finally:
            os.close(fd)
    except (OSError, UnicodeDecodeError) as exc:
        failure = exception_text(exc)
    raise ServerApprovalError(f"Cannot use server approvals {path}: {failure}")


def _decode(entry: Any) -> ServerApproval:
    if not isinstance(entry, dict):
        raise ServerApprovalError("Server approval entry is not an object")
    name, version = entry.get("name"), entry.get("pmcp_version")
    if not isinstance(name, str) or not name:
        raise ServerApprovalError(
            f"Server approval names no server: {describe_value(name)}"
        )
    if not isinstance(version, str):
        raise ServerApprovalError("Server approval names no pmcp version")
    failure: str | None = None
    try:
        recorded_at = parse_timestamp(
            str(entry.get("recorded_at")), source="server approval record"
        )
    except ValueError as exc:
        failure = exception_text(exc)
    if failure is not None:
        raise ServerApprovalError(f"Unparseable server approval timestamp: {failure}")
    return ServerApproval(name=name, recorded_at=recorded_at, pmcp_version=version)


def _read_store(path: Path) -> dict[str, ServerApproval]:
    """Every record by name. An absent store is empty; one that is wrong in any
    record is refused as a whole."""
    if is_absent(path):  # only ENOENT/ENOTDIR; anything else is raised
        return {}
    failure: str | None = None
    try:
        data = load_json(_read_text(path), source="server approvals")
    except ValueError as exc:
        failure = exception_text(exc)
    if failure is not None:
        raise ServerApprovalError(f"Cannot parse server approvals {path}: {failure}")
    version = data.get("version") if isinstance(data, dict) else None
    if type(version) is not int or version != _STORE_VERSION:  # not true, not 1.0
        raise ServerApprovalError(f"Server approvals {path} has an unknown form")
    entries = data.get("records")
    if not isinstance(entries, list):
        raise ServerApprovalError(f"Server approvals {path} has no records list")
    records = [_decode(entry) for entry in entries]
    return {record.name: record for record in records}


def _write_store(path: Path, records: Iterable[ServerApproval]) -> None:
    payload = {
        "version": _STORE_VERSION,
        "records": [
            {
                "name": record.name,
                "recorded_at": record.recorded_at.isoformat(),
                "pmcp_version": record.pmcp_version,
            }
            for record in records
        ],
    }
    # confine_to=None: beside the trust store, resolved and refused if
    # checkout-resident by server_approvals_path().
    atomic_write(
        path,
        (json.dumps(payload, indent=2) + "\n").encode("utf-8"),
        confine_to=None,
        mode=0o600,
        prefix=".server-approvals-",
    )


def approve_servers(names: Iterable[str]) -> Path:
    """Record that the user allows *names*, all in one write. Returns the store.

    The caller checks that they are marked servers of the catalog. Raises
    ``TrustStoreError`` if the store is unusable: writing over one that could
    not be read would drop the answers in it.
    """
    store = server_approvals_path()
    now = datetime.now(timezone.utc)
    with _store_lock(store):
        records = _read_store(store)
        for name in names:
            records[name] = ServerApproval(name, now, __version__)
        _write_store(store, records.values())
    return store


def revoke_servers(names: Iterable[str]) -> list[str]:
    """Drop the records for *names*, all in one write. Returns those that had
    none; if there is one, nothing is dropped."""
    store = server_approvals_path()
    names = list(names)
    with _store_lock(store):
        records = _read_store(store)
        missing = [name for name in names if name not in records]
        if not missing:
            _write_store(store, [r for name, r in records.items() if name not in names])
    return missing


def server_approvals(*, project_root: Path | None = None) -> dict[str, ServerApproval]:
    """Every record by name. Raises if the store is unusable; the gate takes
    that for "off"."""
    return _read_store(server_approvals_path(project_root=project_root))
