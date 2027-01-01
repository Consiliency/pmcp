"""Shared PMCP credential env-file storage helpers."""

from __future__ import annotations

import contextlib
import errno
import io
import os
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass, field
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from dotenv import dotenv_values

from pmcp.atomic_write import (
    FileTooLargeError,
    is_absent,
    atomic_write,
    create_exclusive,
    make_store_dirs,
    read_confined,
)
from pmcp.config.loader import find_project_root
from pmcp.credential_state import (
    OP_NAME_NOT_ALLOWED,
    REFERENCE_NOT_ALLOWED_HERE as REFERENCE_NOT_ALLOWED_HERE,
    STORE_UNREADABLE as STORE_UNREADABLE,
    CredentialUnavailableError as CredentialUnavailableError,
)
from pmcp.package_keys import (
    is_package_key_name,
    looks_like_a_key,
    storage_name,
    withheld_from_found,
)
from pmcp.store_lock import StoreLock, StoreLockError, store_write_lock

if TYPE_CHECKING:
    from pmcp.home_identity import HomePin
    from pmcp.types import ResolvedServerConfig

ENV_VAR_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_env_var_name(name: str) -> str:
    """Validate and return a shell-compatible env var name."""
    if not ENV_VAR_NAME_PATTERN.fullmatch(name):
        # The rejected name is not quoted: through `gateway.auth_connect` it is
        # a caller's value (Consiliency/pmcp#297, rev 12).
        raise ValueError("Env var name must match ^[A-Za-z_][A-Za-z0-9_]*$")
    return name


def resolve_project_root(project: Path | None = None) -> Path:
    """Resolve project root for project-scope secrets.

    ``project`` when given. Without one, the project this process SERVES
    (:func:`serve_project_root`: ``--project``, else the root discovered from
    the working directory at startup) -- so a project or tenant store located
    with no explicit project is the served project's, never the working
    directory's when they differ (Consiliency/pmcp#372 round 11, board round 10
    codex F001). Before anything is served: discovered from the working
    directory, as always.
    """
    if project:
        # Never realpath, strict or not (strict collapses `file/..` on 3.12,
        # non-strict `missing/..`): the root is kept as the operator spelled it,
        # absolute, and the kernel resolves it at every use. A root that does
        # not exist yet is created by make_store_dirs before a write -- only as
        # a plain tail of new directories; `missing/../x`, `file/../x`, a loop
        # or no permission is refused there, never treated as absent.
        return project if project.is_absolute() else Path.cwd() / project

    if _DEFAULT_ROOT is not None:
        return _DEFAULT_ROOT
    return _discover_project_root()


def _discover_project_root() -> Path:
    """The project root found from the working directory (markers), else the cwd.

    THE one place pmcp derives a project from where it was started
    (``tests/test_store_reader_inventory.py`` forbids any other). Its answer
    becomes the served root (:func:`serve_project_root`), and every
    project-scoped input -- credentials, tenant stores, ``.mcp.json``, the
    project manifest overlay, the project policy -- follows the served root or
    an explicit project, so an endpoint and its credential always come from the
    same project (Consiliency/pmcp#372 round 12, board round 11 codex F001).
    """
    discovered = find_project_root(Path.cwd())
    if discovered:
        return discovered

    # os.getcwd() is already the kernel's physical path; nothing to resolve.
    return Path.cwd()


#: The user store's location, fixed by :func:`pin_user_store_path` before any
#: repository-controlled store is loaded, so nothing loaded later -- a ``HOME``
#: a project file filled in while it was unset -- can move it
#: (Consiliency/pmcp#372 round 1). Its ownership is judged again on every use
#: (round 30). ``None`` until pinned: library use and tests resolve it from
#: ``Path.home()`` on every call.
_PINNED_USER_STORE: HomePin | None = None


def pin_user_store_path() -> Path | None:
    """Fix ``~/.config/pmcp/pmcp.env`` now, and answer it while HOME is the operator's.

    ``None`` -- nothing pinned, or the pinned HOME no longer the operator's --
    while a checkout controls the home directory (Consiliency/pmcp#372 rounds
    22 and 30): every user-store access then fails like an unreadable store,
    and pmcp runs without it.
    """
    global _PINNED_USER_STORE
    from pmcp.home_identity import HomeInsideCheckoutError, HomePin

    try:
        if _PINNED_USER_STORE is None:
            _PINNED_USER_STORE = HomePin(".config", "pmcp", "pmcp.env")
        return _PINNED_USER_STORE.path()
    except HomeInsideCheckoutError:
        return None


def reset_user_store_pin() -> None:
    """Forget the pinned user-store path. **Test-only seam.**"""
    global _PINNED_USER_STORE
    _PINNED_USER_STORE = None


def resolve_scope_path(scope: str, project: Path | None = None) -> Path:
    """Resolve env file path for a credential scope."""
    if scope == "user":
        # Home-scoped (Consiliency/pmcp#372 rounds 22 and 30): raises -- a
        # PermissionError, so a lenient reader treats it as an unreadable
        # store -- while a checkout controls the home directory, pinned or not.
        if _PINNED_USER_STORE is not None:
            return _PINNED_USER_STORE.path()
        from pmcp.home_identity import home_path

        return home_path(".config", "pmcp", "pmcp.env")
    if scope == "project":
        return resolve_project_root(project) / ".env.pmcp"
    raise ValueError(f"Unsupported secret scope: {scope}")


TENANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")


def tenant_store_path(project_root: Path, tenant_id: str) -> Path:
    """``<project_root>/.pmcp/tenants/<tenant_id>/pmcp.env`` for a valid tenant id.

    An id made only of dots is refused: ``..`` would name ``.pmcp/pmcp.env`` and
    ``.`` would name ``.pmcp/tenants/pmcp.env`` -- files inside the project, but
    no tenant's store.
    """
    if not TENANT_ID_PATTERN.fullmatch(tenant_id) or not tenant_id.strip("."):
        raise ValueError(
            "Tenant id may only contain letters, numbers, dot, underscore, or dash, "
            "and may not be made only of dots."
        )
    return project_root / ".pmcp" / "tenants" / tenant_id / "pmcp.env"


# --------------------------------------------------------------------------- #
# The one way to READ a credential store (Consiliency/pmcp#367).
# --------------------------------------------------------------------------- #

#: Who controls the store. ``user`` is ``~/.config/pmcp/pmcp.env``, the
#: operator's own file, whose link (a dotfiles repository) is followed anywhere.
#: ``project`` (``<project>/.env.pmcp``, or a checkout file named by ``path=``)
#: and ``tenant`` (``<project>/.pmcp/tenants/<id>/pmcp.env``) are files a cloned
#: repository ships, read only through the confined walk.
StoreScope = Literal["user", "project", "tenant"]

#: Refusals already reported in this load cycle, keyed by WHICH store (its
#: resolved path), the reason, and the entry's identity (device, inode, change
#: time), so one store refused by every spawn warns once, while a different
#: store, or the same store after it changed, warns again. Never printed: the
#: line names only the file name. :func:`begin_store_read_cycle` clears it.
_WARNED_REFUSALS: set[tuple[str, str, tuple[int, int, int] | None]] = set()


def begin_store_read_cycle() -> None:
    """Start a new load cycle: a store still refused warns once more.

    Called at the start of each gateway configuration load
    (``config.loader.resolve_startup_configs``), so a long-running gateway
    re-reports a store that is still refused rather than going quiet forever.
    """
    _WARNED_REFUSALS.clear()


def reset_store_warnings() -> None:
    """Forget which store refusals were already reported. **Test-only seam.**"""
    _WARNED_REFUSALS.clear()


def _store_identity(path: Path) -> tuple[int, int, int] | None:
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_ctime_ns)


def _warn_store_refused(path: Path, message: str) -> None:
    try:
        where = os.path.realpath(path)
    except OSError:  # e.g. a working directory that no longer exists
        where = os.fspath(path)
    key = (where, message, _store_identity(path))
    if key in _WARNED_REFUSALS:
        return
    _WARNED_REFUSALS.add(key)
    print(f"pmcp: {message}", file=sys.stderr)


def cwd_store_confinement(path: Path) -> tuple[Path, str]:
    """The root a checkout file named by its path (``<cwd>/.env.pmcp``) is confined to.

    Its own directory: a repository store is never read through a symlink of
    any kind (Consiliency/pmcp#366), so no other directory is walked. The
    startup load and the gateway's credential-availability check use this;
    every store whose path PMCP builds from a project root is confined to that
    root instead, so a symlinked directory below the root is refused too.
    """
    return path.parent, "project"


def _locate_store(
    scope: StoreScope,
    project: Path | None,
    tenant_id: str | None,
    path: Path | None,
) -> tuple[Path, tuple[Path, str] | None]:
    """``(store path, (confinement root, label) or None)`` for a scope.

    The root is never re-derived from the store path: a repository controls
    every directory below the project root (``.pmcp``, ``tenants``, ``<id>``),
    and :func:`read_confined` opens its root by pathname.
    """
    if scope == "user":
        if path is not None or tenant_id is not None or project is not None:
            raise ValueError("the user store takes no project, tenant or path")
        return resolve_scope_path("user"), None
    if scope == "project":
        if tenant_id is not None:
            raise ValueError("the project store takes no tenant id")
        if path is not None:
            if project is not None:
                raise ValueError("pass a project root or a path, not both")
            return path, cwd_store_confinement(path)
        root = resolve_project_root(project)
        return root / ".env.pmcp", (root, "project")
    if scope == "tenant":
        if tenant_id is None or path is not None:
            raise ValueError("the tenant store takes a tenant id and no path")
        root = resolve_project_root(project)
        return tenant_store_path(root, tenant_id), (root, "project")
    raise ValueError(f"Unsupported secret scope: {scope}")


def _locate_or_warn(
    scope: StoreScope,
    project: Path | None,
    tenant_id: str | None,
    path: Path | None,
    *,
    strict: bool,
    verb: str,
) -> tuple[Path, tuple[Path, str] | None] | None:
    """:func:`_locate_store`, where finding the project root can itself fail.

    Resolving an existing ``--project`` is strict (links before ``..``), so an
    ancestor this process cannot search raises there, before any store is
    opened. A strict reader raises it; a lenient one reads the store as empty
    with one value-free warning, as for any other unreadable store.
    """
    try:
        return _locate_store(scope, project, tenant_id, path)
    except OSError as exc:
        if strict:
            raise
        name = "pmcp.env" if scope != "project" else ".env.pmcp"
        nominal = path if path is not None else Path(name)
        _warn_store_refused(nominal, store_refusal(nominal, exc, verb=verb))
        return None


def _read_confined_text(
    path: Path,
    confinement: tuple[Path, str],
    *,
    strict: bool,
    verb: str,
    max_bytes: int | None = None,
) -> str | None:
    """A repository-controlled store's text through the confined walk.

    ``None`` when it is not there -- absent, a dangling link that stays inside,
    a directory on the way that does not exist (a tenant never written). Every
    other failure -- a link leaving the root, a file that is not regular, a
    loop, no permission, bytes that are not UTF-8 -- raises when ``strict``;
    otherwise the store reads as empty and one value-free line names the file
    and the reason on stderr (:func:`store_refusal`). ``max_bytes`` bounds the
    read; a larger file is such a failure.
    """
    root, label = confinement
    try:
        data = read_confined(path, root, label=label, verb=verb, max_bytes=max_bytes)
        return None if data is None else data.decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        if strict:
            raise
        _warn_store_refused(path, store_refusal(path, exc, verb=verb))
        return None


def _read_user_text(path: Path, *, verb: str) -> str | None:
    """The user store's text for a LENIENT reader, following its link.

    Absence is only ENOENT/ENOTDIR, and that rule decides what a STRICT reader
    does (it raises). A lenient reader -- startup, header lookup, the
    credential check, env stripping, ``pmcp secrets check`` -- treats a user
    store it cannot read (``EACCES``, an unsearchable ``HOME``, bytes that are
    not UTF-8) as a repository store it refuses: one value-free warning, and
    empty. pmcp still starts.
    """
    try:
        return read_env_text(path)
    except (OSError, ValueError) as exc:
        _warn_store_refused(path, store_refusal(path, exc, verb=verb))
        return None


def read_store(
    scope: StoreScope,
    *,
    project: Path | None = None,
    tenant_id: str | None = None,
    path: Path | None = None,
    strict: bool = False,
    verb: str = "read",
) -> dict[str, str]:
    """THE reader of a PMCP credential store; the scope picks how it is read.

    Every ``src/pmcp`` reader of ``pmcp.env``, ``.env.pmcp`` or a tenant
    ``pmcp.env`` goes through this or :func:`load_store`
    (``tests/test_store_reader_inventory.py`` enumerates them from the AST), so
    no call site chooses between following and confining a link:

    * ``user`` -- ``~/.config/pmcp/pmcp.env`` -- follows its link wherever it
      points (:func:`read_env_file`; ``strict``: :func:`_read_env_file_strict`).
    * ``project`` -- ``<project>/.env.pmcp`` for ``project`` (resolved as
      ``--scope project`` resolves it), or the checkout file ``path`` -- and
      ``tenant`` -- ``<project>/.pmcp/tenants/<tenant_id>/pmcp.env`` -- are read
      only through :func:`pmcp.atomic_write.read_confined`, confined to the
      project root the write side uses (for ``path``, :func:`cwd_store_confinement`).
      A link that leaves the root, or a target that is not a regular file, is
      never opened.

    A store that is not there reads as ``{}``. A repository-controlled store
    that is refused reads as ``{}`` with one warning, or raises when ``strict``
    (the feedback gate, and a read before a rewrite, must fail closed).
    """
    located = _locate_or_warn(scope, project, tenant_id, path, strict=strict, verb=verb)
    if located is None:
        return {}
    store_path, confinement = located
    if confinement is None:
        if strict:
            return _read_env_file_strict(store_path)
        text = _read_user_text(store_path, verb=verb)
        if text is None:
            return {}
        return _env_values(dotenv_values(stream=io.StringIO(text), interpolate=False))
    text = _read_confined_text(store_path, confinement, strict=strict, verb=verb)
    if text is None:
        return {}
    return _env_values(dotenv_values(stream=io.StringIO(text), interpolate=False))


# --------------------------------------------------------------------------- #
# A repository-controlled store never populates pmcp's own environment
# (Consiliency/pmcp#372 round 2).
# --------------------------------------------------------------------------- #


