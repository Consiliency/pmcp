"""The user store's writer lock (Consiliency/pmcp#487 plan 3.10).

Real processes and threads, a few of each. Every wait is bounded by the lock
itself; nothing asserts an upper bound on elapsed time.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import os
import stat
import subprocess
import sys
import textwrap
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pmcp import env_store, store_lock
from pmcp.cli_commands import secrets
from pmcp.store_lock import (
    STORE_LOCK_REFUSED,
    STORE_LOCKED,
    StoreLockError,
    store_write_lock,
    store_write_lock_async,
)

from tests.test_secret_refs_487 import (  # noqa: F401 - host is a fixture
    NAMESPACED,
    REF,
    Host,
    _run,
    _start,
    _tools,
    host,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the writer lock is POSIX-only"
)

SRC = Path(__file__).resolve().parents[1] / "src" / "pmcp"
SECRET = "sk-plain-value-0123456789"

#: Holds the store's lock until its stdin closes.
HOLDER = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from pmcp.store_lock import store_write_lock
    with store_write_lock(Path(sys.argv[1])):
        print("held", flush=True)
        sys.stdin.read()
    """
)


#: Names the startup load may put into ``os.environ`` in the two new files.
NAMES = (
    NAMESPACED,
    "API_TOKEN",
    "EXA_API_KEY",
    "BRAVE_API_KEY",
    "TAVILY_API_KEY",
    "FIRECRAWL_API_KEY",
    "EMPTY_API_KEY",
    "KEEP_API_KEY",
    "NEW_API_KEY",
    "UNRELATED",
    "LAST",
    "BASE",
    "URL",
)


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No name a test (or the startup load it drives) sets outlives the test.

    The load writes ``os.environ`` directly, and a later ``monkeypatch.setenv``
    of the same name would restore what the load wrote AFTER this fixture ran
    (``monkeypatch`` is torn down last): it is undone here first, then every
    name that was not there before is removed. The dotenv provenance, the
    startup-load state, the token cache, the ``op_path`` override, the op
    seams and the redaction registry are process-wide too; conftest's autouse
    fixtures reset them around every test.
    """
    before = set(os.environ)
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    yield
    monkeypatch.undo()
    for name in set(os.environ) - before:
        del os.environ[name]


def lock_path(store: Path) -> Path:
    """The lock file: a sibling of the file ``store`` leads to."""
    target = store.resolve()
    return target.with_name(target.name + ".lock")


class Holder:
    def __init__(self, store: Path) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-c", HOLDER, str(store)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def __enter__(self) -> Holder:
        assert self.process.stdout is not None
        assert self.process.stdout.readline().strip() == "held"
        return self

    def release(self) -> None:
        assert self.process.stdin is not None
        if not self.process.stdin.closed:
            self.process.stdin.close()
        self.process.wait(timeout=60)

    def __exit__(self, *_exc: object) -> None:
        try:
            self.release()
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=60)
            assert self.process.stdout is not None
            self.process.stdout.close()


@pytest.fixture
def store(tmp_path: Path) -> Path:
    path = tmp_path / "config" / "pmcp.env"
    path.parent.mkdir()
    return path


# --- the lock itself -------------------------------------------------------------


def test_the_lock_file_is_private_and_never_unlinked(store: Path) -> None:
    with store_write_lock(store) as held:
        held.verify()
        first = os.stat(lock_path(store))
        assert stat.S_IMODE(first.st_mode) == 0o600
    with store_write_lock(store):
        pass
    again = os.stat(lock_path(store))
    assert (again.st_ino, again.st_dev) == (first.st_ino, first.st_dev)
    assert again.st_size == 0


def test_a_loose_lock_file_is_tightened_by_its_owner(store: Path) -> None:
    lock_path(store).touch()
    lock_path(store).chmod(0o644)
    with store_write_lock(store):
        assert stat.S_IMODE(os.stat(lock_path(store)).st_mode) == 0o600


@pytest.mark.parametrize("shape", ["symlink", "dangling", "directory", "fifo", "hard"])
def test_anything_but_a_plain_file_is_refused(store: Path, shape: str) -> None:
    lock = lock_path(store)
    victim = store.parent / "victim"
    if shape == "symlink":
        victim.touch()
        lock.symlink_to(victim)
    elif shape == "dangling":
        lock.symlink_to(victim)
    elif shape == "directory":
        lock.mkdir()
    elif shape == "fifo":
        os.mkfifo(lock)
    else:
        victim.touch()
        os.link(victim, lock)
    with pytest.raises(StoreLockError) as refused, store_write_lock(store, timeout=0.2):
        pass
    assert refused.value.reason == STORE_LOCK_REFUSED
    if shape == "dangling":
        assert not victim.exists()


def test_another_users_lock_file_is_refused(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path(store).touch(mode=0o600)
    mine = os.geteuid()
    monkeypatch.setattr(store_lock.os, "geteuid", lambda: mine + 1)
    with pytest.raises(StoreLockError) as refused, store_write_lock(store, timeout=0.2):
        pass
    assert refused.value.reason == STORE_LOCK_REFUSED


def test_a_filesystem_that_cannot_lock_is_typed(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import fcntl

    def no_locks(*_args: object) -> None:
        raise OSError(errno.ENOLCK, "no locks")

    monkeypatch.setattr(fcntl, "flock", no_locks)
    with pytest.raises(StoreLockError) as refused, store_write_lock(store, timeout=0.2):
        pass
    assert refused.value.reason == "store_lock_unsupported"


def test_a_lock_file_replaced_under_the_waiter_is_never_the_lock(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The descriptor locked must be the file the path names."""
    import fcntl

    real = fcntl.flock
    swapped: list[int] = []

    def swap_then_lock(fd: int, how: int) -> None:
        if not swapped:
            swapped.append(fd)
            lock_path(store).unlink()
            lock_path(store).touch(mode=0o600)
        real(fd, how)

    monkeypatch.setattr(fcntl, "flock", swap_then_lock)
    with store_write_lock(store, timeout=30) as held:
        held.verify()
    assert swapped


