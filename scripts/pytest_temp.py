#!/usr/bin/env python3
"""Run pytest in this interpreter with unique, explicitly owned scratch space."""

from __future__ import annotations

import argparse
import errno
import os
from pathlib import Path
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from typing import Any, Callable

POSIX = os.name == "posix"
LINUX = sys.platform.startswith("linux")
# Unreaped waits keep pytest's pid and process-group id reserved while
# left-over processes are signalled (os.waitid reached macOS in 3.13).
HAVE_WAITID = hasattr(os, "waitid") and hasattr(os, "WNOWAIT")
# Seconds left-over processes get after SIGTERM before SIGKILL, and after
# SIGKILL before the runner gives up and retains the scratch.
GROUP_GRACE = 5.0
POLL = 0.01
PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36
EXITED_CODES = {
    getattr(os, name)
    for name in ("CLD_EXITED", "CLD_KILLED", "CLD_DUMPED")
    if hasattr(os, name)
}


def _prctl() -> Callable[..., int] | None:
    """Linux prctl(2), or None where it cannot be called."""
    if not LINUX:
        return None
    try:
        import ctypes

        prctl: Callable[..., int] = ctypes.CDLL(None, use_errno=True).prctl
        return prctl
    except (ImportError, OSError, AttributeError):
        return None


def _has_children() -> bool:
    """Whether this process has any child: live, exited or hidden from /proc.

    Asks the kernel, because hidepid hides other users' processes in /proc.
    """
    waitid: Callable[..., Any] = getattr(os, "waitid")
    try:
        waitid(
            getattr(os, "P_ALL"),
            0,
            os.WEXITED | os.WNOHANG | getattr(os, "WNOWAIT"),
        )
    except ChildProcessError:
        return False
    return True


def _become_subreaper() -> bool:
    """On Linux, adopt every orphaned descendant, including ones that left
    pytest's session with setsid, so none can outlive the scratch unseen.

    Every child is later signalled and waited for as pytest's, so this refuses
    if the process already has one.
    """
    prctl = _prctl()
    try:
        if prctl is None or _has_children():
            return False
        return prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
    except OSError:
        return False


def _die_with_parent() -> Callable[[], None] | None:
    """A pre-exec hook that has the kernel SIGKILL pytest if its parent dies.

    This covers a parent that was itself SIGKILLed and so cannot stop pytest.
    SIGKILL, because pytest may ignore or handle anything milder, and nothing
    would be left to escalate.
    """
    prctl = _prctl()
    if prctl is None:
        return None
    parent = os.getpid()

    def hook() -> None:
        prctl(PR_SET_PDEATHSIG, int(signal.SIGKILL), 0, 0, 0)
        if os.getppid() != parent:  # it died before the request took effect
            os.kill(os.getpid(), signal.SIGKILL)

    return hook


def _status(result: int) -> int:
    return 128 - result if result < 0 else result


def _live(predicate: Callable[[int, int, int], bool]) -> list[int]:
    """Pids of live (non-zombie) processes in /proc matching (pid, ppid, pgrp)."""
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as handle:
                data = handle.read().decode("ascii", "replace")
        except OSError:
            continue
        fields = data[data.rindex(")") + 2 :].split()
        pid, state = int(name), fields[0]
        if state not in ("Z", "X") and predicate(pid, int(fields[1]), int(fields[2])):
            found.append(pid)
    return found