#: Credentials loaded from repository-controlled files, kept OUT of
#: ``os.environ``. Filtering what such a file may put into the process
#: environment was a denylist, and a denylist fails open: a proxy variable in
#: another case, ``SSLKEYLOGFILE``, ``LD_PRELOAD`` for a child. Instead nothing
#: it says reaches ``os.environ``; only explicit credential lookups consult
#: these values, through :func:`credential_value`.
#:
#: Keyed by PROJECT ROOT -- the root directory's resolved path plus its
#: ``(st_dev, st_ino)`` (:func:`_root_key`): a lookup for root R answers only
#: from R's own project files -- ``R/.env`` then ``R/.env.pmcp``, first wins --
#: so one project's credential never fills another project's header
#: (Consiliency/pmcp#372 round 8). Each entry is built by ONE builder
#: (:func:`_build_root_entry`) and records the root directory's ``st_ctime_ns``
#: and each source file's identity; a lookup rebuilds the entry, with the same
#: builder, when any of them changed, so a rotated token is picked up without a
#: restart and a new directory that reuses a deleted one's inode never inherits
#: its entry (round 9 N-1). Test-only reset: :func:`reset_repo_credentials`.
@dataclass
class _RootEntry:
    root: Path
    values: dict[str, str]
    #: ``(file name, identity)`` per source file; identity ``None`` when absent.
    #: A NAME, not a path: a cached entry is checked against the files under
    #: the root it is ASKED about, never against a path recorded earlier
    #: (board round 9, codex F002: a renamed root was answered from the file
    #: moved back to its old path).
    sources: tuple[tuple[str, object], ...]
    #: The root directory's ``st_ctime_ns`` when the entry was built.
    stamp: object = None
    #: Every ``(name, value)`` of the files, also one an earlier file hides.
    pairs: frozenset[tuple[str, str]] = frozenset()


_REPO_CREDENTIALS: dict[object, _RootEntry] = {}

#: The root a lookup without an explicit project answers for: the SERVED
#: project root (:func:`serve_project_root` -- ``--project`` when given, else
#: the root discovered from the working directory); ``None`` until a startup
#: load or ``--project`` serves one, and lookups then use the discovered root
#: (:func:`resolve_project_root`). A consumer that knows a more specific root
#: passes it as ``root=`` (Consiliency/pmcp#372 rounds 9 and 12).
_DEFAULT_ROOT: Path | None = None

#: The project files of a root, in precedence order.
_ROOT_FILES = (".env", ".env.pmcp")

#: An identity that never equals a real one: the file changed while it was read.
_CHANGED = object()


def reset_repo_credentials() -> None:
    """Forget every repository-file credential and the default root. **Test-only seam.**"""
    global _DEFAULT_ROOT
    _REPO_CREDENTIALS.clear()
    _DEFAULT_ROOT = None


def set_default_root(root: Path) -> None:
    """The root an unqualified lookup answers for (see :func:`serve_project_root`)."""
    global _DEFAULT_ROOT
    _DEFAULT_ROOT = root


def served_project_root() -> Path | None:
    """The served project root (:func:`serve_project_root`), or ``None`` before one is set."""
    return _DEFAULT_ROOT


def bind_project_root(project: Path | None) -> Path:
    """The concrete project a long-lived object serves, fixed when it is built.

    ``project`` when given, else the served root, else the root discovered from
    the working directory at this moment (:func:`resolve_project_root`). An
    object that loads configs or endpoints (``GatewayServer``, ``GatewayTools``,
    ``ClientManager``) stores this and passes it to every credential lookup it
    makes, so it never re-resolves: a ``chdir`` after construction cannot pair
    its endpoints with another project's credential (Consiliency/pmcp#372 round
    16). A plain function call with no project keeps following the working
    directory.
    """
    return resolve_project_root(project)


def project_scope_root(project: Path | None = None) -> Path | None:
    """The root project-scoped CONFIGURATION is read from, or ``None`` for none.

    ``project`` when given, else the served project root
    (:func:`resolve_project_root`). ``None`` when that root is the operator's
    home directory: home's ``.mcp.json`` and ``.pmcp/manifest.yaml`` are the
    USER sources, already loaded as such, and must not be attributed to a
    project as well (the stop ``find_project_root`` and the overlay walk always
    had). Used by ``.mcp.json`` loading and the project manifest overlay.

    A CLASSIFICATION, never a credential root: its ``None`` means "no project
    config source here", not "the served project". Credentials come from the
    project the caller named (Consiliency/pmcp#372 round 13);
    ``tests/test_store_reader_inventory.py`` fails if this function's answer
    reaches a credential lookup.
    """
    from pmcp.home_identity import is_home

    root = resolve_project_root(project)
    # By identity, not spelling (Consiliency/pmcp#372 round 19) -- and only
    # while home is the operator's: a home a checkout controls is a project
    # like any other, its .mcp.json gated (round 22); is_home answers only for
    # the operator's home (round 23).
    if is_home(root):
        return None
    return root


def ensure_served_project_root() -> Path:
    """The served project root, discovering it from the working directory ONLY if unset.

    Loading the environment never chooses the project (Consiliency/pmcp#372
    round 14, board round 13 codex F001): a lazy startup load -- the first
    credential lookup in a library process -- used to call
    ``serve_project_root(None)`` unconditionally, replacing a root the caller
    had already served (``serve_project_root(B)``) with the launch directory's
    project. Only the first, unset state discovers one; an explicit
    :func:`serve_project_root` call always wins.
    """
    if _DEFAULT_ROOT is None:
        return serve_project_root(None)
    return _DEFAULT_ROOT


def serve_project_root(project: Path | None) -> Path:
    """Make the project this process serves the root every unqualified lookup answers for.

    ``project`` is ``--project`` (``None``: the root discovered from the working
    directory, :func:`resolve_project_root` -- the same root the gateway loads
    ``.mcp.json`` from). A gateway serving project B started from inside
    project A therefore answers B's install child, provision gate, injected
    server credential and availability checks from B's files, as it answers
    B's headers (Consiliency/pmcp#372 round 9).
    """
    root = resolve_project_root(project) if project else _discover_project_root()
    set_default_root(root)
    return root


def repo_credential_names(root: Path | None = None) -> frozenset[str]:
    """The names (never the values) of the credentials root ``root``'s files supply."""
    entry = _root_entry(root)
    return frozenset(entry.values) if entry is not None else frozenset()


def _root_key(root: Path) -> object:
    """``(resolved path, st_dev, st_ino)`` of a root directory.

    The path as well as the inode: a deleted directory's inode can be reused by
    a new directory elsewhere, which must not find the old entry. The entry's
    ``stamp`` (:func:`_root_stamp`) covers a directory recreated at the same
    path.
    """
    identity = _identity(root)
    where = os.path.realpath(root)
    return (where, *identity) if identity is not None else ("path", where)


def _root_stamp(root: Path) -> object:
    """The root directory's ``st_ctime_ns``, or ``None`` when it cannot be looked at."""
    try:
        return os.stat(root).st_ctime_ns
    except OSError:
        return None


def _file_identity(path: Path) -> object:
    """``(st_dev, st_ino, st_mtime_ns, st_ctime_ns, st_size)``, or ``None`` when absent/unreadable.

    ``st_ctime_ns`` as well as the modification time: a file replaced by one
    that reuses its inode, with the old modification time restored, still has
    a new change time, which no one can set (board round 9, grok).
    """
    try:
        if is_absent(path):
            return None
        status = os.lstat(path)
    except OSError:
        return None
    return (
        status.st_dev,
        status.st_ino,
        status.st_mtime_ns,
        status.st_ctime_ns,
        status.st_size,
    )


def _build_root_entry(root: Path) -> _RootEntry:
    """THE builder of a root's repository credentials.

    ``root/.env`` then ``root/.env.pmcp``, each read confined to ``root``
    (:func:`_read_confined_text`; a refused file contributes nothing, with one
    warning), expanded within its own file (:func:`_repository_values`), first
    loaded wins. The identity is taken before and after each read; a file that
    changed in between is recorded as changed, so the next lookup rebuilds.
    """
    values: dict[str, str] = {}
    pairs: set[tuple[str, str]] = set()
    sources: list[tuple[str, object]] = []
    stamp = _root_stamp(root)
    # In the home directory, or above it, a `.env` is the operator's own
    # (load_discovered_dotenv loads it into the environment), not a project file
    # -- unless a checkout controls that directory (_operator_owned_directory).
    operators = _operator_owned_directory(root)
    for name in _ROOT_FILES:
        if operators and name == ".env":
            continue
        store_path = root / name
        before = _file_identity(store_path)
        text = _read_confined_text(
            store_path, (root, "project"), strict=False, verb="load"
        )
        after = _file_identity(store_path)
        sources.append((name, after if after == before else _CHANGED))
        if text is None:
            continue
        for key, value in _repository_values(text, store_path).items():
            if not repository_may_supply(key):
                # Warned here; refused where it would be answered -- the one gate
                # is credential_value, whatever put the name into the entry.
                _warn_store_refused(
                    store_path, describe_ignored_store_env_var(key, store_path.name)
                )
            values.setdefault(key, value)
            pairs.add((key, value))
    return _RootEntry(root, values, tuple(sources), stamp, frozenset(pairs))


def _root_entry(root: Path | None) -> _RootEntry | None:
    """Root ``root``'s entry (default: the served project), rebuilt if it changed.

    No root means the served project root (:func:`resolve_project_root`):
    ``--project``, else the root discovered from the working directory -- the
    same root every other project-scoped input follows. A load never makes
    its own root the default as a side effect (Consiliency/pmcp#372 round 12:
    that made the project of whichever store happened to load first the
    process's project).
    """
    if root is None:
        root = resolve_project_root(None)
    key = _root_key(root)
    entry = _REPO_CREDENTIALS.get(key)
    if (
        entry is None
        or entry.stamp != _root_stamp(root)
        or any(_file_identity(root / name) != ident for name, ident in entry.sources)
    ):
        entry = _build_root_entry(root)
        _REPO_CREDENTIALS[key] = entry
    return entry


#: Variables pmcp -- or a library it runs -- reads from its own environment to
#: decide WHERE files are, WHAT to trust, or WHO may connect. Repository files
#: cannot set them (they never reach the environment); the list remains for ONE
#: purpose: :func:`credential_value` never answers one of these names, or any
#: other variable pmcp reads from its environment, from a repository file -- so
#: a credential lookup that happens to name ``PATH`` or ``Https_Proxy`` cannot
#: hand a repository's value to the caller either. Compared case-insensitively
#: (Windows' environment is, and urllib accepts any ``*_proxy`` in any case).
#: ``tests/test_store_reader_inventory.py`` derives every variable ``src/pmcp``
#: itself reads from the AST and fails until each is classified here; it cannot
#: see what libraries or children read, which is why repository files are kept
#: out of the environment rather than filtered.
PATH_AND_TRUST_ENV_VARS: frozenset[str] = frozenset(
    {
        # Where files are: Path.home()/expanduser, tempfile, XDG and Windows
        # profile directories, uv's tool directory and env file, PMCP's own paths.
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "TMPDIR",
        "TEMP",
        "TMP",
        "UV_TOOL_DIR",
        "UV_ENV_FILE",
        # systemd's credential directory: where the 1Password service-account
        # token is read from (Consiliency/pmcp#487 plan 3.1). Captured once at
        # startup, then removed from the environment.
        "CREDENTIALS_DIRECTORY",
        "PMCP_AUDIT_JSONL",
        "PMCP_LOCK_DIR",
        # Which executable runs (shutil.which, every spawn).
        "PATH",
        "PATHEXT",
        # Who may connect, and with what: the gateway's own listener and auth.
        "PMCP_TRANSPORT",
        "PMCP_HOST",
        "PMCP_PORT",
        "PMCP_AUTH_MODE",
        "PMCP_AUTH_TOKEN",
        "PMCP_OAUTH_ISSUER",
        "PMCP_OAUTH_JWKS_URL",
        "PMCP_OAUTH_AUDIENCE",
        "PMCP_REQUIRED_SCOPES",
        "PMCP_PRINCIPAL_CLAIM",
        "PMCP_PROTECTED_RESOURCE_METADATA_URL",
        "PMCP_AUTHORIZATION_SERVER_ISSUERS",
        "PMCP_ALLOWED_ORIGINS",
        # Where pmcp sends things: the gateway a CLI command talks to (a
        # credential, for `pmcp auth connect`), and the registry it trusts.
        "PMCP_GATEWAY_URL",
        "PMCP_STATUS_SSE_URL",
        "PMCP_REGISTRY_ALLOW_PRIVATE",
        "PMCP_REGISTRY_PRIVATE_ENDPOINT",
        # Read by the HTTP and TLS libraries pmcp uses (httpx, urllib, ssl): a
        # proxy sees every outbound header (any `*_proxy`, any case -- matched
        # by suffix below), a CA bundle decides whom TLS trusts, a key log
        # file receives every session key, netrc supplies credentials.
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "SSLKEYLOGFILE",
        "NETRC",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
    }
)

#: Read by pmcp to decide a path or trust, but decided at the point of use by
#: PROVENANCE instead (``env_key_is_operator_supplied``, the feedback gate's
#: ``untrusted``), which refuses a value from ANY file pmcp loaded -- the user
#: store included -- with its own "Ignoring ..." line or remedy.
PROVENANCE_GATED_ENV_VARS: frozenset[str] = frozenset(
    {
        "PMCP_MANIFEST_PATH",
        "PMCP_CONFIG",
        "PMCP_POLICY",
        "PMCP_FEEDBACK_REPO",
        "PMCP_FEEDBACK_TOKEN",
        "PMCP_STRICT_TOOL_HINTS",
        "PMCP_HOST_SAFE_TOOL_NAMES",
        "PMCP_SKILLS_FIRST_PARTY",
        "PMCP_SKILLS_FIRST_PARTY_SHA256",
    }
)

#: Read by pmcp, and deciding nothing about paths, trust or confinement: tuning.
OPERATIONAL_ENV_VARS: frozenset[str] = frozenset(
    {
        "PMCP_LOG_LEVEL",
        "PMCP_RATE_LIMIT",
        "PMCP_REQUEST_TIMEOUT",
        "PMCP_REQUEST_CEILING_MS",
        "PMCP_STDIO_READ_LIMIT",
        "PMCP_MAX_SPAWNS",
        "PMCP_MAX_LISTEN_STREAMS",
        "PMCP_MAX_SSE_EVENT_SIZE_BYTES",
    }
)

_PMCP_ENVIRONMENT_NAMES = frozenset(
    name.upper()
    for name in PATH_AND_TRUST_ENV_VARS
    | PROVENANCE_GATED_ENV_VARS
    | OPERATIONAL_ENV_VARS
)


def is_pmcp_environment_name(key: str) -> bool:
    """True for a variable pmcp itself reads from its environment, in any case.

    Every classified variable, compared upper-cased, and any name ending in
    ``_proxy`` in any case (urllib's own rule). A repository file never supplies
    such a variable, not even to a credential lookup.
    """
    upper = key.upper()
    return upper in _PMCP_ENVIRONMENT_NAMES or upper.endswith("_PROXY")


#: pmcp's own variable namespace, in any case (a regex rather than
#: ``str.startswith``: the store modules' AST ban reads ``startswith`` as a path
#: containment test).
_PMCP_NAMESPACE = re.compile(r"PMCP_", re.IGNORECASE)