def test_a_held_lock_times_out_typed_across_processes(store: Path) -> None:
    with Holder(store) as holder:
        with (
            pytest.raises(StoreLockError) as refused,
            store_write_lock(store, timeout=0.2),
        ):
            pass
        assert refused.value.reason == STORE_LOCKED
        holder.release()
        with store_write_lock(store, timeout=30):
            pass


def test_a_killed_holder_releases_the_lock(store: Path) -> None:
    with Holder(store) as holder:
        holder.process.kill()
        holder.process.wait(timeout=60)
        with store_write_lock(store, timeout=30):
            pass


def test_threads_exclude_each_other(store: Path) -> None:
    inside: list[int] = []
    overlaps: list[int] = []

    def worker() -> None:
        for _ in range(5):
            with store_write_lock(store, timeout=60):
                inside.append(1)
                overlaps.append(len(inside))
                inside.pop()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert len(overlaps) == 20 and set(overlaps) == {1}


def test_the_lock_is_not_inherited_by_a_child(store: Path) -> None:
    child = None
    try:
        with store_write_lock(store):
            child = subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.read()"],
                stdin=subprocess.PIPE,
            )
        with store_write_lock(store, timeout=30):
            pass
    finally:
        if child is not None:
            child.communicate(timeout=60)


def test_the_async_wait_does_not_block_the_loop_and_can_be_cancelled(
    store: Path,
) -> None:
    async def main() -> None:
        ticks = 0
        entered = False

        async def wait_for_it() -> None:
            nonlocal entered
            async with store_write_lock_async(store, timeout=60):
                entered = True

        with store_write_lock(store):
            waiter = asyncio.ensure_future(wait_for_it())
            for _ in range(20):
                await asyncio.sleep(0.01)
                ticks += 1
            assert not waiter.done()
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
        assert ticks == 20 and not entered
        async with store_write_lock_async(store, timeout=30):
            pass

    asyncio.run(main())


def test_a_lock_of_another_store_or_released_is_refused(store: Path) -> None:
    with store_write_lock(store) as held:
        with pytest.raises(RuntimeError):
            held.require(store.with_name("other.env"))
    with pytest.raises(RuntimeError):
        held.require(store)


# --- the lock belongs to the file a write replaces (#510 r1) ---------------------