def _await_exit_unreaped(pid: int, adopting: bool, watch: Callable[[], None]) -> None:
    """Wait for a child to exit without reaping it, calling watch() on each poll.

    If adopting, also reap adopted orphans as soon as they exit, so a killed test
    process does not linger as a zombie that still looks alive to the tests.
    """
    # getattr: only reached when HAVE_WAITID (absent on macOS before 3.13).
    waitid: Callable[..., Any] = getattr(os, "waitid")
    peek = os.WEXITED | os.WNOHANG | getattr(os, "WNOWAIT")
    while True:
        watch()
        if adopting:
            while True:
                info = waitid(getattr(os, "P_ALL"), 0, peek)
                if info is None or info.si_code not in EXITED_CODES:
                    break
                if info.si_pid == pid:
                    return
                try:
                    os.waitpid(info.si_pid, 0)
                except ChildProcessError:
                    pass
        else:
            info = waitid(getattr(os, "P_PID"), pid, peek)
            # macOS reports a stopped child even with WEXITED: exits only.
            if info is not None and info.si_code in EXITED_CODES:
                return
        time.sleep(POLL)


def _drain_group(pgid: int) -> bool:
    """Stop members of pytest's process group. Returns True when none remain.

    Run while the exited leader is unreaped (HAVE_WAITID), its zombie keeps the
    group id reserved, so no signal can reach an unrelated group. Membership
    can only be observed on Linux; elsewhere the group is signalled blindly.
    """

    def alive() -> bool:
        return bool(_live(lambda pid, _ppid, pgrp: pgrp == pgid and pid != pgid))

    for sig in (signal.SIGTERM, signal.SIGKILL):
        if LINUX and not alive():
            return True
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return True
        deadline = time.monotonic() + (GROUP_GRACE if LINUX else 0.2)
        while time.monotonic() < deadline:
            if LINUX and not alive():
                return True
            time.sleep(POLL)
    return not alive() if LINUX else True


def _drain_adopted() -> bool:
    """Stop every remaining descendant. Returns True once none remain.

    This process is a subreaper and pytest is already reaped, so every live
    descendant is a child of this process or below one. The kernel reporting no
    children at all (ECHILD) is therefore the proof; /proc is used only to
    find children to signal, and pids of unreaped children cannot be reused.
    """
    for sig in (signal.SIGTERM, signal.SIGKILL):
        signalled: set[int] = set()
        deadline = time.monotonic() + GROUP_GRACE
        while True:
            try:
                while os.waitpid(-1, os.WNOHANG)[0]:
                    pass
            except ChildProcessError:
                return True
            if time.monotonic() >= deadline:
                break
            me = os.getpid()
            for pid in _live(lambda _pid, ppid, _pgrp: ppid == me):
                if pid not in signalled:
                    signalled.add(pid)
                    try:
                        os.kill(pid, sig)
                    except ProcessLookupError:
                        pass
            time.sleep(POLL)
    return False