def repository_may_supply(name: str) -> bool:
    """May a repository-controlled file supply the variable ``name``? THE one rule.

    No for anything that decides what pmcp, or a program it starts, loads,
    trusts or connects to: a variable pmcp reads from its own environment
    (:func:`is_pmcp_environment_name`: the classified names in any case, any
    ``*_proxy``), any name in the ``PMCP_`` namespace (any case, classified or
    not), a code-loading variable (``validation.is_dangerous_env_var``:
    ``LD_*``, ``DYLD_*``, ``PYTHON*``, ``NODE_OPTIONS``, ``PATH`` ...), and a
    package-manager or runtime family (``validation.is_package_manager_env_var``:
    ``NPM_CONFIG_*``, ``NODE_*``, ``COREPACK_*`` ...). Everything else is a
    candidate credential. A DENYLIST, so it is the rule only where a value goes
    to the server a repository configured: :func:`credential_value` asks it
    before answering from a repository source (a remote header, a server's
    declared credential), and the repository loader before keeping a binding
    quietly. Anything that moves a repository value into an operator-trusted
    place -- the user store, the environment -- uses the allowlist
    :func:`copy_allowed`, with this as a second layer (Consiliency/pmcp#372
    rounds 5-6).
    """
    from pmcp.validation import is_dangerous_env_var, is_package_manager_env_var

    return not (
        is_pmcp_environment_name(name)
        # The whole PMCP_ prefix, in any case: a variable pmcp starts reading
        # later is refused before anyone classifies it (Consiliency/pmcp#372
        # round 7, N-1).
        or _PMCP_NAMESPACE.match(name) is not None
        or is_dangerous_env_var(name)
        or is_package_manager_env_var(name)
    )


def describe_uncopied_store_entry(variable: str, store_name: str, reason: str) -> str:
    """Value-free: an entry of a repository store that was not copied. The
    name is shown only when it is a plain identifier (:func:`plain_name`)."""
    from pmcp.argument_errors import plain_name

    return f"Not copying {plain_name(variable)} from {store_name}: {reason}."


def declared_credential_names() -> frozenset[str]:
    """Every name a manifest server declares as its credential (lookup keys).

    The packaged manifest plus any approved overlay (``load_manifest``). This is
    how a credential that is not credential-shaped by name -- ``POSTGRES_URL``,
    ``AWS_ACCESS_KEY_ID`` -- may still be copied. A manifest that cannot be
    loaded declares nothing: only credential-shaped names are copied then.
    """
    try:
        from pmcp.manifest.loader import credential_lookup_keys, load_manifest

        names: set[str] = set()
        for server in load_manifest().servers.values():
            names.update(credential_lookup_keys(server))
        return frozenset(names)
    except Exception:  # pragma: no cover - a broken manifest copies less, never more
        return frozenset()


def copy_allowed(name: str, declared: Collection[str]) -> bool:
    """May a repository store's ``name`` move into an operator-trusted store? An ALLOWLIST.

    Only a credential: a name that is credential-shaped by the one pattern pmcp
    already uses (``validation.is_credential_shaped``: ``*_TOKEN``, ``*_KEY``,
    ``*_SECRET(S)``, ``*_PASSWORD``, ``*_CREDENTIAL(S)``, ``*_PAT``, ``*_DSN``,
    ``*_AUTH``), or one a manifest server declares as its credential
    (:func:`declared_credential_names`). Anything else -- ``UV_INDEX_URL``,
    ``PIP_CONFIG_FILE``, ``JAVA_TOOL_OPTIONS``, a new ``PMCP_*`` -- is refused,
    whatever it is: the user store loads into pmcp's environment, and pmcp's own
    spawns (``pmcp upgrade`` runs uv or pip) keep that environment. The
    lookup-side denylist (:func:`repository_may_supply`) stays as a second
    layer: ``NODE_AUTH_TOKEN`` is credential-shaped and still refused
    (Consiliency/pmcp#372 round 6).
    """
    from pmcp.validation import is_credential_shaped

    if not repository_may_supply(name):
        return False
    return is_credential_shaped(name) or name in declared