def test_the_lock_is_a_sibling_of_the_resolved_target(store: Path) -> None:
    dotfiles = store.parent.parent / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "real.env").write_text("A=1\n")
    store.symlink_to(dotfiles / "real.env")
    with store_write_lock(store):
        assert (dotfiles / "real.env.lock").exists()
    assert [p.name for p in store.parent.iterdir()] == ["pmcp.env"]


def test_two_paths_to_one_store_share_the_lock(store: Path) -> None:
    store.write_text("A=1\n")
    other = store.parent.parent / "other.env"
    other.symlink_to(store)
    with (
        store_write_lock(store),
        pytest.raises(StoreLockError) as refused,
        store_write_lock(other, timeout=0.2),
    ):
        pass
    assert refused.value.reason == STORE_LOCKED


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory modes")
@pytest.mark.parametrize("exists", [True, False])
def test_a_read_only_config_directory_linking_elsewhere_still_writes(
    host: Host,  # noqa: F811
    exists: bool,
) -> None:
    """The layout main could write (Astra F1, Claude N5.1)."""
    dotfiles = host.home / "dotfiles"
    dotfiles.mkdir()
    target = dotfiles / "pmcp.env"
    if exists:
        target.write_text("KEEP_API_KEY=keep\n")
    host.store.symlink_to(target)
    _start(host)
    host.store.parent.chmod(0o500)
    try:
        assert _run(_set(host))["ok"] is True
        assert _run(_sync(host))["ok"] is True
        assert _run(_auth_connect(host))["ok"] is True
    finally:
        host.store.parent.chmod(0o700)
    values = env_store.read_env_file(target)
    assert values["NEW_API_KEY"] == SECRET
    assert values.get("KEEP_API_KEY") == ("keep" if exists else None)
    assert sorted(p.name for p in dotfiles.iterdir()) == [
        "pmcp.env",
        "pmcp.env.lock",
    ]


@pytest.mark.parametrize("dir_fd", [True, False])
def test_the_lock_works_by_descriptor_and_by_pathname(
    store: Path, monkeypatch: pytest.MonkeyPatch, dir_fd: bool
) -> None:
    from pmcp import atomic_write

    if not dir_fd:
        monkeypatch.setattr(atomic_write, "_DIR_FD_SUPPORTED", False)
    target = store.with_name("real.env")
    store.symlink_to("real.env")
    with store_write_lock(store) as held:
        held.verify()
        assert target.with_name("real.env.lock").exists()


def test_a_store_name_no_sibling_can_extend_is_still_locked(store: Path) -> None:
    long = store.with_name("n" * 253)
    long.write_text("A=1\n")
    store.symlink_to(long)
    with store_write_lock(store) as held:
        held.verify()
    names = {p.name for p in store.parent.iterdir()} - {"pmcp.env", long.name}
    assert len(names) == 1 and names.pop().startswith(".pmcp-")


