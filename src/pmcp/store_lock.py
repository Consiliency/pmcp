"""The user store's writer lock (Consiliency/pmcp#487 plan 3.10).

Every pmcp writer of ``~/.config/pmcp/pmcp.env`` -- ``pmcp secrets set``,
``pmcp secrets sync``, ``gateway.auth_connect`` and ``pmcp secrets
migrate-op`` -- holds ONE ``flock`` on a sibling lock file
(``pmcp.env.lock``) across its whole read-modify-write, so none of them can
overwrite what another just wrote. ``tests/test_store_writer_lock_487.py``
derives the writers from the AST and fails on one that does not take it.

* The lock file is a sibling of the file a write REPLACES: the user store's
  final link chain is followed by the writer's own walk
  (:func:`pmcp.atomic_write.open_final_directory`), and the lock is created in
  the directory the walk ends on, where the writer creates its temporary. So a
  read-only ``~/.config/pmcp`` whose ``pmcp.env`` links to a writable file
  elsewhere can be locked exactly when it can be written, and two paths that
  lead to one store share one lock. Nothing is created when the target is
  refused. Once locked -- and again immediately before the rename
  (:meth:`StoreLock.verify`) -- the path must still lead to that directory and
  name.
* It is opened by :func:`pmcp.atomic_write.open_plain_file`: never through a
  symlink, never a file with other names, created exclusively, private (0600).
  It must belong to this user. It is NEVER unlinked: removing it would let two
  writers lock two different files.
* ``flock`` belongs to the open file description, so it also excludes other
  threads and other tasks of one process: each acquisition opens the file
  again. The descriptor is closed on exec. A ``fork`` without exec shares the
  description: the release is an explicit ``LOCK_UN`` before the close, so a
  forked child still holding the descriptor does not keep the lock after the
  writer released it; while the writer still runs its critical section, or if
  it dies inside it, such a child shares the hold until it closes or exits.
  pmcp itself never forks without exec while it holds the lock.
* The wait is bounded (:data:`LOCK_TIMEOUT_SECONDS`), then refused with a
  typed error (:class:`StoreLockError`, reason ``store_locked``). The async
  form polls with ``asyncio.sleep``, so a gateway waiting for the lock keeps
  serving, and a cancelled wait has written nothing.
* Writers that do not take it -- an editor, a script -- are not covered.

Where ``fcntl`` is unavailable (Windows) there is no lock and the writers
behave as before; ``migrate-op`` refuses there (``platform_unsupported``).

The project store (``.env.pmcp``) is the repository's and is not locked.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import os
import stat
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

from pmcp import atomic_write as _atomic_write
from pmcp.atomic_write import (
    PlainFileRefused,
    check_plain_file,
    falls_back_to_pathname,
    make_store_dirs,
    open_final_directory,
    open_plain_file,
    resolve_write_target,
)

#: Another pmcp writer kept the lock for the whole bounded wait.
STORE_LOCKED = "store_locked"
#: The path led to another file while the lock was being taken or held.
STORE_RETARGETED = "store_retargeted"
#: The lock file is a link, has other names, is not a regular file, or is
#: another user's (one ``sudo`` created, say) or unreadable to this one.
STORE_LOCK_REFUSED = "store_lock_refused"
#: The filesystem cannot lock the file.
STORE_LOCK_UNSUPPORTED = "store_lock_unsupported"

LOCK_TIMEOUT_SECONDS = 10.0
_POLL_SECONDS = 0.05

_MESSAGES = {
    STORE_LOCKED: (
        errno.EAGAIN,
        "another pmcp process is writing it (store_locked); try again",
    ),
    STORE_LOCK_REFUSED: (
        errno.EACCES,
        "the .lock file beside it is a link, has another name (a hard link), is "
        "not a regular file, belongs to another user, or cannot be opened by "
        "this one (its owner or mode) (store_lock_refused); "
        "remove it when no pmcp process is writing",
    ),
    STORE_RETARGETED: (
        errno.EAGAIN,
        "its path led to another file meanwhile (store_retargeted); try again",
    ),
    STORE_LOCK_UNSUPPORTED: (
        errno.ENOLCK,
        "its lock file cannot be locked on this filesystem (store_lock_unsupported)",
    ),
}

_FLAGS = (
    os.O_RDWR
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


class StoreLockError(OSError):
    """The writer lock could not be taken: nothing was written. Value-free."""

    def __init__(self, reason: str) -> None:
        if reason not in _MESSAGES:
            # Only a known reason is ever carried or shown.
            reason = STORE_LOCK_REFUSED
        code, message = _MESSAGES[reason]
        super().__init__(code, message)
        self.reason = reason
        self.sentence = message

    def __str__(self) -> str:
        return self.sentence


_LOCK_SUFFIX = ".lock"
_NAME_MAX = 255


def lock_name(target: str) -> str:
    """The lock file's name for a store whose file is named ``target``."""
    name = target + _LOCK_SUFFIX
    if len(os.fsencode(name)) <= _NAME_MAX:
        return name
    # A name the store may have but no sibling can extend.
    digest = hashlib.sha256(os.fsencode(target)).hexdigest()[:16]
    return f".pmcp-{digest}{_LOCK_SUFFIX}"