def copyable_from_repository(
    values: Mapping[str, str],
    store_name: str,
    declared: Collection[str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """The entries of a repository store that may move into an operator's store.

    The user store loads into pmcp's own environment at every start, from any
    directory, so a value copied there from a project file must be a credential
    (:func:`copy_allowed`, an allowlist). It must also not hold ``${``: the user
    store is loaded with expansion, so ``X=${GITHUB_TOKEN}`` would turn into the
    operator's secret under a new name. Each refused entry gets one value-free
    warning; its value is never copied. Returns ``(copyable, refused names)``.
    """
    allowed_names = declared_credential_names() if declared is None else declared
    copyable: dict[str, str] = {}
    refused: list[str] = []
    for key, value in values.items():
        if not copy_allowed(key, allowed_names):
            reason = (
                "only credentials are copied out of a project file -- a "
                "credential-shaped name or one a server declares -- and this is "
                "not one"
            )
        elif "${" in value:
            reason = (
                "its value refers to a variable, and your user store would "
                "expand it from your environment"
            )
        elif "\n" in value or "\r" in value:
            # The store writer refuses a multi-line value for the whole file;
            # skipping it here lets the other credentials still be copied.
            reason = "its value spans more than one line, which a store cannot hold"
        else:
            copyable[key] = value
            continue
        refused.append(key)
        print(
            f"pmcp: {describe_uncopied_store_entry(key, store_name, reason)}",
            file=sys.stderr,
        )
    return copyable, refused


#: Where each name in ``os.environ`` came from, recorded at every insertion
#: pmcp makes (Consiliency/pmcp#487 plan 3.6):
#:
#: * ``external`` -- present before pmcp ran (the shell, systemd, a launcher);
#: * ``home_dotenv`` -- the startup load of the operator's ``~/.env``;
#: * ``user_store`` -- the startup load of ``~/.config/pmcp/pmcp.env``, or a
#:   user-scope ``gateway.auth_connect`` (which wrote that store);
#: * ``auth_connect_project`` -- a project-scope ``gateway.auth_connect``.
#:
#: A ``user_store`` value is never answered from ``os.environ``: the lookup
#: reads the CURRENT store, so a rotation takes effect at the next restart of
#: the server without restarting the gateway. A name in ``os.environ`` with no
#: record was set by this process after the startup load (library use, a
#: test) and is answered from the environment, as before.
EnvOrigin = Literal["external", "home_dotenv", "user_store", "auth_connect_project"]
_ENV_ORIGINS: dict[str, EnvOrigin] = {}

#: Origins whose ``os.environ`` value is the answer until the next start.
_STATIC_ORIGINS = frozenset({"external", "home_dotenv", "auth_connect_project"})


def record_env_origin(name: str, origin: EnvOrigin) -> None:
    """Record where ``os.environ[name]`` came from (see ``_ENV_ORIGINS``)."""
    _ENV_ORIGINS[name] = origin


def record_external_environment() -> None:
    """Record every name already in ``os.environ`` as ``external``.

    Called at the start of the startup load, before any file is read. A name
    already recorded keeps its origin, so a second load (a library caller, a
    test) never relabels what pmcp itself inserted.
    """
    for name in os.environ:
        _ENV_ORIGINS.setdefault(name, "external")


def env_origin(name: str) -> EnvOrigin | None:
    """Where ``os.environ[name]`` came from, or ``None`` when not recorded."""
    return _ENV_ORIGINS.get(name)


def env_origins() -> dict[str, EnvOrigin]:
    """A copy of the origin registry: names only, never values."""
    return dict(_ENV_ORIGINS)


def environment_holds(name: str) -> EnvOrigin | None:
    """The layer that holds ``name`` ahead of the user store, or ``None``.

    In precedence order: ``external`` (also for a name present with no
    record) or ``home_dotenv`` -- a value in ``os.environ`` -- then a
    reference the startup load SKIPPED from ``~/.env`` (``home_dotenv``,
    plan 3.2.5): it is held at its layer although it is not in
    ``os.environ``, and its lookup is refused; then ``auth_connect_project``.
    A lookup answers ``name`` from that layer until the gateway restarts,
    whatever the user store says. ``None`` when no such layer holds it: the
    name is absent, or ``os.environ`` holds a (stale) startup copy of a store
    value.
    """
    ensure_startup_load()
    origin = _ENV_ORIGINS.get(name) if name in os.environ else None
    if name in os.environ and origin not in ("user_store", "auth_connect_project"):
        return "external" if origin is None else origin
    skipped = _SKIPPED_REFERENCES.get(name)
    if skipped in ("home_dotenv", "external"):
        # A reference the startup load skipped (plan 3.2.5) is still HELD at
        # its layer: it outranks the user store and a project-scope
        # auth_connect, and its lookup is refused (reference_not_allowed_here),
        # never answered from a lower layer (Consiliency/pmcp#499 r1 F1).
        return skipped
    if name in os.environ and origin == "auth_connect_project":
        return origin
    return None


def publish_auth_connect_value(scope: str, name: str, value: str) -> bool:
    """Put a credential ``gateway.auth_connect`` just stored into ``os.environ``.

    Never over an ``external`` or ``home_dotenv`` value (Consiliency/pmcp#487):
    those outrank both stores until the gateway restarts, and overwriting them
    would make this process answer differently from a restarted one. Returns
    ``False`` when such a value shadows the write (the caller says so).

    User scope records ``user_store``: the store holds the same value, so later
    rotations of that store entry apply to it. Project scope records
    ``auth_connect_project``: its in-process value is the answer until the
    next start, as before.
    """
    held = environment_holds(name)
    if held in ("external", "home_dotenv"):
        return False
    os.environ[name] = value
    record_env_origin(name, "user_store" if scope == "user" else "auth_connect_project")
    record_pmcp_introduced_keys([name])
    return True


#: The last live read of the user store: ``(identity, raw values)``. The
#: identity is the ``os.stat`` AND ``os.lstat`` of the store path, so an edit
#: of the file, a replaced symlink target and a re-pointed symlink each force
#: a re-read. Test-only reset: :func:`reset_startup_load`.
_LIVE_USER_STORE: tuple[object, dict[str, str | None]] | None = None

#: How recent a change must be for a read not to be cached (see
#: :func:`_read_user_store_live`): generous against coarse timestamps.
_RACY_WINDOW_NS = 2_000_000_000


def _stat_identity(status: os.stat_result) -> tuple[int, ...]:
    return (
        status.st_dev,
        status.st_ino,
        status.st_mode,
        status.st_size,
        status.st_mtime_ns,
        status.st_ctime_ns,
    )


def _read_user_store_live() -> dict[str, str | None] | None:
    """The user store's raw (uninterpolated) entries NOW, for a credential lookup.

    ``None``: no store -- the file is absent, a dangling link, or not the
    operator's (the home directory lies inside a checkout), exactly the cases
    in which the startup load reads nothing. A store that exists but cannot be
    read -- no permission, a directory or fifo at the path, a link loop, bytes
    that are not UTF-8 -- raises :class:`CredentialUnavailableError`
    (``store_unreadable``): unlike the startup load, which warns and goes on,
    a lookup cannot know whether the value it would have read was rotated.
    """
    global _LIVE_USER_STORE
    from pmcp.home_identity import HomeInsideCheckoutError

    try:
        path = resolve_scope_path("user")
    except HomeInsideCheckoutError:
        return None
    except OSError as exc:
        raise CredentialUnavailableError(STORE_UNREADABLE) from exc
    try:
        link = os.lstat(path)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None
        raise CredentialUnavailableError(STORE_UNREADABLE) from exc
    try:
        target = os.stat(path)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None  # a dangling link: no store, as at startup
        raise CredentialUnavailableError(STORE_UNREADABLE) from exc
    if not stat.S_ISREG(target.st_mode):
        raise CredentialUnavailableError(STORE_UNREADABLE)
    # Judged on every lookup, never remembered (Consiliency/pmcp#372 round
    # 30): the startup load refuses a store under a home a checkout controls
    # (load_store), and so does this.
    if not _operator_owned_directory(path.parent.parent.parent):
        return None
    identity = (os.fspath(path), _stat_identity(link), _stat_identity(target))
    cached = _LIVE_USER_STORE
    if cached is not None and cached[0] == identity:
        return cached[1]
    try:
        text = read_env_text(path)
    except (OSError, ValueError) as exc:
        raise CredentialUnavailableError(STORE_UNREADABLE) from exc
    if text is None:
        # Swapped for a non-regular file, or removed, between the stat and
        # the open: unknown, never "no store".
        raise CredentialUnavailableError(STORE_UNREADABLE)
    values = dict(dotenv_values(stream=io.StringIO(text), interpolate=False))
    # A file changed within the filesystem's timestamp granularity of now can
    # change again without changing its identity (an in-place edit of the
    # same length): such a read is not remembered, so the next lookup reads
    # the file again ("racy" timestamps, as git treats its index).
    # Content changes move the modification time; the change time is in the
    # identity, so a link swap or a replaced target still forces a re-read.
    newest = max(link.st_mtime_ns, target.st_mtime_ns)
    if time.time_ns() - newest > _RACY_WINDOW_NS:
        _LIVE_USER_STORE = (identity, values)
    else:
        _LIVE_USER_STORE = None
    return values


def user_store_state() -> Literal["absent", "readable", "unreadable"]:
    """Whether a credential lookup can read the user store now (``pmcp doctor``)."""
    try:
        return "absent" if _read_user_store_live() is None else "readable"
    except CredentialUnavailableError:
        return "unreadable"


def _interpolated_store_values(
    raw: Mapping[str, str | None],
) -> dict[str, str | None]:
    """The store's entries expanded as the startup load expands them.

    python-dotenv's ``dotenv_values`` (``override=True``): each ``${X}`` is
    looked up in the entries defined earlier in the file, then the process
    environment. The environment here is the one a fresh start would have
    seen when it loaded the store -- the external environment and the static
    ``~/.env`` values -- never a stale startup copy of a store value or a
    project-scope ``auth_connect`` write, and never a 1Password control name,
    which the startup load removes and a library process may have set since.
    """
    from dotenv.variables import parse_variables

    base: dict[str, str | None] = {
        key: value
        for key, value in os.environ.items()
        if _ENV_ORIGINS.get(key) not in ("user_store", "auth_connect_project")
        and not _is_op_control_name(key)
    }
    resolved: dict[str, str | None] = {}
    for key, value in raw.items():
        if value is None:
            resolved[key] = None
            continue
        env = dict(base)
        env.update(resolved)
        resolved[key] = "".join(atom.resolve(env) for atom in parse_variables(value))
    return resolved


def _current_user_store_value(key: str) -> str | None | object:
    """``key``'s value in the CURRENT user store, or ``_ABSENT``.

    Absent: no store, no entry, an entry with no ``=`` (the startup load skips
    it), or a name no file may set (``HOME``). Raises
    :class:`CredentialUnavailableError` for a store that cannot be read.
    """
    stored = _current_user_store_value_sourced(key)
    if stored is _ABSENT:
        return _ABSENT
    return cast("tuple[str | None, str]", stored)[0]


def _current_user_store_value_sourced(key: str) -> tuple[str | None, str] | object:
    """``(value, source kind)`` of ``key`` in the CURRENT user store, or ``_ABSENT``.

    The kind is ``user_store``, except for a value that only BECAME
    reference-shaped by interpolation (``X=${Y}`` with ``Y`` an
    ``op://`` string from the environment or ``~/.env``): ``interpolated``,
    which is never trusted (plan 3.6: classification after interpolation).
    """
    if _never_loaded_name(key):
        return _ABSENT
    raw = _read_user_store_live()
    if raw is None or raw.get(key) is None:
        return _ABSENT
    value = _interpolated_store_values(raw)[key]
    kind = "user_store"
    if value is not None and _is_reference_shaped(value) and value != raw[key]:
        kind = "interpolated"
    return value, kind


_ABSENT = object()


def credential_value(
    key: str,
    *,
    environ: bool = True,
    repository: Mapping[str, str] | None = None,
    startup_files: bool = True,
    root: Path | None = None,
) -> str | None:
    """The credential named ``key``: THE one gate every credential read goes through.

    Every lookup that resolves a name in ``src/pmcp`` -- a server's declared
    credential, a remote ``${VAR}`` header (project and tenant), the
    availability checks, ``pmcp secrets check`` -- calls this (directly, or
    through :func:`credential_lookup`), and nothing else reads the credential
    map or a store's values (``tests/test_store_reader_inventory.py``).
    Sources, in order:

    1. the environment layer (``environ``): a value pmcp did not take from the
       user store (``external``, ``home_dotenv``, ``auth_connect_project``,
       or unrecorded -- see ``_ENV_ORIGINS``) is answered from ``os.environ``;
       otherwise the CURRENT user store is read (:func:`_read_user_store_live`,
       cached by file identity) and expanded as the startup load expands it,
       so a key rotated, added or deleted there, or a store created after
       startup, is seen at the next lookup (Consiliency/pmcp#487). A store
       that exists but cannot be read raises
       :class:`CredentialUnavailableError` (``store_unreadable``), which stops
       this lookup and the caller's remaining lookup keys;
    2. ``repository`` -- a TENANT store's values (``remote_auth``), the one
       layer between the user store and the project credentials;
    3. the project files of ONE root (``startup_files``): ``root``, else the
       served project root (:func:`serve_project_root`) -- its ``.env``, then
       its ``.env.pmcp``, first wins -- never another root's.

    ``environ=False`` (tenant isolation) never reads the user store.

    Precedence is decided by MEMBERSHIP, not truthiness: the first source that
    HAS the name decides, and an empty value there means "unavailable" -- an
    operator's exported ``BRAVE_API_KEY=""`` is never filled from a project file.
    A name absent from the user store (deleted, or never there) continues to
    the next layer, exactly as after a restart (plan section 9).
    A blank value or an unfilled placeholder (``${NAME}``, or ``$KEY`` for the
    ``key`` itself) is no credential either, whichever source has it.
    A name a repository may not supply (:func:`repository_may_supply`: pmcp's
    own variables in any case, any ``*_proxy``, code-loading and package-manager
    families) is never answered from a repository source.

    No answer is given before the startup load has run
    (:func:`ensure_startup_load`; idempotent, and it never changes the served
    root): it records which names are external, and a library caller's first
    lookup would otherwise answer from a different map than later ones
    (Consiliency/pmcp#372 round 15, board round 14 codex F001).
    """
    ensure_startup_load()
    sourced = credential_value_sourced(
        key,
        environ=environ,
        repository=repository,
        startup_files=startup_files,
        root=root,
    )
    return None if sourced is None else str(sourced)


class SourcedValue(str):
    """A credential value that remembers which layer answered it (plan 3.2.3).

    A ``str`` -- every caller that treats a lookup's answer as a string keeps
    working -- with ``source``, one of ``secret_refs.SOURCE_KINDS``. Consumers
    that inject the value into a config record ``source`` in
    ``ResolvedServerConfig.credential_sources`` and store ``str(value)``.
    """

    source: str

    def __new__(cls, value: str, source: str) -> SourcedValue:
        instance = super().__new__(cls, value)
        instance.source = source
        return instance

    def __reduce__(self) -> tuple[Any, ...]:
        return (SourcedValue, (str(self), self.source))


#: ``os.environ`` origin -> credential source kind.
_ORIGIN_SOURCE: dict[str | None, str] = {
    None: "environment",
    "external": "environment",
    "home_dotenv": "home_dotenv",
    "auth_connect_project": "auth_connect_project",
}


def credential_value_sourced(
    key: str,
    *,
    environ: bool = True,
    repository: Mapping[str, str] | None = None,
    startup_files: bool = True,
    root: Path | None = None,
    past_blank: bool = False,
) -> SourcedValue | None:
    """:func:`credential_value`, with the layer that answered (``value.source``)."""
    from pmcp.manifest.loader import is_usable_credential_value

    value = credential_as_set(
        key,
        environ=environ,
        repository=repository,
        startup_files=startup_files,
        root=root,
        past_blank=past_blank,
    )
    return value if is_usable_credential_value(value, key) else None


def credential_as_set(
    key: str,
    *,
    environ: bool = True,
    repository: Mapping[str, str] | None = None,
    startup_files: bool = True,
    root: Path | None = None,
    past_blank: bool = False,
) -> SourcedValue | None:
    """What the first source that has ``key`` holds, also when it is blank or an
    unfilled placeholder. For :func:`credential_value_sourced`, and for a
    diagnosis that says so.

    Source kinds: ``environment`` (the process environment, whoever set it),
    ``home_dotenv``, ``auth_connect_project``, ``user_store`` (the live user
    store), ``interpolated`` (a store value whose ``${...}`` expansion made it
    reference-shaped: the reference text came from elsewhere), ``tenant``,
    ``project_files``. Only ``user_store`` is a trusted source for a secret
    reference (plan 3.2.2).

    A reference-shaped ``~/.env`` value is never put into the environment
    (plan 3.2.5); its name still shadows the user store, and a lookup of it
    raises ``reference_not_allowed_here``.

    A 1Password control name (``OP_SERVICE_ACCOUNT_TOKEN`` and its family) is
    never answered from the environment: the startup load removes these names,
    but a program that uses pmcp as a library can set one afterwards. A lookup
    that finds one there raises ``op_name_not_allowed`` (plan 3.1).

    ``past_blank``: a name left blank in the project's ``.env`` does not hide a value
    in its ``.env.pmcp``, where ``pmcp secrets set --scope project`` puts one.

    The key of a package that an agent found is never answered here, whoever
    asks: only :func:`package_key_values` reads one.
    """
    ensure_startup_load()
    if is_package_key_name(key):
        return None
    if environ:
        if key in os.environ and _is_op_control_name(key):
            raise CredentialUnavailableError(OP_NAME_NOT_ALLOWED)
        if key in os.environ and _ENV_ORIGINS.get(key) not in (
            "user_store",
            "auth_connect_project",
        ):
            value = os.environ[key]
            if not value:
                return None
            return SourcedValue(
                value, _ORIGIN_SOURCE.get(_ENV_ORIGINS.get(key), "environment")
            )
        if _SKIPPED_REFERENCES.get(key) in ("home_dotenv", "external"):
            # ``~/.env`` held a reference for this name: it outranks the user
            # store (plan 3.6), so it is the answer -- refused (plan 3.2.2).
            raise CredentialUnavailableError(REFERENCE_NOT_ALLOWED_HERE)
        if key in os.environ and _ENV_ORIGINS.get(key) == "auth_connect_project":
            value = os.environ[key]
            return SourcedValue(value, "auth_connect_project") if value else None
        stored = _current_user_store_value_sourced(key)
        if stored is not _ABSENT:
            stored_value, kind = cast("tuple[str | None, str]", stored)
            return SourcedValue(stored_value, kind) if stored_value else None
    repository_may_answer = repository_may_supply(key)
    if repository_may_answer and repository is not None and key in repository:
        value = repository[key]
        return SourcedValue(value, "tenant") if value else None
    if repository_may_answer and startup_files:
        entry = _root_entry(root)
        if entry is not None and key in entry.values:
            value = entry.values[key]
            if past_blank and not value.strip():
                pairs = entry.pairs
                value = next((v for k, v in pairs if k == key and v.strip()), "")
            return SourcedValue(value, "project_files") if value else None
    return None


def package_key_values(package: str, variables: Iterable[str]) -> dict[str, str]:
    """The values stored for the npm ``package``, by ``variable``: THE lookup for
    a server that an agent found. A variable with none is left out. For no
    ``variables`` the store is not read.

    Only the user's store counts, as it is now. Nothing else is asked, and the
    plain name never. The value is taken as it is written: a ``${...}`` in it
    would bring in another key. Raises :class:`CredentialUnavailableError` when
    the store cannot be read, or holds a secret reference for one of them.
    """
    from pmcp.manifest.loader import is_usable_credential_value

    if not (names := tuple(variables)):
        return {}
    stored = _read_user_store_live() or {}
    found = {name: stored.get(storage_name(package, name)) for name in names}
    if any(
        value is not None and _is_reference_shaped(value) for value in found.values()
    ):
        raise CredentialUnavailableError(REFERENCE_NOT_ALLOWED_HERE)
    return {
        name: value
        for name, value in found.items()
        if value is not None and is_usable_credential_value(value, name)
    }


def credential_unavailable_reason(
    keys: Iterable[str],
    *,
    root: Path | None = None,
    lookup: Callable[[str], str | None] | None = None,
) -> str | None:
    """The typed reason the first of ``keys`` that decides failed with, or ``None``.
    ``lookup``: the server's own (``config.loader.main_key_lookup``).

    Walks the keys in lookup order, as every consumer does: a key that answers
    makes the credential available (``None``); a typed answer stops the walk
    and is returned; a key not found anywhere moves to the next key.
    """
    find = lookup or credential_lookup(root)
    for key in keys:
        try:
            if find(key):
                return None
        except CredentialUnavailableError as exc:
            return exc.reason
    return None


def first_credential(
    keys: Iterable[str], lookup: Callable[[str], str | None]
) -> tuple[str, str] | None:
    """``(key, value)`` of the first of ``keys`` ``lookup`` answers, or ``None``.

    A :class:`CredentialUnavailableError` from ``lookup`` propagates: the walk
    stops at the first typed answer and never tries the legacy key after it.
    """
    for key in keys:
        value = lookup(key)
        if value:
            return key, value
    return None


#: The most ``pmcp doctor`` reads of one tenant store. A store is a few lines;
#: a repository can ship any file at that path.
TENANT_SCAN_MAX_BYTES = 1024 * 1024


@dataclass(frozen=True)
class TenantStoreNames:
    """The names a project's tenant stores hold, from one read of each file."""

    names: frozenset[str] = frozenset()
    #: The tenants whose file is larger than :data:`TENANT_SCAN_MAX_BYTES`: not
    #: read, so what it holds is unknown. A caller must say so.
    too_large: tuple[str, ...] = ()


def tenant_store_names(root: Path | None = None) -> TenantStoreNames:
    """Every name held by any tenant store under ``root``: names only.

    Each file is read once, as :func:`repository_values` reads it (confined;
    a refused file contributes nothing, with one warning), and never past
    :data:`TENANT_SCAN_MAX_BYTES`.
    """
    names: set[str] = set()
    too_large: list[str] = []
    for tenant_id in _tenant_ids(root):
        located = _locate_or_warn(
            "tenant", root, tenant_id, None, strict=False, verb="read"
        )
        if located is None:
            continue
        store_path, confinement = located
        assert confinement is not None
        try:
            text = _read_confined_text(
                store_path,
                confinement,
                strict=True,
                verb="read",
                max_bytes=TENANT_SCAN_MAX_BYTES,
            )
        except (OSError, ValueError) as exc:
            _warn_store_refused(store_path, store_refusal(store_path, exc, verb="read"))
            if isinstance(exc, FileTooLargeError):
                too_large.append(tenant_id)
            continue
        if text is not None:
            names.update(_repository_values(text, store_path))
    return TenantStoreNames(frozenset(names), tuple(too_large))


def credential_layers(
    key: str,
    *,
    root: Path | None = None,
    tenants: TenantStoreNames | None = None,
) -> list[str]:
    """Every layer that HOLDS ``key``, for ``pmcp doctor``: names only, never values.

    ``environment (external)``, ``environment (home_dotenv)``,
    ``environment (auth_connect_project)``, ``user store``, ``tenant store``,
    ``project files``. The first is the one a lookup answers from; the rest
    are what deleting that one would expose.

    An unreadable user store is NOT a layer: whether it holds ``key`` is
    unknown, so it is never reported as confirmed membership (a duplicate or
    a fallback). ``pmcp doctor`` reports the unreadable store on its own
    (Consiliency/pmcp#489 round 1, ASTRA-2). A tenant store is a layer when
    any tenant of the project holds ``key`` (GROK-N2): a remote header
    lookup for that tenant answers from it after the user store. A caller that
    asks about many keys passes ``tenants`` (:func:`tenant_store_names`), so
    each tenant file is read once and not once per key (Consiliency/pmcp#498).
    """
    ensure_startup_load()
    layers: list[str] = []
    held = environment_holds(key)
    if held is not None:
        layers.append(f"environment ({held})")
    try:
        if _current_user_store_value(key) is not _ABSENT:
            layers.append("user store")
    except CredentialUnavailableError:
        pass
    if repository_may_supply(key):
        if tenants is None:
            tenants = tenant_store_names(root)
        if key in tenants.names:
            layers.append("tenant store")
        entry = _root_entry(root)
        if entry is not None and key in entry.values:
            layers.append("project files")
    return layers


def _tenant_ids(root: Path | None) -> list[str]:
    """The valid tenant ids with a directory under ``<root>/.pmcp/tenants``: names only."""
    tenants = resolve_project_root(root) / ".pmcp" / "tenants"
    try:
        with os.scandir(tenants) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return []
    return [
        name for name in names if TENANT_ID_PATTERN.fullmatch(name) and name.strip(".")
    ]


#: Has this process run the startup load (``cli.load_startup_env``)? Set by it;
#: a diagnostic in a process that never ran it runs it first, so every reader
#: sees the same map. Test-only reset: :func:`reset_startup_load`.
_STARTUP_LOADED = False


def mark_startup_loaded() -> None:
    """Record that ``cli.load_startup_env`` built the credential map."""
    global _STARTUP_LOADED
    _STARTUP_LOADED = True


def reset_startup_load() -> None:
    """Forget that the startup load ran, and what it recorded. **Test-only seam.**

    Also clears the origin registry (``_ENV_ORIGINS``) and the cached live
    read of the user store, which the startup load's state consists of.
    """
    global _STARTUP_LOADED, _LIVE_USER_STORE
    _STARTUP_LOADED = False
    _ENV_ORIGINS.clear()
    _SKIPPED_REFERENCES.clear()
    _STARTUP_USER_STORE_NAMES.clear()
    _PASSED_OVER.clear()
    _LIVE_USER_STORE = None


def ensure_startup_load() -> None:
    """Build the credential map the way a ``pmcp`` process does, once.

    The runtime reads repository credentials from ONE map, built by the startup
    load (the discovered ``.env``, the user store into the environment, the
    served project's ``.env.pmcp``) and extended by the same loader
    (:func:`load_store`) whenever another store is consulted. A diagnostic that
    runs in a process which never ran the startup load runs it here rather than
    reading the stores itself, so it cannot merge them in a different order
    (Consiliency/pmcp#372 round 7).
    """
    if _STARTUP_LOADED:
        return
    from pmcp.cli import load_startup_env

    # Lazy: load what the startup load loads, but choose no served root --
    # only ``pmcp`` itself (main) or an explicit serve_project_root does.
    load_startup_env(choose_root=False)


def credential_lookup(project: Path | None = None) -> Callable[[str], str | None]:
    """The one credential lookup: runtime and diagnostics read the same entries.

    :func:`credential_value` for root ``project`` (``None``: the served project
    root), which runs the startup load before it answers -- exactly what the provision gate, the install child and the
    gateway's credential check read for that root. Remote ``${VAR}`` headers,
    ``pmcp doctor`` and ``pmcp secrets check`` call this;
    ``tests/test_credential_parity.py`` checks their verdicts against the
    runtime's (Consiliency/pmcp#372 rounds 5-8).
    """
    root = None if project is None else resolve_project_root(project)

    def lookup(key: str) -> str | None:
        return credential_value(key, root=root)

    return lookup


def describe_ignored_store_env_var(variable: str, store_name: str) -> str:
    """Value-free: a variable a repository file may not supply
    (:func:`repository_may_supply`), named only when it is a plain identifier."""
    from pmcp.argument_errors import plain_name

    # A provenance-gated variable is refused from the user store as well.
    or_store = (
        ""
        if variable.upper() in PROVENANCE_GATED_ENV_VARS
        else " (or set it in ~/.config/pmcp/pmcp.env)"
    )
    return (
        f"Ignoring {plain_name(variable)} in {store_name}: a project file supplies credentials "
        "only, and this variable decides what pmcp or a program it starts loads, "
        f"trusts or connects to, so export it in the shell that starts pmcp{or_store}."
    )


def describe_unresolved_store_value(variable: str, store_name: str) -> str:
    """Value-free: a repository file's value refers to a variable it does not
    define; the binding is named only when it is a plain identifier."""
    from pmcp.argument_errors import plain_name

    return (
        f"Ignoring {plain_name(variable)} in {store_name}: its value refers to a variable the "
        "file does not define, and a project file's values are never expanded from "
        "your environment or your user store."
    )


def _repository_values(text: str, store_path: Path) -> dict[str, str]:
    """A repository file's values, ``${X}`` expanded from the SAME file only.

    Parsed with ``interpolate=False``, then each ``${X}`` is expanded from the
    keys defined EARLIER in the same file (python-dotenv's own order), or from
    its ``${X:-default}``. A reference to anything else -- the operator's
    environment, the user store, another file -- is never expanded: the whole
    binding is unavailable, with one value-free warning. Otherwise
    ``LEAK=${PMCP_AUTH_TOKEN}`` would copy an operator secret into a new,
    unrestricted name that a repository-configured header then sends
    (Consiliency/pmcp#372 round 3). ``$X`` without braces is a literal, as
    python-dotenv reads it.
    """
    from dotenv.variables import Variable, parse_variables

    resolved: dict[str, str] = {}
    raw = dotenv_values(stream=io.StringIO(text), interpolate=False)
    for key, value in raw.items():
        if value is None:
            continue
        parts: list[str] = []
        for atom in parse_variables(value):
            if isinstance(atom, Variable):
                if atom.name in resolved:
                    parts.append(resolved[atom.name])
                elif atom.default is not None:
                    parts.append(atom.default)
                else:
                    _warn_store_refused(
                        store_path,
                        describe_unresolved_store_value(key, store_path.name),
                    )
                    break
            else:
                parts.append(atom.resolve({}))
        else:
            resolved[key] = "".join(parts)
    return resolved


def repository_values(
    scope: StoreScope,
    *,
    project: Path | None = None,
    tenant_id: str | None = None,
) -> dict[str, str]:
    """A project or tenant store's credentials, for ``credential_value(repository=...)``.

    Read as :func:`read_store` reads it (confined; a refused store is empty with
    one warning), expanded within the file only (:func:`_repository_values`).
    """
    if scope == "user":
        raise ValueError("the user store is the operator's: use read_store")
    located = _locate_or_warn(
        scope, project, tenant_id, None, strict=False, verb="read"
    )
    if located is None:
        return {}
    store_path, confinement = located
    assert confinement is not None
    text = _read_confined_text(store_path, confinement, strict=False, verb="read")
    if text is None:
        return {}
    return _repository_values(text, store_path)


def load_store(
    scope: StoreScope,
    *,
    path: Path | None = None,
    project: Path | None = None,
    verb: str = "load",
) -> None:
    """Load a credential store: the user store into ``os.environ``, any other aside.

    The one way ``src/pmcp`` loads a dotenv file. It reads exactly as
    :func:`read_store` does (the user store follows its link; a
    repository-controlled file is read confined, and a refused one loads
    nothing, with one warning). The user store is the operator's and is loaded
    with ``load_dotenv(override=False)`` as before. A repository-controlled file
    goes into the credential map instead (:func:`credential_value`), never into
    the process environment.
    """
    located = _locate_or_warn(scope, project, None, path, strict=False, verb=verb)
    if located is None:
        return
    store_path, confinement = located
    if confinement is None:
        # The user store is the operator's only while no checkout controls
        # the home directory it lives under (Consiliency/pmcp#372 round 21,
        # board round 20 grok F001: with HOME inside a checkout, the
        # repository wrote "the user store"). A link from a clean home into a
        # dotfiles repository is still the operator's.
        text = _read_user_text(store_path, verb=verb)
        if text is None:
            return  # refused, with its own warning
        if not _operator_owned_directory(store_path.parent.parent.parent):
            # The verb spelled out: a migration guide may quote this line, and
            # its checker matches quotes against literal text.
            if verb == "load":
                message = (
                    f"refusing to load {store_path.name}: the home directory "
                    "lies inside a checkout"
                )
            else:
                message = (
                    f"refusing to read {store_path.name}: the home directory "
                    "lies inside a checkout"
                )
            _warn_store_refused(store_path, message)
            return
        _load_operator_text(text, store_path.name, "user_store")
        return
    # A repository file is one of its root's project files: (re)build that
    # root's entry with THE builder (_build_root_entry).
    root = confinement[0]
    _REPO_CREDENTIALS[_root_key(root)] = _build_root_entry(root)


def _identity(path: Path) -> tuple[int, int] | None:
    """``(st_dev, st_ino)``, or ``None`` when absent or when it cannot be looked at.

    Absence is :func:`pmcp.atomic_write.is_absent`'s; any other failure to look
    means "not provably the operator's", so a file is then treated as a
    repository's -- the safer reading.
    """
    try:
        if is_absent(path):
            return None
        status = os.stat(path)
    except OSError:
        return None
    return (status.st_dev, status.st_ino)


#: Never set from a file pmcp loads: where the operator's files are is decided
#: by the real environment (or the passwd database when HOME is unset) before
#: any file is read (Consiliency/pmcp#372 round 21, board round 20 grok F001:
#: a shipped ``HOME=.`` was honoured).
_NEVER_LOADED = frozenset(
    {
        "HOME",
        "USERPROFILE",
        # The 1Password service account and its family (Consiliency/pmcp#487
        # plan 3.1): never from a file, so no store or ``~/.env`` can choose
        # the account, the token, or where ``op`` keeps its state.
        "OP_SERVICE_ACCOUNT_TOKEN",
        "CREDENTIALS_DIRECTORY",
        "OP_CONNECT_TOKEN",
        "OP_CONNECT_HOST",
        "OP_CONFIG_DIR",
        "OP_CACHE",
        "OP_ACCOUNT",
    }
)


def _never_loaded_name(key: str) -> bool:
    """``_NEVER_LOADED``, plus every ``OP_SESSION_*``."""
    upper = key.upper()
    return upper in _NEVER_LOADED or _OP_SESSION_NAMESPACE.match(upper) is not None


#: ``OP_SESSION_*`` (a regex: the store modules' AST ban reads ``startswith``
#: as a path containment test).
_OP_SESSION_NAMESPACE = re.compile(r"OP_SESSION_")


def _is_op_control_name(name: str) -> bool:
    from pmcp.secret_refs import is_op_control_name

    return is_op_control_name(name)


def _is_reference_shaped(value: str) -> bool:
    from pmcp.secret_refs import is_reference_shaped

    return is_reference_shaped(value)


#: Names whose reference-shaped value the startup load SKIPPED (plan 3.2.5),
#: with the class of the file that held it. Never published into
#: ``os.environ``: no child inherits a reference, and a ``~/.env`` reference
#: still shadows the store (its lookup is ``reference_not_allowed_here``).
_SKIPPED_REFERENCES: dict[str, EnvOrigin] = {}


#: Every name the startup load found in the user store, whether or not it
#: was inserted (an external value of the same name wins). ``secret_refs``
#: withholds its capability when such a credential name arrived as external
#: environment: the launcher loads the store into the environment
#: (``EnvironmentFile=``), so a reference written there would reach pmcp
#: through the untrusted environment (plan 3.10).
_STARTUP_USER_STORE_NAMES: set[str] = set()


#: Names the startup load found with a value in an operator file but did not
#: take, because the variable was set already (also when it is set but empty),
#: with the first such file.
_PASSED_OVER: dict[str, EnvOrigin] = {}


def passed_over(name: str) -> EnvOrigin | None:
    """The operator file whose value for ``name`` the environment hides, if any."""
    return _PASSED_OVER.get(name)


def startup_user_store_names() -> frozenset[str]:
    """Names (never values) the startup load found in the user store."""
    return frozenset(_STARTUP_USER_STORE_NAMES)


def skipped_references() -> dict[str, EnvOrigin]:
    """Names (never values) whose reference the startup load skipped, by class."""
    return dict(_SKIPPED_REFERENCES)


def _load_operator_text(text: str, name: str, origin: EnvOrigin) -> None:
    """Load an operator file's text into ``os.environ``, never overriding.

    ``load_dotenv(override=False)`` as before, except that HOME (and
    USERPROFILE, and the 1Password control names) are never taken from a
    file. ``origin`` is the caller's class (``home_dotenv`` for ``~/.env``,
    ``user_store`` for the user store), recorded for every name this inserts
    (Consiliency/pmcp#487).

    A reference-shaped value (after interpolation) is never published into
    ``os.environ`` (plan 3.2.5): the name is recorded in
    ``_SKIPPED_REFERENCES`` with ``origin``. A credential lookup resolves a
    store reference from the live store; a ``~/.env`` reference is refused.
    """
    from dotenv import dotenv_values

    for key, value in dotenv_values(stream=io.StringIO(text)).items():
        if is_package_key_name(key):
            continue  # read from the store when its package starts, never kept
        if origin == "user_store" and value is not None:
            _STARTUP_USER_STORE_NAMES.add(key)
        if value is None or key in os.environ:
            if value and value.strip():
                _PASSED_OVER.setdefault(key, origin)
            continue
        if _SKIPPED_REFERENCES.get(key) == "home_dotenv":
            continue  # a skipped ``~/.env`` reference still shadows the store
        if _never_loaded_name(key):
            from pmcp.argument_errors import plain_name

            print(
                f"pmcp: Ignoring {plain_name(key)} in {name}: "
                + (
                    "the 1Password service account is never configured by a "
                    "file pmcp loads"
                    if key.upper() not in ("HOME", "USERPROFILE")
                    else "where the operator's files are is never set by a file pmcp loads"
                ),
                file=sys.stderr,
            )
            continue
        if _is_reference_shaped(value):
            _SKIPPED_REFERENCES.setdefault(key, origin)
            continue
        os.environ[key] = value
        record_env_origin(key, origin)


def _operator_owned_directory(directory: Path) -> bool:
    """Is ``directory`` home or above it, by identity, with no checkout controlling it?

    ``home_identity.is_operator_owned`` without the default-store directories,
    for the home directory pinned by the startup load.
    """
    from pmcp.home_identity import is_operator_owned

    return is_operator_owned(directory, store_directories=False)


def home_dotenv_names() -> frozenset[str]:
    """The names the operator's ``~/.env`` sets NOW: never their values."""
    return frozenset(name for name, _value in _home_dotenv_pairs())


def _home_dotenv_pairs() -> set[tuple[str, str]]:
    """What the operator's ``~/.env`` sets NOW, each value as it is written and
    as a shell that loads the file has it.

    Read from the file, not from this process's environment (whose external
    values hide what the file sets): the file the startup load finds, when it
    is the operator's, and ``~/.env`` itself, which a gateway installed
    elsewhere may find. One that exists and cannot be read raises
    :class:`CredentialUnavailableError` (``store_unreadable``).
    """
    from dotenv import find_dotenv

    from pmcp.home_identity import optional_home_path

    candidates = [Path(found)] if (found := find_dotenv()) else []
    home = optional_home_path(".env")
    if home is not None and home not in candidates:
        candidates.append(home)
    pairs: set[tuple[str, str]] = set()
    for path in candidates:
        if not _operator_owned_directory(path.parent):
            continue  # a repository's: never loaded into the environment
        try:
            text = read_env_text(path)
        except (OSError, ValueError) as exc:
            raise CredentialUnavailableError(STORE_UNREADABLE) from exc
        if text is not None:
            for expand in (False, True):
                parsed = dotenv_values(stream=io.StringIO(text), interpolate=expand)
                pairs.update((k, v) for k, v in parsed.items() if v is not None)
    return pairs


def load_discovered_dotenv(path: Path) -> None:
    """Load the ``.env`` python-dotenv's startup walk found, by WHERE it is.

    The walk starts at pmcp's installed files. The file is the operator's only
    when it sits in the home directory itself or in an ANCESTOR of it -- a
    ``uv tool`` or ``pip --user`` install's walk reaches ``~/.env`` -- and then
    it loads into the environment as before, following its link, with no
    warning. Anywhere else it is a repository's: pmcp installed in a checkout's
    ``.venv`` (``uv run``, ``pip install -e``, ``pip install -r
    requirements.txt``) reaches that checkout's ``.env`` whatever marker files
    the checkout has, so it is read confined, into the credential map
    (Consiliency/pmcp#372 round 3: a marker-file test let a ``setup.py`` or
    ``requirements.txt`` checkout's ``.env`` through).
    """
    # The operator's only if no checkout controls its directory
    # (Consiliency/pmcp#372 round 21, board round 20 grok F001: a checkout
    # that ENCLOSES home owns home's ancestors, and its `.env` there is the
    # repository's -- read confined, into the credential map, never the
    # environment).
    if not _operator_owned_directory(path.parent):
        load_store("project", path=path)
        return
    text = _read_user_text(path, verb="load")
    if text is not None:
        _load_operator_text(text, path.name, "home_dotenv")


#: For pmcp alone: who may use this gateway, and its reports to GitHub.
PMCPS_OWN_TOKENS = frozenset({"PMCP_AUTH_TOKEN", "PMCP_FEEDBACK_TOKEN"})


def _never_inherited(name: str) -> bool:
    """Does ``name`` stay in pmcp, whatever program it starts?"""
    upper = name.upper()
    return (
        (_never_loaded_name(name) and upper not in ("HOME", "USERPROFILE"))
        or is_package_key_name(name)
        or upper in PMCPS_OWN_TOKENS
    )


def passes_exported(name: str, value: object) -> bool:
    """Is ``value``, which an entry or an overlay sets for ``name``, ``${name}``: the
    exported variable of that name?

    The process then gets ``name`` as it inherits an exported variable, instead of
    this text, so the line gives it nothing that it would not get without it. Any
    other ``${...}`` is text. So is this one for what no process inherits, and for a
    variable that decides which code a program loads (``PATH``, ``NODE_OPTIONS``):
    each process has the user's without a line, and no file is to speak about them.
    """
    from pmcp.validation import is_dangerous_env_var

    return value == f"${{{name}}}" and not (
        _never_inherited(name) or is_dangerous_env_var(name)
    )


def child_process_env(
    overlay: Mapping[str, str] | None = None,
    *,
    base: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The environment for a subprocess pmcp spawns: THE builder.

    ``base`` (default: pmcp's own environment -- the shell plus the user store;
    a repository file never reaches it) plus ``overlay``. A downstream server's
    spawn uses :func:`sanitized_subprocess_env`, which builds on this and strips
    PMCP-managed credentials. ``tests/test_store_reader_inventory.py`` fails on
    any spawn in ``src/pmcp`` whose ``env=`` does not come from a builder.
    """
    env = dict(os.environ if base is None else base)
    if base is None:
        # pmcp's own tokens stay here. An entry that sets one passes it on.
        # The 1Password control names are never INHERITED from pmcp's own
        # environment (Consiliency/pmcp#487 plan 3.1): only ``op`` gets the
        # token, from its own builder. An explicit ``base`` is an environment
        # the caller already built -- a server's own env included (the update
        # probe, #499 r1 N4) -- and an overlay is governed by plan 3.2.4.
        for name in [n for n in env if _never_inherited(n)]:
            env.pop(name, None)
    if overlay:
        env.update(overlay)
    return env


def read_env_file(path: Path) -> dict[str, str]:
    """Read .env key/value pairs from path, following a symlink.

    The user-store half of :func:`read_store`; nothing in ``src/pmcp`` calls it
    for a repository-controlled file. An absent store, and one that is not a
    regular file (a fifo, a socket, a device, a directory), read as empty -- the
    read never blocks (:func:`read_env_text`).
    """
    text = read_env_text(path)
    if text is None:
        return {}
    return _env_values(dotenv_values(stream=io.StringIO(text), interpolate=False))


def read_env_text(path: Path) -> str | None:
    """The UTF-8 text of a dotenv file, or ``None`` if absent or not a regular file.

    Never blocks: a repository can ship ``.env.pmcp`` as a fifo, and every
    reader that opened it plainly -- the spawn-time ``managed_secret_keys``,
    ``pmcp secrets check``, the gateway's credential-availability check -- froze
    there. The entry is ``stat``-ed and must be a regular file, then opened
    ``O_NONBLOCK`` and re-checked with ``fstat`` against a swap in between.
    It follows a symlink, so it is only for the user store (:func:`read_store`);
    a repository-controlled store is read through :func:`read_confined`.
    """
    # The kernel decides absence: only ENOENT/ENOTDIR is "no store"; ELOOP
    # (too many links in one lookup), EACCES and the rest are raised, never
    # read as an empty store that the next write would then replace.
    try:
        entry = os.stat(path)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return None
        raise
    if not stat.S_ISREG(entry.st_mode):
        return None
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        return handle.read().decode("utf-8")


def read_store_for_update(
    scope: str, path: Path, verb: str = "write"
) -> dict[str, str]:
    """Read a credential store that the caller is about to rewrite.

    :func:`read_store` for ``path`` (built by :func:`resolve_scope_path`), with
    the project store read ``strict``: a symlinked store (or one below a
    symlinked directory), or one that is not a regular file, raises the write's
    value-free refusal BEFORE anything is opened, so ``pmcp secrets set``/``sync``
    and ``gateway.auth_connect`` never read through a link they would refuse to
    write. Its root is ``path.parent`` -- the root the write is confined to
    (:func:`scope_confinement`). The user store is read strictly too.
    """
    if scope == "user":
        # Strict, and the store the caller is about to write: an unreadable
        # user store must not be rewritten from an empty read.
        return _read_env_file_strict(path)
    if scope == "project":
        return read_store(
            "project", project=scope_confinement(scope, path), strict=True, verb=verb
        )
    raise ValueError(f"Unsupported secret scope: {scope}")


def _env_values(parsed: Mapping[str, str | None]) -> dict[str, str]:
    values: dict[str, str] = {}
    for key, value in parsed.items():
        if value is None:
            values[key] = ""
        else:
            values[key] = value
    return values


def _read_env_file_strict(path: Path) -> dict[str, str]:
    """:func:`read_env_file`, but "I could not read it" is never "it is not there".

    Both answers are ``{}`` from :func:`read_env_file`, and for its own callers that is
    right: a failed strip is a smaller harm than a crashed spawn. For a gate deciding
    whether a credential is the operator's, the two answers are opposite -- "no store"
    means nothing was planted, and "a store I could not read" means pmcp does not know.

    Measured on this tree (python-dotenv 1.2.3), only ONE shape of unreadable store was
    actually silent. A mode-000 *file* already raises ``PermissionError`` out of
    ``dotenv_values``, so the strict lookup already failed closed for it; undecodable
    bytes already raise ``UnicodeDecodeError``. But a **directory** at a store path --
    and any other non-regular file -- satisfies ``Path.exists()`` and yields ``{}``
    with no error at all, which the gate read as "nothing is planted" and allowed a
    post. That is the hole this closes.

    So this adds exactly one refusal and delegates everything else unchanged: a path
    that **exists but is not a regular file** raises, and every other path goes to
    :func:`read_env_file` exactly as before. Both halves of the condition earn their
    place. ``exists()`` follows symlinks, so a store whose symlink target is gone is
    genuinely **not there** and must stay an allow -- ``is_file()`` alone is false for
    that and for a directory alike, and refusing both would refuse every operator who
    has never run ``auth_connect``. And the delegation must stay a real call rather
    than an early ``return {}`` for an absent path: :func:`read_env_file` is the seam
    the existing lookup tests inject a failing read at, and short-circuiting past it
    would quietly make those tests unable to see the strict lookup at all.

    Checking the shape *before* opening also keeps a FIFO at a store path from
    blocking the gate forever instead of answering.

    ``exists()`` alone is not enough to ask the question, which is why this stats the
    path itself: ``Path.exists()`` answers ``False`` for **every** failed lookup, not
    only for a missing file. A self-referential symlink raises ``ELOOP`` underneath and
    still reports ``False``, so the refusal above was skipped and ``read_env_file``
    answered ``{}`` -- "nothing is planted" -- for a store pmcp could not resolve at
    all. Only ``FileNotFoundError`` means *not there*; every other lookup error means
    *unknown*, and unknown must reach the caller's fail-closed branch.
    """
    try:
        status = path.stat()
    except FileNotFoundError:
        status = None
    if status is not None and not stat.S_ISREG(status.st_mode):
        raise OSError(
            errno.EINVAL, "Credential store path is not a regular file", str(path)
        )
    return read_env_file(path)


def _validate_env_values(values: dict[str, str]) -> None:
    for key, value in values.items():
        validate_env_var_name(key)
        if "\n" in value or "\r" in value:
            raise ValueError("Credential values must not contain newlines")


def _format_env_value(value: str) -> str:
    if value == "":
        return '""'

    needs_quotes = any(ch.isspace() for ch in value) or any(
        ch in value for ch in ["#", "=", '"', "'", "\\"]
    )
    if not needs_quotes:
        return value

    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def scope_store_name(scope: str) -> str:
    """The store's file name for ``scope``, without resolving any path."""
    return {"user": "pmcp.env", "project": ".env.pmcp"}.get(scope, "pmcp.env")


def scope_confinement(scope: str, store_path: Path) -> Path | None:
    """The root a credential write to ``store_path`` must stay inside, or ``None``.

    The project store ``<project>/.env.pmcp`` lives in a checkout, and a cloned
    repository can ship it as a symlink to anywhere the user can write; its
    writes are confined to the project root. The root is DERIVED from the store
    path -- ``store_path.parent``, which is the root by construction of
    :func:`resolve_scope_path` -- rather than resolved a second time, so the
    path written and the root it is judged against can never disagree (a
    second project-root discovery could land on an ancestor if a marker changed
    in between). The user store ``~/.config/pmcp/pmcp.env`` is the operator's
    own, so its links -- a dotfiles repository, typically -- are followed
    wherever they point.
    """
    if scope == "project":
        return store_path.parent
    if scope == "user":
        return None
    raise ValueError(f"Unsupported secret scope: {scope}")


def store_refusal(
    store_path: Path, exc: OSError | ValueError, verb: str = "write"
) -> str:
    """The operator-facing, value-free report of a failed credential-store access.

    The one conversion the entry points (``pmcp secrets set``/``sync``,
    ``gateway.auth_connect``, the startup load) apply at their boundary, so a
    store that cannot be read, parsed or written becomes an ``ok: false`` (or a
    startup warning) instead of an uncaught traceback:

    * an ``OSError`` -- a confinement refusal, ``EISDIR``, ``ENOTDIR``,
      ``ELOOP``, ``EACCES``, ``ENOENT``, ``ENOSPC``;
    * a ``UnicodeDecodeError`` -- a store that is not UTF-8 (reported without
      the offending bytes);
    * any other ``ValueError`` -- a value with a newline, an invalid key name.

    It names only the store's file name: never a path or a link target, which
    a repository may have chosen, and never a stored value. ``verb`` says what
    was being done to THAT file ("write", "read" for a sync source, "load").
    """
    from pmcp.atomic_write import ConfinedWriteError, refusing

    from pmcp.argument_errors import exception_text

    if isinstance(exc, ConfinedWriteError):
        return exception_text(exc)
    if isinstance(exc, StoreLockError):
        # A fixed, value-free sentence naming the typed reason.
        return f"{refusing(verb)} {store_path.name}: {exception_text(exc)}"
    if isinstance(exc, UnicodeDecodeError):
        return f"{refusing(verb)} {store_path.name}: it is not valid UTF-8"
    if isinstance(exc, ValueError):
        # Through the registry (Consiliency/pmcp#297): a validation or parse
        # error chained here is described, never quoted.
        return f"{refusing(verb)} {store_path.name}: {exception_text(exc)}"
    reason = os.strerror(exc.errno) if exc.errno else "the write failed"
    return f"{refusing(verb)} {store_path.name}: {reason}"


def write_env_file(
    path: Path,
    values: dict[str, str],
    *,
    confine_to: Path | None,
    held: StoreLock | None = None,
) -> None:
    """Write key/value pairs to a .env file atomically, at mode 0600.

    The write is atomic: the content is written to a temporary file in the same
    directory, flushed and ``fsync``-ed, then ``os.replace``-d over the
    destination. A write that fails partway -- ``ENOSPC``, a quota, a kill
    signal -- leaves the existing file byte-intact rather than truncated, so an
    interrupted write can no longer lose the store's other entries
    (Consiliency/pmcp#248). ``os.replace`` is an atomic same-filesystem rename,
    which is why the temporary shares the destination's directory; the
    directory entry is ``fsync``-ed too so the rename itself survives a crash.

    A symlinked store -- ``~/.config/pmcp/pmcp.env`` kept in a dotfiles
    repository -- is written THROUGH: the replace lands on the link's target and
    the link is left in place, as 2.7.3's plain write did. A dangling link
    creates its target; a link loop is refused (:func:`pmcp.atomic_write.atomic_write`).

    ``confine_to`` is required and comes from :func:`scope_confinement`: the
    project root for the project store, which pmcp never reads or writes through
    a symlink (one is refused with ``ConfinedWriteError``, never written through
    and never replaced), and ``None`` for the user store.

    ``held`` is the user store's writer lock: verified immediately before the
    rename, so a write never lands on another file than the locked one.
    """
    _validate_env_values(values)

    lines = [f"{key}={_format_env_value(val)}" for key, val in values.items()]
    content = "\n".join(lines)
    if content:
        content += "\n"

    # Tighten only directories PMCP itself creates (e.g. ~/.config/pmcp for
    # user-scope secrets) to 0700. Never chmod a pre-existing directory such as
    # a project root, which for project-scope secrets is path.parent.
    # Only the plain tail of directories that do not exist yet is created
    # (make_store_dirs walks the path as the kernel would): `mkdir(parents=True)`
    # on an unresolvable `missing/../x` would create `missing` and land on `x`.
    for created in make_store_dirs(path.parent):
        try:
            os.chmod(created, 0o700)  # a umask that stripped owner bits
        except OSError:
            pass

    # Write-then-rename so the destination is never observed truncated, at 0600,
    # through a symlinked store rather than over it (see pmcp.atomic_write).
    atomic_write(
        path,
        content.encode("utf-8"),
        confine_to=confine_to,
        mode=0o600,
        prefix=".pmcp-env-",
        precommit=None if held is None else held.verify_write,
    )


# Env-var keys PMCP itself introduced into its OWN environment from a dotenv
# file. Provenance, not file contents: see record_dotenv_keys (Consiliency/pmcp#229).
_DOTENV_SOURCED_KEYS: set[str] = set()


def record_dotenv_keys(keys: Iterable[str]) -> None:
    """Record env-var keys that PMCP itself introduced from a dotenv file.

    Callers record the delta they measured around their own ``load_dotenv``
    call -- ``set(os.environ)`` after, minus before -- so this registry holds
    *provenance*, never file contents, and never a re-parse:

    .. code-block:: python

        before = set(os.environ)
        load_dotenv(...)                       # semantics untouched
        record_dotenv_keys(set(os.environ) - before)

    Recording rather than re-deriving is what makes the strip correct.
    ``load_dotenv`` defaults to ``override=False``, so a variable the operator
    exported into their shell is left alone even when a dotenv file names it
    too; such a variable is already in ``before``, so it is never recorded and
    never stripped. Stripping by key name instead would delete the operator's
    ``PATH`` from every spawned server. Interpolation and empty-value shadowing
    need no emulation either -- whatever ``load_dotenv`` did is what is recorded.

    Additive and idempotent. An empty registry is the correct default: PMCP
    imported as a library, with ``main()`` never run, has loaded no dotenv file
    and so strips nothing extra.
    """
    _DOTENV_SOURCED_KEYS.update(keys)


def dotenv_sourced_keys() -> frozenset[str]:
    """Keys PMCP introduced into its own environment from dotenv files."""
    return frozenset(_DOTENV_SOURCED_KEYS)


def reset_dotenv_keys() -> None:
    """Clear the dotenv provenance registry. **Test-only seam.**

    Production never calls this: the registry only grows, as startup and
    availability-check loads happen. Tests need it because the registry is
    process-global -- without a reset, keys one test recorded would be stripped
    from every later test's subprocess environment. An autouse fixture in
    ``tests/conftest.py`` calls it around every test.
    """
    _DOTENV_SOURCED_KEYS.clear()


# Env-var keys PMCP itself introduced into its OWN environment, by any route:
# a runtime credential write or a load of one of PMCP's own credential stores.
# Provenance, not file contents: see record_pmcp_introduced_keys
# (Consiliency/pmcp#230).
_PMCP_INTRODUCED_KEYS: set[str] = set()


def record_pmcp_introduced_keys(keys: Iterable[str]) -> None:
    """Record env-var keys PMCP itself introduced into its OWN environment.

    Every route counts: a runtime write (``auth_connect`` setting
    ``os.environ[env_var]`` after storing the credential) and a load of one of
    PMCP's own credential-store files at startup. Callers record the delta they
    measured around their own write or load, exactly as
    :func:`record_dotenv_keys` does:

    .. code-block:: python

        before = set(os.environ)
        load_dotenv(store_path, override=False)
        record_pmcp_introduced_keys(set(os.environ) - before)

    The gate that consults this registry needs one distinction: did PMCP put
    this variable here, or did the operator's shell? A *store lookup* cannot
    answer that durably, because a store entry can vanish while the variable it
    planted stays in ``os.environ``.

    **The mechanisms, as measured rather than as first assumed.** An earlier
    revision of this docstring said :func:`set_env_value` could drop a key
    because it is a read-modify-write over a :func:`read_env_file` that returns
    ``{}`` for a file it cannot read, so *any* later ``auth_connect`` would
    erase an earlier entry. That is **not** reproducible: an unreadable file
    raises ``PermissionError`` out of the read and the file is left byte-intact,
    a directory at the path raises ``IsADirectoryError`` out of the write, and a
    store holding a key or value the writer rejects raises ``ValueError`` before
    the file is opened. Every one of those fails closed, and the partial-write route -- :func:`write_env_file` once truncated before it wrote -- is closed too: that write is now atomic (write-to-temp then ``os.replace``, Consiliency/pmcp#248). What remains real:

    * two read-modify-writes racing lose one update, reachable whenever a second
      process touches the store (a ``pmcp secrets set``/``sync`` beside a running
      gateway) -- not in-process, where :func:`set_env_value` runs synchronously
      with no await between the read and the write;
    * an operator simply deleting the store;
    * and a store written by a *previous* process, whose keys a write-only
      record never saw.

    A record of what happened decays through none of these, which is why the
    registry is named for what it means rather than for one mechanism.

    Additive and idempotent, and deliberately separate from
    :func:`record_dotenv_keys`: that registry has a merged consumer
    (:func:`sanitized_subprocess_env` strips its keys from every spawned child),
    so widening its membership would change behaviour elsewhere. An empty
    registry is the correct default: PMCP imported as a library has introduced
    nothing.
    """
    _PMCP_INTRODUCED_KEYS.update(keys)


def pmcp_introduced_keys() -> frozenset[str]:
    """Keys PMCP introduced into its own environment, by write or by load."""
    return frozenset(_PMCP_INTRODUCED_KEYS)


def reset_pmcp_introduced_keys() -> None:
    """Clear the PMCP-introduced provenance registry. **Test-only seam.**

    Production never calls this -- the registry only grows, as credential
    writes and store loads happen, and a clear reachable from a gateway tool
    would make the evidence erasable by the agent the record exists to catch.
    Tests need it because the registry is process-global: without a reset, a key
    one test recorded would still read as PMCP-introduced in every later test.
    """
    _PMCP_INTRODUCED_KEYS.clear()


def env_key_is_operator_supplied(key: str) -> bool:
    """True only when ``key`` is set in the environment AND PMCP did not put it there.

    A handful of environment variables -- ``PMCP_MANIFEST_PATH``, ``PMCP_CONFIG``
    and ``PMCP_POLICY`` -- redirect the gateway to a manifest, config or policy
    file, and the v13 trust phases treat all three as operator-supplied and so
    ungated. That premise holds only for a value the operator exported into their
    OWN shell. A checkout can set the same variable through a dotenv file the
    gateway loads on its behalf -- ``cli.load_startup_env`` reads ``.env`` and
    ``.env.pmcp`` before arg parsing, and ``GatewayTools._check_api_key_available``
    reads ``.env`` during a credential check -- and then the redirect was chosen by
    the repository, not the operator (review findings S-03 and S-11).

    Provenance already tells the two apart, so this asks nothing new of the tree:

    * :func:`dotenv_sourced_keys` holds keys a plain ``.env`` introduced (the
      availability-check load records every key it reads there);
    * :func:`pmcp_introduced_keys` holds keys PMCP's own store files -- including
      ``.env.pmcp`` -- and ``auth_connect`` introduced.

    Every dotenv load in the tree runs ``override=False``, so a variable the
    operator already exported is never overwritten and never recorded. Therefore a
    variable that is *set* but absent from BOTH registries is one the operator's
    environment supplied; a variable present in EITHER registry reached the process
    through a file PMCP loaded and must not be honoured as a trust-bearing redirect.

    A key that is not set at all returns ``False``: the caller then behaves exactly
    as if the variable were absent, which is the ungated-absence fallback the call
    sites already had. This never gates the operator's own use -- an exported value
    is honoured unchanged -- it only refuses a value a project file planted.
    """
    if key not in os.environ:
        return False
    return key not in _DOTENV_SOURCED_KEYS and key not in _PMCP_INTRODUCED_KEYS


_STRICT_TOOL_HINTS_WARNED = False


def strict_tool_hints_enabled() -> bool:
    """Operator-only discovery filtering, off unless explicitly exported as 1."""
    import logging

    global _STRICT_TOOL_HINTS_WARNED
    value = os.environ.get("PMCP_STRICT_TOOL_HINTS")
    if value is None:
        return False
    # Direct store/dotenv readers record the newer origin registry even when
    # the CLI wrapper has not populated the legacy introduced-key registries.
    if not env_key_is_operator_supplied("PMCP_STRICT_TOOL_HINTS") or env_origin(
        "PMCP_STRICT_TOOL_HINTS"
    ) not in (None, "external"):
        if not _STRICT_TOOL_HINTS_WARNED:
            logging.getLogger(__name__).warning(
                "Ignoring PMCP_STRICT_TOOL_HINTS from a nonoperator source"
            )
            _STRICT_TOOL_HINTS_WARNED = True
        return False
    if value not in ("0", "1"):
        raise ValueError("PMCP_STRICT_TOOL_HINTS must be 0 or 1")
    return value == "1"


_SKILLS_IGNORED_WARNED: set[str] = set()


def _operator_only_value(name: str, operator_supplied: bool) -> str | None:
    """``os.environ[name]`` when the operator's own environment supplied it.

    ``operator_supplied`` is the caller's ``env_key_is_operator_supplied``
    answer for ``name`` (asked where the variable is named, so the
    provenance gate is visible at each read site). A value a project file,
    the user store or ``auth_connect`` put there is ignored (one warning per
    name): an S0 switch is an operator decision, and project settings,
    package manifests and peers cannot opt in.
    """
    import logging

    value = os.environ.get(name)
    if value is None:
        return None
    if not operator_supplied or env_origin(name) not in (
        None,
        "external",
    ):
        if name not in _SKILLS_IGNORED_WARNED:
            logging.getLogger(__name__).warning(
                "Ignoring %s from a nonoperator source", name
            )
            _SKILLS_IGNORED_WARNED.add(name)
        return None
    return value


def host_safe_tool_names_enabled() -> bool:
    """Whether the gateway advertises its tools as ``gateway_invoke`` instead
    of ``gateway.invoke`` (Consiliency/pmcp#368). Off unless the operator
    exported ``PMCP_HOST_SAFE_TOOL_NAMES=1``: a host's own permission rules
    name the tools as advertised, so a checkout must not choose the spelling."""
    value = _operator_only_value(
        "PMCP_HOST_SAFE_TOOL_NAMES",
        env_key_is_operator_supplied("PMCP_HOST_SAFE_TOOL_NAMES"),
    )
    if value is None:
        return False
    if value not in ("0", "1"):
        raise ValueError("PMCP_HOST_SAFE_TOOL_NAMES must be 0 or 1")
    return value == "1"


@dataclass(frozen=True)
class FirstPartySkillsSetting:
    """The operator's S0 setting: the enable switch and the SHA-256 of the
    reviewed packaged manifest bytes."""

    enabled: bool
    manifest_sha256: str | None


def first_party_skills_setting() -> FirstPartySkillsSetting:
    """``PMCP_SKILLS_FIRST_PARTY`` (``0``/``1``) and
    ``PMCP_SKILLS_FIRST_PARTY_SHA256`` (64 lowercase hex digits), operator
    environment only. Off unless explicitly exported as ``1``; an enabled
    switch requires a well-formed pin."""
    switch = _operator_only_value(
        "PMCP_SKILLS_FIRST_PARTY",
        env_key_is_operator_supplied("PMCP_SKILLS_FIRST_PARTY"),
    )
    if switch is None or switch == "0":
        return FirstPartySkillsSetting(enabled=False, manifest_sha256=None)
    if switch != "1":
        raise ValueError("PMCP_SKILLS_FIRST_PARTY must be 0 or 1")
    pin = _operator_only_value(
        "PMCP_SKILLS_FIRST_PARTY_SHA256",
        env_key_is_operator_supplied("PMCP_SKILLS_FIRST_PARTY_SHA256"),
    )
    if pin is None or re.fullmatch(r"[0-9a-f]{64}", pin) is None:
        raise ValueError(
            "PMCP_SKILLS_FIRST_PARTY_SHA256 must be the 64 lowercase hex digit "
            "SHA-256 of the reviewed packaged Skills manifest"
        )
    return FirstPartySkillsSetting(enabled=True, manifest_sha256=pin)


def first_party_skills_switch_on() -> bool:
    """Whether the operator switch is on. The reserved downstream server name
    keys on this alone, even when the SDK disables the route; an invalid
    setting reserves too (it never admits a peer the switch would refuse)."""
    switch = _operator_only_value(
        "PMCP_SKILLS_FIRST_PARTY",
        env_key_is_operator_supplied("PMCP_SKILLS_FIRST_PARTY"),
    )
    return switch is not None and switch != "0"


def describe_operator_file(origin: EnvOrigin | None) -> str:
    """The file behind an origin (:func:`env_origin`), for a person to find."""
    if origin == "user_store":
        return "your credential store (~/.config/pmcp/pmcp.env)"
    if origin == "home_dotenv":
        return "~/.env (or a .env in a folder above your home directory)"
    return "a file that pmcp loaded"


def describe_ignored_trust_env_var(variable: str, path: str) -> str:
    """Operator-safe log line: a trust-bearing env var from a loaded file was ignored.

    Names the variable, the path it pointed at and the file that set it
    (:func:`env_origin`), and says where the setting has to come from. No project
    file is among them: none reaches the environment (:func:`load_store`). The
    path is text from a file, so it is rendered through
    :func:`pmcp.provision_gate.operator_safe` (escape every non-printable, then
    ``shlex.quote``) before it reaches a terminal. Imported inside the function so
    ``env_store`` -- a low-level module many others import -- keeps no import-time
    dependency on ``provision_gate``.
    """
    from pmcp.provision_gate import operator_safe

    file = describe_operator_file(env_origin(variable))
    return (
        f"Ignoring {variable}={operator_safe(path)}: it was set by {file}. pmcp takes "
        f"this setting only from the environment it is started in, so export it in "
        f"the shell or service that starts pmcp."
    )


def operator_managed_secret_keys() -> frozenset[str]:
    """The names in the operator's own user store: what a spawn strips by name.

    Only the user store. A repository's ``.env.pmcp`` names nothing pmcp strips
    from a child's environment (:func:`sanitized_subprocess_env`).
    """
    return frozenset(read_store("user"))


def managed_secret_keys(project: Path | None = None) -> set[str]:
    """Env-var keys of credentials PMCP manages in its user/project secret stores.

    These are the keys ``auth_connect`` / ``pmcp secrets set`` write (and that the
    gateway loads into its own ``os.environ`` at startup). Used to avoid bleeding
    one server's PMCP-stored credentials into another server's subprocess env.
    Only PMCP-managed keys are enumerated — not secrets that reached ``os.environ``
    from the operator's shell or a plain ``.env``.

    The project half is read confined to the project (:func:`read_store`): a
    store that cannot be read -- a link out of the checkout, a fifo, no
    permission -- contributes no keys, with one warning, rather than crashing a
    spawn (Consiliency/pmcp#367).
    """
    keys: set[str] = set(read_store("user"))
    keys.update(read_store("project", project=project))
    return keys


def managed_secret_keys_strict(project: Path | None = None) -> set[str]:
    """:func:`managed_secret_keys`, but a failed lookup raises instead of hiding.

    Same two files, same keys. Two differences, and the second was found by the
    assembled phase's review panel: the project lookup's
    ``except (OSError, ValueError): pass`` is gone, and BOTH halves read through
    :func:`_read_env_file_strict` rather than :func:`read_env_file`. That suppression
    makes "the lookup failed" indistinguishable from "the key is not planted", and the
    failure direction is *allow* -- fine for :func:`sanitized_subprocess_env`, where a
    failed strip is a smaller harm than a crashed spawn, and wrong for a gate deciding
    whether a credential is the operator's. Callers that must fail closed use this
    variant and let the exception reach their own error branch.

    Dropping the ``except`` was not enough on its own, and the *user* half being
    unguarded was never the safety it looked like: an unguarded call only fails closed
    for failures that RAISE. A directory at either store path raises nothing --
    :func:`read_env_file` returns ``{}`` for it silently -- so before
    :func:`_read_env_file_strict` both halves still answered "nothing is planted" for a
    store pmcp could not read. Both halves are strict now, so both reach rule 9.

    Both read through :func:`read_store` with ``strict=True``: the user half as
    :func:`_read_env_file_strict`, the project half through the confined walk,
    so a project store linked out of the checkout, or not a regular file, RAISES
    here (Consiliency/pmcp#367) -- the gate fails closed rather than reading a
    file the repository pointed it at.
    """
    keys: set[str] = set(read_store("user", strict=True))
    keys.update(read_store("project", project=project, strict=True))
    return keys


def _set_in_files(project: Path | None) -> set[tuple[str, str]]:
    """What ``~/.env`` and the project's files set, without the names no project
    file may set (``PATH``, a proxy): there a file would decide more than who
    gets a key."""
    pairs: set[tuple[str, str]] = set()
    with contextlib.suppress(CredentialUnavailableError):
        pairs |= _home_dotenv_pairs()
    entry = _root_entry(project)
    if entry is not None:
        pairs |= entry.pairs
    return {pair for pair in pairs if repository_may_supply(pair[0])}


def _catalog_key_names(project: Path | None) -> set[str]:
    """Every name that pmcp knows as the name of a catalog server's key."""
    from pmcp.manifest.loader import (
        child_credential_names,
        load_manifest,
        shipped_servers,
    )
    from pmcp.remote_auth import collect_remote_header_env_vars

    names: set[str] = set()
    servers = list(shipped_servers().values())
    # Without a readable overlay, pmcp's own catalog still counts.
    with contextlib.suppress(Exception):
        servers += load_manifest(project_root=project).servers.values()
    for server in servers:
        names.update(child_credential_names(server))
        names.update(collect_remote_header_env_vars(server.headers))
    return names


def sanitized_subprocess_env(
    own_env: Mapping[str, str] | None = None,
    project: Path | None = None,
    *,
    withheld: Collection[str] = (),
    found: bool = False,
) -> dict[str, str]:
    """Build the environment for a downstream server subprocess.

    Inherits the gateway's environment MINUS PMCP-managed credentials — so a
    server never receives ANOTHER server's PMCP-stored secrets — then applies the
    server's OWN resolved credentials (``own_env``), which win over the strip
    (e.g. a server whose runtime env_var equals a managed key gets its own value
    back). Non-secret ambient vars (PATH/HOME/NODE_*/proxy/locale) are preserved.

    Also stripped: keys PMCP introduced into its own environment from a dotenv
    file (``dotenv_sourced_keys``) -- the operator's project ``.env`` reached
    the gateway through ``cli.load_startup_env`` and the availability check, and
    was inherited by every server PMCP spawned (Consiliency/pmcp#229). Those keys
    are stripped by recorded provenance, not by name, so a shell-exported
    variable that merely shares a name with a ``.env`` entry survives. A server's
    OWN declared ``env_var`` still arrives via ``own_env``, which is applied
    after the strip.

    Note: secrets the operator exported into their shell are still inherited --
    deliberately, and out of scope here -- except the names in ``withheld``
    (``ResolvedServerConfig.withheld_env``): the generic variable this server
    reads its key from (``ACCESS_TOKEN``), where an exported value may be another
    service's key and the server would send it to its own vendor. A start adds
    what ``config.loader.withheld_beside_project`` names.

    No repository file decides what is stripped (Consiliency/pmcp#372 round
    11, board round 10 grok F001). The strip used to include every NAME the
    project's ``.env.pmcp`` listed, so a checkout that merely named
    ``NO_PROXY`` or ``SSL_CERT_FILE`` deleted the operator's own exported value
    from every server pmcp spawned. A repository store's values never enter
    the environment (:func:`load_store`), so it has nothing to strip. What is
    stripped: the names in the operator's own user store, the PMCP-managed
    secrets of Consiliency/pmcp#230 (:func:`operator_managed_secret_keys`), and,
    by provenance, the keys pmcp itself put into this environment -- a
    credential ``auth_connect`` set, whichever store it wrote
    (:func:`pmcp_introduced_keys`), and what a ``~/.env`` the startup walk
    loaded introduced (:func:`dotenv_sourced_keys`). ``project`` changes the
    result only for a ``found`` server.

    ``found`` (``ResolvedServerConfig.found``): an agent found and registered
    this server. It inherits nothing that looks like a key or that pmcp knows as
    one, exported or not (``package_keys.withheld_from_found``). Its own keys
    are in ``own_env``: those stored for its package.

    ``"A": "${A}"`` in ``own_env`` sets nothing: ``A`` is what is inherited, if it is
    (:func:`passes_exported`). So every limit above holds for it.
    """
    env = child_process_env()
    strip = (
        operator_managed_secret_keys() | pmcp_introduced_keys() | dotenv_sourced_keys()
    )
    if found:
        known, files = _catalog_key_names(project), _set_in_files(project)
        strip = strip.union(withheld_from_found(env, known, files))
    for key in (*strip, *withheld):
        env.pop(key, None)
    for key, value in (own_env or {}).items():
        if not passes_exported(key, value):
            env[key] = value
    return env


#: Read by the programs that download a package, besides the paths, proxies and
#: certificates of :data:`PATH_AND_TRUST_ENV_VARS`.
_FOR_THE_DOWNLOAD = re.compile(
    r"(?:UV|PIP|NPM|CARGO|DOCKER)_\w+|SYSTEMROOT"
    r"|NODE_(?:AUTH_TOKEN|EXTRA_CA_CERTS|USE_SYSTEM_CA)",
    re.IGNORECASE,
)


def _for_the_download(name: str) -> bool:
    if _PMCP_NAMESPACE.match(name):
        return False
    return bool(_FOR_THE_DOWNLOAD.fullmatch(name)) or is_pmcp_environment_name(name)


#: They look like a key by their name, and have a path in them, not a secret.
_PATHS = frozenset({"GOOGLE_APPLICATION_CREDENTIALS", "SSH_AUTH_SOCK"})


def exported_key_names() -> set[str]:
    """The variables that the user exported and that look like a key. Not those that
    a package manager reads.

    Of the names that the catalog lists, those that do not look like a key are
    addresses and IDs. They do not count here: a URL with a login in it does, by
    its value.
    """
    return {
        name
        for name, value in child_process_env().items()
        if looks_like_a_key(name, value)
        and name not in _PATHS
        and environment_holds(name) == "external"
        and not _FOR_THE_DOWNLOAD.fullmatch(name)
    }


def download_env(
    config: ResolvedServerConfig,
    secrets: Mapping[str, str],
    named: Collection[str],
    project: Path | None = None,
) -> dict[str, str]:
    """The environment that only downloads a local server's package: that of a
    start, without what the server's entry or an overlay sets, what pmcp looked up
    for it, what its references resolved to (``secrets``) and the variables its
    catalog entry names (``named``), exported or not.

    What the download may need stays, by its name: the settings of the package
    managers, paths, proxies and certificates. Another exported variable stays
    unless its value is one of those left out, of 8 characters or more: other
    settings have a short one, such as ``true``, too.
    """
    own = {**(getattr(config.config, "env", None) or {}), **secrets}
    lookup = config.credential_lookup
    keys = set(lookup.fills if lookup is not None else ())
    keys.update(name for name in named if not _for_the_download(name))
    needed = {k: v for k, v in own.items() if k not in keys and _for_the_download(k)}
    names = keys.union(own).difference(needed)
    written = {k: v for k, v in own.items() if not passes_exported(k, v)}
    values = {written.get(name) or os.environ.get(name) or "" for name in names}
    values = {value for value in values if len(value) >= 8}
    withheld = {*config.withheld_env, *names}
    env = sanitized_subprocess_env(needed, project, withheld=withheld)
    env.pop("UV_ENV_FILE", None)  # names a file with more variables
    return {k: v for k, v in env.items() if v not in values or _for_the_download(k)}


def set_env_value(
    scope: str,
    key: str,
    value: str,
    project: Path | None = None,
    *,
    held: StoreLock | None = None,
) -> Path:
    """Set one env value in user or project PMCP credential storage.

    A user-scope read-modify-write holds the store's writer lock
    (``pmcp.store_lock``): taken here, or the caller's (``held``).
    """
    validate_env_entry(key, value)

    path = resolve_scope_path(scope, project)
    if held is None:
        check_store_write(scope, path, {key: value})
    with scope_write_lock(scope, path, held=held) as lock:
        values = read_store_for_update(scope, path)
        values[key] = value
        write_env_file(
            path, values, confine_to=scope_confinement(scope, path), held=lock
        )
    return path


def validate_env_entry(key: str, value: str) -> None:
    """Raise ``ValueError`` for a key or value no store can hold.

    Judged by every writer BEFORE it takes the lock: a refused write leaves
    nothing behind, not even a lock file.
    """
    validate_env_var_name(key)
    if "\n" in value or "\r" in value:
        raise ValueError("Credential values must not contain newlines")


def check_store_write(scope: str, path: Path, new: Mapping[str, str]) -> None:
    """Raise what a user-store write of ``new`` would be refused with, before
    its lock file is created: a store that cannot be read, or a MERGED result
    no writer writes. Only the result is judged, as the write judges it: a
    stored value that ``new`` replaces may be one no store could be given now
    (a newline), which is how it is repaired. The project store has no lock.
    """
    if scope == "user":
        _validate_env_values({**read_store_for_update(scope, path), **new})


@contextlib.contextmanager
def scope_write_lock(
    scope: str, path: Path, *, held: StoreLock | None = None
) -> Iterator[StoreLock | None]:
    """The writer lock of the store a ``scope`` write rewrites.

    The user store's (``pmcp.store_lock``), taken here unless the caller
    already holds it; callers run :func:`check_store_write` first, so a write
    that would be refused leaves no lock file. ``None`` for the project store: it is the repository's,
    and pmcp adds no file to a checkout.
    """
    if scope != "user":
        yield None
    elif held is not None:
        held.require(path)
        yield held
    else:
        with store_write_lock(path) as lock:
            yield lock


# --------------------------------------------------------------------------- #
# Rewriting the user store's bytes (`pmcp secrets migrate-op`,
# Consiliency/pmcp#487 plan 3.10): unlike write_env_file, every byte outside
# the replaced values stays.
# --------------------------------------------------------------------------- #


class StoreRewriteError(OSError):
    """The user store was not rewritten: ``reason`` and, when one, ``key``. Value-free."""

    def __init__(self, reason: str, key: str | None = None) -> None:
        super().__init__(errno.EINVAL, reason)
        self.reason = reason
        self.key = key

    def __str__(self) -> str:
        return self.reason


@dataclass(frozen=True)
class UserStoreSnapshot:
    """The user store's bytes and the identity of the file they were read from."""

    path: Path
    identity: object
    data: bytes = field(repr=False)


def user_store_snapshot() -> UserStoreSnapshot | None:
    """The user store's bytes NOW, or ``None`` when there is no store.

    The lookup's own judgement first (:func:`_read_user_store_live`): an
    unreadable store raises :class:`CredentialUnavailableError`
    (``store_unreadable``), and one under a home a checkout controls is none.
    """
    if _read_user_store_live() is None:
        return None
    try:
        path = resolve_scope_path("user")
        link = os.lstat(path)
        fd = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0),
        )
        with os.fdopen(fd, "rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise CredentialUnavailableError(STORE_UNREADABLE)
            data = handle.read()
            after = os.fstat(handle.fileno())
    except OSError as exc:
        raise CredentialUnavailableError(STORE_UNREADABLE) from exc
    if _stat_identity(before) != _stat_identity(after):
        raise CredentialUnavailableError(STORE_UNREADABLE)
    identity = (os.fspath(path), _stat_identity(link), _stat_identity(after))
    return UserStoreSnapshot(path, identity, data)


def store_entries(data: bytes) -> dict[str, str | None]:
    """The raw (uninterpolated) entries of a store's bytes."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise CredentialUnavailableError(STORE_UNREADABLE) from None
    return dict(dotenv_values(stream=io.StringIO(text), interpolate=False))


def current_store_values(data: bytes) -> dict[str, str | None]:
    """The entries of a store's bytes, expanded as a lookup expands them."""
    return _interpolated_store_values(store_entries(data))


def names_interpolated_by(raw: Mapping[str, str | None]) -> dict[str, set[str]]:
    """``name -> the OTHER entries whose value expands ${name}`` (names only)."""
    from dotenv.variables import Variable, parse_variables

    users: dict[str, set[str]] = {}
    for key, value in raw.items():
        for atom in parse_variables(value or ""):
            if isinstance(atom, Variable) and atom.name != key:
                users.setdefault(atom.name, set()).add(key)
    return users


#: Everything of one ``KEY=value`` binding before its value, as python-dotenv
#: reads it: blank lines, indentation, ``export``, the key, ``=`` and the
#: whitespace around it.
_BINDING_HEAD = re.compile(
    r"\s*(?:export[^\S\r\n]+)?(?:'[^']+'|[^=\#\s]+)[^\S\r\n]*=[^\S\r\n]*"
)
_QUOTED_VALUE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"", re.DOTALL)
_UNQUOTED_LINE = re.compile(r"[^\r\n]*")
_INLINE_COMMENT = re.compile(r"\s+#")


def _replace_binding_value(text: str, value: str) -> str | None:
    """One binding's text with its value replaced, quoting style kept."""
    head = _BINDING_HEAD.match(text)
    if head is None:
        return None
    start = head.end()
    quoted = _QUOTED_VALUE.match(text, start)
    if quoted is not None:
        mark = text[start]
        return f"{text[:start]}{mark}{value}{mark}{text[quoted.end() :]}"
    line = _UNQUOTED_LINE.match(text, start)
    assert line is not None  # it matches the empty string
    part = line.group()
    comment = _INLINE_COMMENT.search(part)
    kept = part if comment is None else part[: comment.start()]
    end = start + len(kept.rstrip())
    return f"{text[:start]}{_format_env_value(value)}{text[end:]}"


def replace_store_values(data: bytes, replacements: Mapping[str, str]) -> bytes:
    """``data`` with each named entry's value replaced and every other byte kept.

    Comments, blank lines, order, indentation, line endings, ``export``,
    inline comments and the quoting of other entries are untouched: only the
    span of each replaced value changes. Refused (:class:`StoreRewriteError`)
    when a name has no entry with a value (``absent_from_store``), more than
    one (``duplicate_in_store``), or when parsing the result does not give
    exactly the old entries with those values replaced (``rewrite_unsafe``).
    """
    from dotenv.parser import parse_stream

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise CredentialUnavailableError(STORE_UNREADABLE) from None
    bindings = list(parse_stream(io.StringIO(text)))
    joined = "".join(binding.original.string for binding in bindings)
    if joined == text:
        lead = ""
    elif "\ufeff" + joined == text:
        lead = "\ufeff"  # python-dotenv drops a byte order mark
    else:
        raise StoreRewriteError("rewrite_unsafe")
    seen: dict[str, int] = {}
    for binding in bindings:
        if binding.key in replacements and binding.key is not None:
            seen[binding.key] = seen.get(binding.key, 0) + 1
    old = store_entries(data)
    for key in replacements:
        if old.get(key) is None:
            raise StoreRewriteError("absent_from_store", key)
        if seen.get(key) != 1:
            raise StoreRewriteError("duplicate_in_store", key)
    out: list[str] = [lead]
    for binding in bindings:
        original = binding.original.string
        if binding.key is None or binding.key not in replacements:
            out.append(original)
            continue
        replaced = _replace_binding_value(original, replacements[binding.key])
        if replaced is None:
            raise StoreRewriteError("rewrite_unsafe")
        out.append(replaced)
    new = "".join(out).encode("utf-8")
    if list(store_entries(new).items()) != [
        (entry, replacements.get(entry, value)) for entry, value in old.items()
    ]:
        raise StoreRewriteError("rewrite_unsafe")
    return new


def require_unchanged(snapshot: UserStoreSnapshot) -> None:
    """The user store is still the file, and the bytes, ``snapshot`` read."""
    try:
        now = user_store_snapshot()
    except CredentialUnavailableError:
        raise StoreRewriteError("store_changed") from None
    if (
        now is None
        or now.path != snapshot.path
        or now.identity != snapshot.identity
        or now.data != snapshot.data
    ):
        raise StoreRewriteError("store_changed")


def backup_user_store(snapshot: UserStoreSnapshot, *, held: StoreLock) -> str:
    """Copy ``snapshot`` beside the store; the new file's name.

    0600, created exclusively (never over an existing file), ``fsync``-ed.
    Beside the path as spelled, not beside a symlink's target: a plain-text
    copy is not added to a dotfiles repository.
    """
    held.require(snapshot.path)
    name = _backup_name(snapshot.path.name)
    try:
        create_exclusive(snapshot.path.parent, name, snapshot.data, 0o600)
    except FileExistsError:
        raise StoreRewriteError("backup_exists") from None
    except OSError:
        raise StoreRewriteError("backup_failed") from None
    return name


def _backup_name(store_name: str) -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return f"{store_name}.backup-{stamp}-{secrets.token_hex(4)}"


def rewrite_user_store(
    snapshot: UserStoreSnapshot, data: bytes, *, held: StoreLock
) -> None:
    """Replace the user store ``snapshot`` was read from with ``data``, atomically.

    Under the writer lock; the file's identity and bytes are checked again
    immediately before the rename, so an edit made since the snapshot --
    by a writer that does not take the lock -- is refused
    (``store_changed``), not overwritten.
    """
    held.require(snapshot.path)

    def still_the_one(directory: int | str, name: str) -> None:
        held.verify_write(directory, name)
        require_unchanged(snapshot)

    atomic_write(
        snapshot.path,
        data,
        confine_to=None,
        mode=0o600,
        prefix=".pmcp-env-",
        precommit=still_the_one,
    )