def _finish(
    child: subprocess.Popen[bytes], adopting: bool, watch: Callable[[], None]
) -> tuple[int, str]:
    """Wait for pytest, stop what it left behind; return (status, retain reason)."""
    if not POSIX:
        return _status(child.wait()), ""  # Windows: pytest itself only
    if HAVE_WAITID:
        _await_exit_unreaped(child.pid, adopting, watch)
        if adopting:
            # Reserved group id: one TERM to its members, then confirm below.
            try:
                os.killpg(child.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            group_done = True
        else:
            group_done = _drain_group(child.pid)
        status = _status(child.wait())
    else:
        # No unreaped wait (macOS before 3.13): once pytest is reaped its group
        # id could be reused, so only check for it (signal 0) and never signal.
        status = _status(child.wait())
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            group_done = True
        except OSError:
            group_done = False
        else:
            group_done = False
    if adopting:
        if not _drain_adopted():
            return status, "processes pytest started did not exit"
        return status, ""
    if LINUX:
        return status, (
            "could not become a child subreaper, so detached descendants "
            "cannot be confirmed stopped"
        )
    if not group_done:
        return status, "processes in pytest's group may still be running"
    return status, ""


def _finish_safely(
    child: subprocess.Popen[bytes],
    adopting: bool,
    stop: Callable[[], None],
    watch: Callable[[], None],
) -> tuple[int, str]:
    try:
        return _finish(child, adopting, watch)
    except Exception as exc:
        reason = (
            f"could not confirm pytest's processes exited ({type(exc).__name__}: {exc})"
        )
        if child.returncode is None and child.poll() is None:
            stop()
        return _status(child.wait()), reason


def _remove_owned(root: Path) -> None:
    """Remove the owned scratch, restoring owner permissions tests may have dropped.

    Only entries inside the owned root are chmodded: directories on POSIX, and
    on Windows an entry whose own read-only attribute blocks its removal.
    Symlinks are removed, never followed or chmodded. A failure that remains is
    raised.
    """

    owned = os.path.abspath(root)
    granted: set[str] = set()

    def grant(target: str) -> None:
        target = os.path.abspath(target)
        if target in granted:
            return  # granting again cannot help; let the caller's error stand
        if os.path.commonpath([owned, target]) != owned or os.path.islink(target):
            raise PermissionError(f"not owned scratch: {target}")
        granted.add(target)
        mode = stat.S_IMODE(os.lstat(target).st_mode) | stat.S_IRWXU
        try:
            os.chmod(target, mode, follow_symlinks=False)
        except NotImplementedError as exc:
            # Linux raises this only when the target is a symlink: refuse.
            raise PermissionError(f"refusing to chmod a symlink: {target}") from exc
        except OSError as exc:
            if exc.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
                raise PermissionError(f"refusing to chmod: {target}") from exc
            raise

    def clear_read_only(target: str) -> None:
        """Windows refuses to delete an entry whose own attribute is read-only."""
        target = os.path.abspath(target)
        if os.path.commonpath([owned, target]) != owned:
            raise PermissionError(f"not owned scratch: {target}")
        info = os.lstat(target)
        reparse = getattr(info, "st_file_attributes", 0) & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
        )
        if stat.S_ISLNK(info.st_mode) or reparse:
            return  # chmod would follow the link out of the scratch
        if not stat.S_ISDIR(info.st_mode) and info.st_nlink > 1:
            # The attribute belongs to the file, not to this name for it.
            # With an errno, because rmtree sets the exception's filename, and
            # without one that replaces the message.
            raise PermissionError(
                errno.EPERM,
                f"read-only file has other hard links, not changed: {target}",
            )
        os.chmod(target, stat.S_IMODE(info.st_mode) | stat.S_IWRITE)

    def retry(func: Callable[..., Any], path: str, error: Any) -> None:
        exc = error[1] if isinstance(error, tuple) else error
        if isinstance(exc, FileNotFoundError):
            return  # already removed, e.g. by a recursive retry below
        if not isinstance(exc, PermissionError):
            raise exc
        if not POSIX:
            # The parent's mode does not matter here, only the entry's own.
            if func not in (os.unlink, os.remove, os.rmdir):
                raise exc
            try:
                clear_read_only(path)
                func(path)
            except FileNotFoundError:
                pass
            return
        if os.path.abspath(path) != owned:
            # Removing or listing an entry needs write and search permission
            # on its parent, which is always an owned directory here.
            grant(os.path.dirname(path))
        if func in (os.unlink, os.remove, os.rmdir):
            try:
                func(path)  # unlink never follows a symlink
            except FileNotFoundError:
                pass
        elif os.path.islink(path) or not os.path.isdir(path):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        elif os.path.abspath(path) in granted:
            raise exc  # already granted once: do not recurse again
        else:
            # The directory itself could not be listed or opened.
            grant(path)
            _rmtree(path, retry)

    _rmtree(str(root), retry)


def _rmtree(path: str, handler: Callable[..., None]) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=handler)
    else:
        shutil.rmtree(path, onerror=handler)