class _Place:
    """Where a write of ``store`` lands: a held directory and a name in it.

    The unconfined writer's own resolution (``atomic_write``), by descriptor,
    or by pathname where that is how the writer would do it.
    """

    def __init__(self, store: Path) -> None:
        self.dir_fd: int | None = None
        self.parent = ""
        if _atomic_write._DIR_FD_SUPPORTED:
            try:
                self.dir_fd, self.name = open_final_directory(store)
                return
            except OSError as exc:
                if not falls_back_to_pathname(exc):
                    raise
        target = resolve_write_target(store)
        self.parent = os.path.dirname(target) or os.curdir
        self.name = os.path.basename(target)

    def identity(self) -> tuple[int, int, str]:
        where = (
            os.fstat(self.dir_fd) if self.dir_fd is not None else os.stat(self.parent)
        )
        return (where.st_dev, where.st_ino, self.name)

    def open_lock(self) -> int:
        return open_plain_file(
            lock_name(self.name), parent=self.parent, dir_fd=self.dir_fd, flags=_FLAGS
        )

    def check_lock(self, fd: int) -> None:
        check_plain_file(fd, lock_name(self.name), self.parent, self.dir_fd)

    def lock_is_there(self) -> bool:
        try:
            if self.dir_fd is not None:
                os.stat(lock_name(self.name), dir_fd=self.dir_fd, follow_symlinks=False)
            else:
                os.lstat(os.path.join(self.parent, lock_name(self.name)))
        except OSError:
            return False
        return True

    def close(self) -> None:
        if self.dir_fd is not None:
            os.close(self.dir_fd)
            self.dir_fd = None


def _leads_to(store: Path) -> tuple[int, int, str]:
    place = _Place(store)
    try:
        return place.identity()
    finally:
        place.close()


class StoreLock:
    """A held writer lock. Released by its context manager, once."""

    def __init__(self, store: Path, fd: int | None, place: _Place | None) -> None:
        self.store = store
        self._fd = fd
        self._place = place
        self._held = True

    def require(self, store: Path) -> None:
        """This lock is held, for ``store`` -- or the caller has a bug."""
        if not self._held or self.store != store:
            raise RuntimeError("the writer lock of another store, or not held")

    def verify(self) -> None:
        """The path still leads to the locked target, and the lock file there
        is still the locked one."""
        if not self._held:
            raise RuntimeError("the writer lock is not held")
        if self._fd is None or self._place is None:
            return
        try:
            same = _leads_to(self.store) == self._place.identity()
        except OSError:
            same = False
        if not same:
            raise StoreLockError(STORE_RETARGETED)
        try:
            self._place.check_lock(self._fd)
        except OSError:
            raise StoreLockError(STORE_LOCK_REFUSED) from None

    def verify_write(self, directory: int | str, name: str) -> None:
        """:meth:`verify`, and the write lands exactly on the locked target:
        ``directory`` is the one the WRITER opened (``atomic_write``'s
        ``precommit``), not a path looked up again."""
        self.verify()
        if self._place is None:
            return
        try:
            where = (
                os.fstat(directory)
                if isinstance(directory, int)
                else os.stat(directory)
            )
            same = (where.st_dev, where.st_ino, name) == self._place.identity()
        except OSError:
            same = False
        if not same:
            raise StoreLockError(STORE_RETARGETED)

    def release(self) -> None:
        if not self._held:
            return
        self._held = False
        if self._fd is not None:
            _unlock(self._fd)
            os.close(self._fd)
            self._fd = None
        if self._place is not None:
            self._place.close()
            self._place = None


