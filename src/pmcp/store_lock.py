"""The user store's writer lock (Consiliency/pmcp#487 plan 3.10).

Every pmcp writer of ``~/.config/pmcp/pmcp.env`` -- ``pmcp secrets set``,
``pmcp secrets sync``, ``gateway.auth_connect`` and ``pmcp secrets
migrate-op`` -- holds ONE ``flock`` on a sibling lock file
(``pmcp.env.lock``) across its whole read-modify-write, so none of them can
overwrite what another just wrote. ``tests/test_store_writer_lock_487.py``
derives the writers from the AST and fails on one that does not take it.

* The lock file is opened by :func:`pmcp.atomic_write.open_plain_file`: never
  through a symlink, never a file with other names, created exclusively,
  private (0600). It must belong to this user. It is NEVER unlinked: removing
  it would let two writers lock two different files.
* ``flock`` belongs to the open file description, so it also excludes other
  threads and other tasks of one process: each acquisition opens the file
  again. It is released when the holder exits, however it exits, and the
  descriptor is not inherited by children.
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
import os
import stat
import sys
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

from pmcp.atomic_write import (
    PlainFileRefused,
    check_plain_file,
    make_store_dirs,
    open_plain_file,
)

#: Another pmcp writer kept the lock for the whole bounded wait.
STORE_LOCKED = "store_locked"
#: The lock file is a link, not a regular file, or another user's.
STORE_LOCK_REFUSED = "store_lock_refused"
#: The filesystem cannot lock the file.
STORE_LOCK_UNSUPPORTED = "store_lock_unsupported"

LOCK_TIMEOUT_SECONDS = 10.0
_POLL_SECONDS = 0.05
_LOCK_SUFFIX = ".lock"

_MESSAGES = {
    STORE_LOCKED: (
        errno.EAGAIN,
        "another pmcp process is writing it (store_locked); try again",
    ),
    STORE_LOCK_REFUSED: (
        errno.EACCES,
        "its lock file is not a plain file of yours (store_lock_refused)",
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
        code, message = _MESSAGES[reason]
        super().__init__(code, message)
        self.reason = reason
        self.sentence = message

    def __str__(self) -> str:
        return self.sentence


def lock_supported() -> bool:
    return sys.platform != "win32"


def lock_path(store: Path) -> Path:
    """The sibling lock file of ``store`` (in the directory as spelled)."""
    return store.with_name(store.name + _LOCK_SUFFIX)


class StoreLock:
    """A held writer lock. Released by its context manager, once."""

    def __init__(self, store: Path, fd: int | None) -> None:
        self.store = store
        self._fd = fd
        self._held = True

    def require(self, store: Path) -> None:
        """This lock is held, for ``store`` -- or the caller has a bug."""
        if not self._held or self.store != store:
            raise RuntimeError("the writer lock of another store, or not held")

    def verify(self) -> None:
        """The lock file at the path is still the locked one."""
        if not self._held:
            raise RuntimeError("the writer lock is not held")
        if self._fd is None:
            return
        where = lock_path(self.store)
        try:
            check_plain_file(self._fd, where.name, os.fspath(where.parent), None)
        except OSError:
            raise StoreLockError(STORE_LOCK_REFUSED) from None

    def release(self) -> None:
        if not self._held:
            return
        self._held = False
        if self._fd is not None:
            # Closing the only descriptor of the open file description
            # releases the flock. The file itself stays.
            os.close(self._fd)
            self._fd = None


class _Acquirer:
    """One bounded acquisition: :meth:`attempt` until it answers a lock."""

    def __init__(self, store: Path) -> None:
        self.store = store
        self.path = lock_path(store)
        self._fd: int | None = None

    def _open(self) -> int | None:
        try:
            return open_plain_file(
                self.path.name,
                parent=os.fspath(self.path.parent),
                dir_fd=None,
                flags=_FLAGS,
            )
        except FileExistsError:
            return None  # lost a creation race: open what is there next time
        except PlainFileRefused:
            raise StoreLockError(STORE_LOCK_REFUSED) from None

    def attempt(self) -> StoreLock | None:
        """The lock, or ``None`` while another writer holds it."""
        if sys.platform == "win32":
            return StoreLock(self.store, None)
        import fcntl

        if self._fd is None:
            self._fd = self._open()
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
                return None
            raise StoreLockError(STORE_LOCK_UNSUPPORTED) from None
        try:
            check_plain_file(fd, self.path.name, os.fspath(self.path.parent), None)
        except OSError:
            # Replaced between the open and the lock: start over with the
            # file that is there now.
            self.close()
            return None
        if stat.S_IMODE(status.st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        self._fd = None  # owned by the lock now
        return StoreLock(self.store, fd)

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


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
                raise StoreLockError(STORE_LOCKED)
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

    The body must not await: the loop's other tasks would wait out the bound.
    """
    _prepare(store)
    ends = _deadline(timeout)
    acquirer = _Acquirer(store)
    try:
        while (lock := acquirer.attempt()) is None:
            if time.monotonic() >= ends:
                raise StoreLockError(STORE_LOCKED)
            await asyncio.sleep(_POLL_SECONDS)
    finally:
        acquirer.close()
    try:
        yield lock
    finally:
        lock.release()