def test_a_link_re_pointed_while_waiting_locks_the_new_target(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    for name in ("one", "two"):
        store.with_name(name).write_text("A=1\n")
    store.symlink_to("one")
    real = fcntl.flock
    moved: list[int] = []

    def move_then_lock(fd: int, how: int) -> None:
        if not moved and how != fcntl.LOCK_UN:
            moved.append(fd)
            store.unlink()
            store.symlink_to("two")
        real(fd, how)

    monkeypatch.setattr(fcntl, "flock", move_then_lock)
    with store_write_lock(store, timeout=30) as held:
        held.verify()
        monkeypatch.undo()
        with (
            pytest.raises(StoreLockError),
            store_write_lock(store.with_name("two"), timeout=0.2),
        ):
            pass
        with store_write_lock(store.with_name("one"), timeout=30):
            pass


def test_a_link_that_keeps_moving_is_typed(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl

    for name in ("one", "two"):
        store.with_name(name).write_text("A=1\n")
    store.symlink_to("one")
    real = fcntl.flock

    def move_then_lock(fd: int, how: int) -> None:
        if how != fcntl.LOCK_UN:
            to = "one" if os.readlink(store) == "two" else "two"
            store.unlink()
            store.symlink_to(to)
        real(fd, how)

    monkeypatch.setattr(fcntl, "flock", move_then_lock)
    with pytest.raises(StoreLockError) as refused, store_write_lock(store, timeout=0.2):
        pass
    assert refused.value.reason == "store_retargeted"


def test_a_write_never_lands_on_a_target_that_is_not_the_locked_one(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("one", "two"):
        host.store.with_name(name).write_text("KEEP_API_KEY=keep\n")
    host.store.symlink_to("one")
    _start(host)
    real = env_store.read_store_for_update
    reads: list[int] = []

    def move_after_the_locked_read(*args: Any, **kwargs: Any) -> Any:
        values = real(*args, **kwargs)
        reads.append(1)
        if len(reads) == 2:  # the first is judged before the lock
            host.store.unlink()
            host.store.symlink_to("two")
        return values

    monkeypatch.setattr(env_store, "read_store_for_update", move_after_the_locked_read)
    with pytest.raises(StoreLockError) as refused:
        env_store.set_env_value("user", "NEW_API_KEY", SECRET)
    assert refused.value.reason == "store_retargeted"
    for name in ("one", "two"):
        assert host.store.with_name(name).read_text() == "KEEP_API_KEY=keep\n"


def _files(directory: Path) -> set[str]:
    return {str(p.relative_to(directory)) for p in directory.rglob("*")}


@pytest.mark.parametrize(
    "shape",
    ["to-directory", "dangling-directory", "fifo", "loop", "not-utf8", "bad-entry"],
)
@pytest.mark.parametrize("writer", ["set", "sync", "auth_connect"])
def test_a_refused_target_leaves_no_lock_file(
    host: Host,  # noqa: F811
    shape: str,
    writer: str,
) -> None:
    _start(host)
    store = host.store
    if shape == "to-directory":
        store.with_name("d").mkdir()
        store.symlink_to("d")
    elif shape == "dangling-directory":
        store.symlink_to("d/")
    elif shape == "fifo":
        os.mkfifo(store)
    elif shape == "loop":
        store.symlink_to("pmcp.env")
    elif shape == "not-utf8":
        store.write_bytes(b"A=\xff\n")
    else:
        store.write_text("bad-name=1\n")
    before = _files(host.home)
    out = _run(
        {"set": _set, "sync": _sync, "auth_connect": _auth_connect}[writer](host)
    )
    assert out["ok"] is False
    assert _files(host.home) == before


@pytest.mark.parametrize("writer", ["set", "sync", "auth_connect"])
def test_a_stored_value_no_writer_accepts_can_be_replaced(
    host: Host,  # noqa: F811
    writer: str,
) -> None:
    """As on main: the MERGED result is judged, not the value it replaces."""
    key = NAMESPACED if writer == "auth_connect" else "NEW_API_KEY"
    host.store.write_text(f'KEEP_API_KEY=keep\n{key}="two\nlines"\n')
    _start(host)

    async def overwrite() -> dict[str, Any]:
        (host.root / ".env.pmcp").write_text(f"NEW_API_KEY={SECRET}\n")
        return await secrets.run_secrets_sync(
            argparse.Namespace(
                from_scope="project", to_scope="user", project=host.root, overwrite=True
            )
        )

    run = {"set": lambda: _set(host), "sync": overwrite}.get(
        writer, lambda: _auth_connect(host)
    )
    out = _run(run())
    assert out["ok"] is True, out
    assert env_store.read_env_file(host.store) == {"KEEP_API_KEY": "keep", key: SECRET}


def test_another_entrys_multi_line_value_still_refuses_and_creates_nothing(
    host: Host,  # noqa: F811
) -> None:
    host.store.write_text('OTHER="two\nlines"\n')
    _start(host)
    before = _files(host.home)
    for writer in (_set, _sync, _auth_connect):
        assert _run(writer(host))["ok"] is False
    assert _files(host.home) == before


def test_the_writers_own_directory_is_compared_with_the_locked_one(
    store: Path,
) -> None:
    """Not only the path looked up again: the descriptor the rename uses."""
    elsewhere = store.parent.parent / "elsewhere"
    elsewhere.mkdir()
    with store_write_lock(store) as held:
        here = os.open(store.parent, os.O_RDONLY)
        there = os.open(elsewhere, os.O_RDONLY)
        try:
            held.verify_write(here, "pmcp.env")
            held.verify_write(os.fspath(store.parent), "pmcp.env")
            for directory, name in (
                (there, "pmcp.env"),
                (os.fspath(elsewhere), "pmcp.env"),
                (here, "other"),
                ("/nonexistent-487", "pmcp.env"),
            ):
                with pytest.raises(StoreLockError) as refused:
                    held.verify_write(directory, name)
                assert refused.value.reason == "store_retargeted"
        finally:
            os.close(here)
            os.close(there)


def test_a_writer_that_opened_another_directory_writes_nothing(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The link moves while the writer resolves it, then moves back: the path
    looks right again, the descriptor is not the locked directory."""
    from pmcp import atomic_write

    if not atomic_write._DIR_FD_SUPPORTED:
        pytest.skip("descriptor walk")
    for name in ("one", "two"):
        (host.home / name).mkdir()
        (host.home / name / "real.env").write_text("KEEP_API_KEY=keep\n")
    host.store.symlink_to(host.home / "one" / "real.env")
    _start(host)
    real = atomic_write.open_final_directory

    def swapped(path: Any) -> Any:
        host.store.unlink()
        host.store.symlink_to(host.home / "two" / "real.env")
        try:
            return real(path)
        finally:
            host.store.unlink()
            host.store.symlink_to(host.home / "one" / "real.env")

    # Only the writer's own resolution (store_lock imported its own name).
    monkeypatch.setattr(atomic_write, "open_final_directory", swapped)
    with pytest.raises(StoreLockError) as refused:
        env_store.set_env_value("user", "NEW_API_KEY", SECRET)
    assert refused.value.reason == "store_retargeted"
    for name in ("one", "two"):
        assert (host.home / name / "real.env").read_text() == "KEEP_API_KEY=keep\n"


@pytest.mark.parametrize(("key", "value"), [("bad-name", "v"), ("K_API_KEY", "a\nb")])
def test_an_invalid_entry_is_refused_before_the_lock(
    host: Host,  # noqa: F811
    key: str,
    value: str,
) -> None:
    host.store.parent.rmdir()
    _start(host)
    out = _run(secrets.run_secrets_set(_set_args(host, key, value)))
    assert out["ok"] is False
    with pytest.raises(ValueError):
        env_store.set_env_value("user", key, value)
    assert not host.store.parent.exists()


def test_auth_connect_refuses_a_multi_line_value_before_the_lock(
    host: Host,  # noqa: F811
) -> None:
    _start(host)
    out = _run(
        _tools(host).auth_connect(
            {"server_name": "brightdata", "credential": "a\nb", "scope": "user"}
        )
    )
    assert not out.ok and _files(host.store.parent) == set()


def test_the_release_is_explicit_so_a_forked_child_does_not_keep_the_lock(
    store: Path,
) -> None:
    """A fork shares the open file description; LOCK_UN releases it anyway."""
    read_end, write_end = os.pipe()
    with store_write_lock(store):
        child = os.fork()
        if child == 0:  # pragma: no cover - the child
            os.close(write_end)
            os.read(read_end, 1)  # until the parent closes its end
            os._exit(0)
    try:
        with store_write_lock(store, timeout=30):
            pass
    finally:
        os.close(read_end)
        os.close(write_end)
        os.waitpid(child, 0)


def test_a_hard_linked_lock_file_says_so(store: Path) -> None:
    store.with_name("victim").touch()
    os.link(store.with_name("victim"), lock_path(store))
    with pytest.raises(StoreLockError, match="hard link"), store_write_lock(store):
        pass


@pytest.mark.skipif(os.geteuid() == 0, reason="root opens anything")
def test_a_lock_file_this_user_cannot_open_is_typed(store: Path) -> None:
    """As one ``sudo pmcp`` created: root's, 0600."""
    lock_path(store).touch()
    lock_path(store).chmod(0)
    with pytest.raises(StoreLockError, match="owner or mode") as refused:
        with store_write_lock(store):
            pass
    assert refused.value.reason == STORE_LOCK_REFUSED


# --- every writer takes it -------------------------------------------------------

#: What rewrites a credential store's file.
STORE_FILE_WRITERS = {"write_env_file", "rewrite_user_store", "backup_user_store"}
LOCKS = {"scope_write_lock", "store_write_lock", "store_write_lock_async"}


def _name(node: ast.AST) -> str:
    return getattr(node, "id", getattr(node, "attr", ""))


def unlocked_writers(sources: dict[str, str]) -> tuple[list[str], set[str]]:
    """``(calls outside a lock, every calling function)``."""
    bad: list[str] = []
    seen: set[str] = set()

    def visit(node: ast.AST, module: str, fn: str, locked: bool) -> None:
        for child in ast.iter_child_nodes(node):
            inner_fn, inner_locked = fn, locked
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                # A function defined inside a with-block runs elsewhere.
                inner_fn, inner_locked = getattr(child, "name", "<lambda>"), False
            if isinstance(child, (ast.With, ast.AsyncWith)) and any(
                isinstance(item.context_expr, ast.Call)
                and _name(item.context_expr.func) in LOCKS
                for item in child.items
            ):
                inner_locked = True
            if isinstance(child, ast.Call) and _name(child.func) in STORE_FILE_WRITERS:
                seen.add(f"{module}:{fn}")
                if not locked:
                    bad.append(f"{module}:{fn}")
            elif (
                isinstance(child, (ast.Name, ast.Attribute))
                and _name(child) in STORE_FILE_WRITERS
                and isinstance(getattr(child, "ctx", None), ast.Load)
                and not (isinstance(node, ast.Call) and node.func is child)
            ):
                # Handed on by reference: a call that escapes this scan.
                bad.append(f"{module}:{fn} (by reference)")
            visit(child, module, inner_fn, inner_locked)

    for module, source in sources.items():
        visit(ast.parse(source), module, "<module>", False)
    return bad, seen


def _sources() -> dict[str, str]:
    return {
        path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(SRC.rglob("*.py"))
    }


def test_every_store_writer_in_src_holds_the_lock() -> None:
    bad, seen = unlocked_writers(_sources())
    assert bad == []
    # The inventory: a new writer joins this list and takes the lock.
    assert seen == {
        "env_store.py:set_env_value",
        "cli_commands/secrets.py:run_secrets_sync",
        "cli_commands/migrate_op.py:_write",
    }


def test_the_callers_of_set_env_value_are_the_known_writers() -> None:
    callers = {
        f"{module}:{fn.name}"
        for module, source in _sources().items()
        for fn in ast.walk(ast.parse(source))
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(n, ast.Call) and _name(n.func) == "set_env_value"
            for n in ast.walk(fn)
        )
    }
    assert callers == {
        "cli_commands/secrets.py:_set_package_key",
        "cli_commands/secrets.py:run_secrets_set",
        "tools/handlers.py:_write_secret",
    }


def test_no_other_module_writes_the_user_stores_file() -> None:
    """Every write primitive of the store is in ``env_store`` (and the one
    atomic writer's call sites are pinned by test_atomic_write_confinement)."""
    for module, source in _sources().items():
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Call) and _name(node.func) == "create_exclusive":
                assert module in ("env_store.py", "atomic_write.py"), module


def test_the_writer_scan_sees_each_shape() -> None:
    source = (
        "def bare(p):\n    write_env_file(p, {}, confine_to=None)\n"
        "def locked(p):\n    with scope_write_lock('user', p):\n"
        "        write_env_file(p, {}, confine_to=None)\n"
        "def after(p):\n    with scope_write_lock('user', p):\n        pass\n"
        "    env_store.write_env_file(p, {}, confine_to=None)\n"
        "def deferred(p):\n    with scope_write_lock('user', p):\n"
        "        return lambda: rewrite_user_store(p, b'', held=None)\n"
        "def by_reference(p):\n    w = write_env_file\n    w(p)\n"
    )
    bad, seen = unlocked_writers({"x.py": source})
    assert {b.split(":")[1] for b in bad} == {
        "bare",
        "after",
        "<lambda>",
        "by_reference (by reference)",
    }
    assert "x.py:locked" in seen


def _set_args(h: Host, key: str, value: str) -> argparse.Namespace:
    return argparse.Namespace(key=key, value=value, scope="user", project=h.root)


async def _set(h: Host) -> dict[str, Any]:
    return await secrets.run_secrets_set(_set_args(h, "NEW_API_KEY", SECRET))


async def _sync(h: Host) -> dict[str, Any]:
    (h.root / ".env.pmcp").write_text(f"NEW_API_KEY={SECRET}\n")
    return await secrets.run_secrets_sync(
        argparse.Namespace(
            from_scope="project", to_scope="user", project=h.root, overwrite=False
        )
    )


async def _auth_connect(h: Host) -> dict[str, Any]:
    out = await _tools(h).auth_connect(
        {"server_name": "brightdata", "credential": SECRET, "scope": "user"}
    )
    return {"ok": out.ok, "error": out.message}


@pytest.mark.parametrize("writer", [_set, _sync, _auth_connect])
def test_each_writer_refuses_typed_while_another_process_writes(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    writer: Any,
) -> None:
    host.write_store("KEEP_API_KEY=keep-this-value\n")
    _start(host)
    before = host.store.read_bytes()
    monkeypatch.setattr(store_lock, "LOCK_TIMEOUT_SECONDS", 0.2)
    with Holder(host.store) as holder:
        out = _run(writer(host))
        assert out["ok"] is False
        assert "store_locked" in out["error"]
        assert SECRET not in str(out)
        assert host.store.read_bytes() == before
        assert os.environ.get(NAMESPACED) is None
        holder.release()
        monkeypatch.setattr(store_lock, "LOCK_TIMEOUT_SECONDS", 30.0)
        assert _run(writer(host))["ok"] is True
    assert "KEEP_API_KEY=keep-this-value" in host.store.read_text()


def test_the_project_store_is_not_locked(host: Host) -> None:  # noqa: F811
    _start(host)
    env_store.set_env_value("project", "K_API_KEY", "v", host.root)
    assert sorted(p.name for p in host.root.iterdir()) == [".env.pmcp", ".git"]


def test_auth_connect_waits_without_blocking_the_event_loop(
    host: Host,  # noqa: F811
) -> None:
    host.write_store("KEEP_API_KEY=keep-this-value\n")
    _start(host)

    async def main() -> None:
        with store_write_lock(host.store):
            call = asyncio.ensure_future(_auth_connect(host))
            for _ in range(20):
                await asyncio.sleep(0.01)
            assert not call.done()
        out = await call
        assert out["ok"] is True

    asyncio.run(main())
    assert SECRET in host.store.read_text()


def test_auth_connect_never_overwrites_a_reference_written_while_it_waited(
    host: Host,  # noqa: F811
) -> None:
    host.write_store(f"{NAMESPACED}=old-plain-value\n")
    _start(host)

    async def main() -> dict[str, Any]:
        with store_write_lock(host.store):
            call = asyncio.ensure_future(_auth_connect(host))
            for _ in range(20):
                await asyncio.sleep(0.01)
            assert not call.done()
            host.write_store(f"{NAMESPACED}={REF}\n")
        return await call

    out = asyncio.run(main())
    assert out["ok"] is False and "secret reference" in out["error"]
    assert host.store.read_text() == f"{NAMESPACED}={REF}\n"


def test_concurrent_processes_lose_no_update(host: Host) -> None:  # noqa: F811
    script = textwrap.dedent(
        """
        import sys
        from pmcp import store_lock
        from pmcp.env_store import set_env_value
        store_lock.LOCK_TIMEOUT_SECONDS = 60.0
        for i in range(5):
            set_env_value("user", f"W{sys.argv[1]}_{i}_KEY", "v")
        """
    )
    env = {**os.environ, "HOME": str(host.home)}
    processes = [
        subprocess.Popen([sys.executable, "-c", script, str(n)], env=env, cwd=host.root)
        for n in range(3)
    ]
    for process in processes:
        assert process.wait(timeout=120) == 0
    values = env_store.read_env_file(host.store)
    assert set(values) == {f"W{n}_{i}_KEY" for n in range(3) for i in range(5)}
    assert stat.S_IMODE(os.stat(host.store).st_mode) == 0o600