def _unlock(fd: int) -> None:
    """Release explicitly: a forked child's copy of ``fd`` would otherwise
    keep the lock past the close. The file itself stays."""
    if sys.platform == "win32":
        return
    import fcntl

    with contextlib.suppress(OSError):
        fcntl.flock(fd, fcntl.LOCK_UN)


class _Acquirer:
    """One bounded acquisition: :meth:`attempt` until it answers a lock."""

    def __init__(self, store: Path) -> None:
        self.store = store
        self.waiting_for = STORE_LOCKED
        self._place: _Place | None = None
        self._fd: int | None = None

    def _open(self, place: _Place) -> int | None:
        try:
            return place.open_lock()
        except FileExistsError:
            return None  # lost a creation race: open what is there next time
        except PlainFileRefused:
            raise StoreLockError(STORE_LOCK_REFUSED) from None
        except PermissionError:
            if place.lock_is_there():
                # Another user's: 0600, so this user cannot open it.
                raise StoreLockError(STORE_LOCK_REFUSED) from None
            raise  # the directory cannot be written, nor could the store be

    def attempt(self) -> StoreLock | None:
        """The lock, or ``None``: held by another writer, or look again."""
        if sys.platform == "win32":
            return StoreLock(self.store, None, None)
        import fcntl

        if self._place is None:
            self._place = _Place(self.store)
        place = self._place
        if self._fd is None:
            self._fd = self._open(place)
            if self._fd is None:
                return None
        fd = self._fd
        status = os.fstat(fd)
        if status.st_uid != os.geteuid():
            raise StoreLockError(STORE_LOCK_REFUSED)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                self.waiting_for = STORE_LOCKED
                return None
            raise StoreLockError(STORE_LOCK_UNSUPPORTED) from None
        try:
            place.check_lock(fd)
        except OSError:
            # Replaced between the open and the lock: start over with the
            # file that is there now.
            self.close()
            return None
        if _leads_to(self.store) != place.identity():
            # The path leads elsewhere now: lock what it leads to.
            self.waiting_for = STORE_RETARGETED
            self.close()
            return None
        if stat.S_IMODE(status.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        self._fd = self._place = None  # owned by the lock now
        return StoreLock(self.store, fd, place)

    def close(self) -> None:
        if self._fd is not None:
            _unlock(self._fd)
            os.close(self._fd)
            self._fd = None
        if self._place is not None:
            self._place.close()
            self._place = None


def _prepare(store: Path) -> None:
    # The directories a write would create, at the mode it creates them with.
    for created in make_store_dirs(store.parent):
        with contextlib.suppress(OSError):
            os.chmod(created, 0o700)  # a umask that stripped owner bits


def _deadline(timeout: float | None) -> float:
    # Read at call time: a test shortens the module's bound.
    return time.monotonic() + (LOCK_TIMEOUT_SECONDS if timeout is None else timeout)


@contextlib.contextmanager
def store_write_lock(
    store: Path, *, timeout: float | None = None
) -> Iterator[StoreLock]:
    """Hold ``store``'s writer lock, waiting at most ``timeout`` seconds."""
    _prepare(store)
    ends = _deadline(timeout)
    acquirer = _Acquirer(store)
    try:
        while (lock := acquirer.attempt()) is None:
            if time.monotonic() >= ends:
                raise StoreLockError(acquirer.waiting_for)
            time.sleep(_POLL_SECONDS)
    finally:
        acquirer.close()
    try:
        yield lock
    finally:
        lock.release()


@contextlib.asynccontextmanager
async def store_write_lock_async(
    store: Path, *, timeout: float | None = None
) -> AsyncIterator[StoreLock]:
    """:func:`store_write_lock` without blocking the event loop while it waits.

    A body that awaits must be short and bounded: other writers -- this
    loop's other tasks among them -- wait at most their own bound.
    """
    _prepare(store)
    ends = _deadline(timeout)
    acquirer = _Acquirer(store)
    try:
        while (lock := acquirer.attempt()) is None:
            if time.monotonic() >= ends:
                raise StoreLockError(acquirer.waiting_for)
            await asyncio.sleep(_POLL_SECONDS)
    finally:
        acquirer.close()
    try:
        yield lock
    finally:
        lock.release()
