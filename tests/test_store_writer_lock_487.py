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
from pathlib import Path
from typing import Any

import pytest

from pmcp import env_store, store_lock
from pmcp.cli_commands import secrets
from pmcp.store_lock import (
    STORE_LOCK_REFUSED,
    STORE_LOCKED,
    StoreLockError,
    lock_path,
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