def _handled_signals() -> dict[int, Any]:
    """The signals to forward, with their current handlers.

    An inherited SIG_IGN is left alone (nohup, background jobs): pytest inherits
    it too, so the run keeps the protection its caller asked for.
    """
    signums = [signal.SIGINT, signal.SIGTERM]
    if POSIX:
        signums.append(signal.SIGHUP)
    return {
        sig: handler
        for sig in signums
        if (handler := signal.getsignal(sig)) is not signal.SIG_IGN
    }


def _in_fresh_child(work: Callable[[int, Callable[[], None]], int]) -> int:
    """Run work(owner pid, started) in a new child and return its status (Linux).

    A shell that execs the runner hands it the shell's children (background
    jobs, `>(tee log)`). They stay children of this process, which only forwards
    signals and waits for that one child, so supervision there never sees them.

    The child has its own session: a signal sent to the caller's process group
    arrives here only, and is forwarded once. If this process is killed, the
    child notices, stops pytest and removes the scratch.
    """
    owner = os.getpid()
    handled = _handled_signals()
    restore = {**handled, signal.SIGCHLD: signal.getsignal(signal.SIGCHLD)}
    supervisor = 0  # its pid while it is unreaped, so the pid cannot be reused

    def forward(signum: int, _frame: object) -> None:
        if supervisor:
            os.kill(supervisor, signum)

    sys.stdout.flush()
    sys.stderr.flush()
    # Hold signals until the child can take them, so none is lost or doubled.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, list(handled))
    try:
        # With SIGCHLD ignored the kernel would discard the child's status.
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        ready, unready = os.pipe()
        supervisor = os.fork()
        if supervisor == 0:
            status = 1
            try:
                os.close(ready)
                os.setsid()
                for sig, handler in handled.items():
                    # Drop a group-wide signal that came before setsid: the
                    # owner has it too and will forward it.
                    signal.signal(sig, signal.SIG_IGN)
                    signal.signal(sig, handler)

                def started() -> None:
                    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
                    os.close(unready)

                status = work(owner, started)
                sys.stdout.flush()
                sys.stderr.flush()
            except BaseException:
                traceback.print_exc()
            finally:
                os._exit(status)  # never return into the caller's stack
        os.close(unready)
        for sig in handled:
            signal.signal(sig, forward)
        os.read(ready, 1)  # end of file once the child is ready, or gone
        os.close(ready)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        # Polls: a signal just before a blocking wait would not be forwarded.
        _await_exit_unreaped(supervisor, False, lambda: None)
        pid, supervisor = supervisor, 0
        result = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        if result < 0:
            print(
                f"pytest_temp: the supervisor was killed by signal {-result}; "
                "any scratch it created was not removed",
                file=sys.stderr,
            )
        return _status(result)
    finally:
        for sig, handler in restore.items():
            signal.signal(sig, handler)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def _run_pytest(
    args: list[str],
    keep_temp: bool,
    parent: str,
    owner: int | None,
    started: Callable[[], None],
) -> int:
    """Run pytest in new scratch, stop what it leaves behind, clean up.

    Calls started() once signals are handled. If owner is given, it is the
    parent process whose death ends the run.
    """
    root: Path | None = None
    child: subprocess.Popen[bytes] | None = None
    interrupted = 0
    status = 1

    def signal_child(signum: int) -> None:
        if child is None or child.returncode is not None:
            return
        try:
            if POSIX:
                # start_new_session made pytest a group leader: reach its workers too.
                os.killpg(child.pid, signum)
            else:
                # Windows Popen.send_signal accepts only SIGTERM and CTRL events.
                child.terminate()
        except ProcessLookupError:
            pass
        except (OSError, ValueError) as exc:
            print(f"Could not forward signal to pytest: {exc}", file=sys.stderr)

    def forward(signum: int, _frame: object) -> None:
        nonlocal interrupted
        interrupted = signum
        signal_child(signum)

    def stop_pytest() -> None:
        signal_child(signal.SIGKILL if POSIX else signal.SIGTERM)

    orphaned_at: float | None = None

    def watch_owner() -> None:
        """Stop pytest if the runner that would forward signals here is gone."""
        nonlocal orphaned_at
        if owner is None or os.getppid() == owner:
            return
        now = time.monotonic()
        if orphaned_at is None:
            orphaned_at = now
            signal_child(signal.SIGTERM)
        elif now - orphaned_at >= GROUP_GRACE:
            stop_pytest()

    handlers = _handled_signals()
    adopting = _become_subreaper()
    if LINUX and not adopting:
        print(
            "pytest_temp: could not become a child subreaper; scratch will be retained",
            file=sys.stderr,
        )
    retain_reason = ""
    # An inherited SIGCHLD ignore makes the kernel discard exit statuses, so a
    # failing pytest would look like success; use the default while running.
    if POSIX:
        handlers.setdefault(signal.SIGCHLD, signal.getsignal(signal.SIGCHLD))
    # Install the handlers before creating scratch, so no signal can leave it behind.
    for sig in handlers:
        signal.signal(
            sig, signal.SIG_DFL if sig == getattr(signal, "SIGCHLD", None) else forward
        )
    try:
        started()
        try:
            root = Path(tempfile.mkdtemp(prefix="pmcp-pytest-", dir=parent))
            scratch = root / "tmp"
            scratch.mkdir()
            env = {
                **os.environ,
                "TMPDIR": str(scratch),
                "TEMP": str(scratch),
                "TMP": str(scratch),
            }
            print(f"pytest scratch: {root}", file=sys.stderr, flush=True)
            child = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    *args,
                    f"--basetemp={scratch / 'pytest'}",
                ],
                env=env,
                start_new_session=POSIX,
                preexec_fn=_die_with_parent(),
            )
            if interrupted:
                signal_child(interrupted)
            status, retain_reason = _finish_safely(
                child, adopting, stop_pytest, watch_owner
            )
        finally:
            if child is not None and child.returncode is None:
                # An exception escaped before pytest finished: stop it first.
                stop_pytest()
                status, retain_reason = _finish_safely(
                    child, adopting, stop_pytest, watch_owner
                )
                retain_reason = (
                    retain_reason or "the runner failed before pytest finished"
                )
            if root is None:
                pass
            elif keep_temp:
                note = f" (also: {retain_reason})" if retain_reason else ""
                print(f"Retained pytest evidence: {root}{note}", file=sys.stderr)
            elif retain_reason:
                print(
                    f"Retained pytest scratch {root}: {retain_reason}", file=sys.stderr
                )
            else:
                try:
                    _remove_owned(root)
                except Exception as exc:  # e.g. RecursionError on a very deep tree
                    print(
                        f"Could not remove pytest scratch {root}: "
                        f"{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
    finally:
        # Restore last, so a second interrupt cannot abort the shutdown midway.
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="retain scratch as required run evidence",
    )
    parser.add_argument(
        "pytest_args", nargs=argparse.REMAINDER, help="pytest arguments after --"
    )
    options = parser.parse_args()
    args = options.pytest_args
    if args[:1] == ["--"]:
        args = args[1:]
    if "--" in args:
        parser.error(
            "use ./ prefixes for literal test paths; a second -- hides the owned --basetemp"
        )
    try:
        configured_args = shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))
    except ValueError as exc:
        parser.error(str(exc))
    if any(
        arg == "--basetemp" or arg.startswith("--basetemp=")
        for arg in args + configured_args
    ):
        parser.error("the runner owns --basetemp; remove the fixed path")

    parent = os.environ.get("TMPDIR") or (
        "/var/tmp" if POSIX else tempfile.gettempdir()
    )
    if LINUX:
        return _in_fresh_child(
            lambda owner, started: _run_pytest(
                args, options.keep_temp, parent, owner, started
            )
        )
    return _run_pytest(args, options.keep_temp, parent, None, lambda: None)


if __name__ == "__main__":
    raise SystemExit(main())
