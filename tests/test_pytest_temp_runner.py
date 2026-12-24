"""Exercise scratch ownership using a tiny stand-in pytest subprocess."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import importlib.util
import json
import os
import select
import shlex
import shutil
import stat
import time
from pathlib import Path
import signal
import subprocess
import sys
from types import ModuleType
from typing import Any, Callable, Iterator

import pytest

from tests._timing import eventually_sync


RUNNER = Path(__file__).resolve().parents[1] / "scripts" / "pytest_temp.py"
READY_TIMEOUT = 20.0
# Hang guards, not assertions. RUN_TIMEOUT exceeds the stand-in's own deadlines.
RUN_TIMEOUT = 120.0
GONE_TIMEOUT = 60.0
LINUX = sys.platform.startswith("linux")
linux_only = pytest.mark.skipif(not LINUX, reason="Linux process supervision")


def _default_signals() -> None:
    """Give the runner default dispositions even if this session ignores some."""
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_DFL)


def _launch_options(kwargs: dict[str, Any]) -> dict[str, Any]:
    if os.name == "posix":
        kwargs.setdefault("preexec_fn", _default_signals)
    return kwargs


def _run(
    args: list[str], *, env: dict[str, str], **kwargs: Any
) -> subprocess.CompletedProcess[Any]:
    kwargs.setdefault("timeout", RUN_TIMEOUT)
    with _killed_on_failure(env):
        return subprocess.run(args, check=False, env=env, **_launch_options(kwargs))


def _popen(args: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
    return subprocess.Popen(args, **_launch_options(kwargs))


def _readline(child: subprocess.Popen[str], timeout: float = READY_TIMEOUT) -> str:
    assert child.stdout is not None
    ready, _, _ = select.select([child.stdout], [], [], timeout)
    if not ready:
        raise AssertionError("runner did not report ready in time")
    return child.stdout.readline().strip()


def _started_here(pid: int, env: dict[str, str]) -> bool:
    """Linux: whether pid carries this test's own receipt path in its environment."""
    try:
        environ = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return False
    return f"RECEIPT={env['RECEIPT']}".encode() in environ.split(b"\0")


def _kill_started(env: dict[str, str]) -> None:
    """Kill what this test started, and nothing else.

    On Linux a pidfd is opened before the process is identified, so a pid reused
    by an unrelated process is never signalled.
    """
    if sys.platform.startswith("linux"):
        for pid in [int(name) for name in os.listdir("/proc") if name.isdigit()]:
            if not _started_here(pid, env):
                continue
            try:
                pidfd = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            try:
                if _started_here(pid, env):
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                os.close(pidfd)
    elif os.name == "posix" and Path(env["RECEIPT"]).exists():
        # The stand-in leads its own process group.
        leader = json.loads(Path(env["RECEIPT"]).read_text())["pid"]
        try:
            os.killpg(leader, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


@contextmanager
def _killed_on_failure(
    env: dict[str, str], child: subprocess.Popen[str] | None = None
) -> Iterator[None]:
    """After a failure, leave neither the runner nor its stand-in pytest behind.

    A clean run signals nothing: its processes are gone and pids may be reused.
    """
    try:
        yield
    except BaseException:
        if child is not None and child.returncode is None:
            child.kill()
        _kill_started(env)
        if child is not None:
            child.communicate(timeout=30)
        raise


@pytest.fixture
def runner_env(tmp_path: Path) -> dict[str, str]:
    modules = tmp_path / "modules"
    modules.mkdir()
    (modules / "pytest.py").write_text(
        "import json, os, pathlib, signal, subprocess, sys, tempfile, time\n"
        "base = pathlib.Path([a.split('=', 1)[1] for a in sys.argv if a.startswith('--basetemp=')][-1])\n"
        "base.mkdir()\n"
        "(base / 'scratch.txt').write_text('disposable')\n"
        "record = {'base': str(base), 'tmp': os.environ['TMPDIR'],"
        " 'gettempdir': tempfile.gettempdir(), 'pid': os.getpid()}\n"
        "record['ppid'] = os.getppid()\n"
        "def save():\n"
        " receipt = pathlib.Path(os.environ['RECEIPT'])\n"
        " part = receipt.with_name('receipt.part')\n"
        " part.write_text(json.dumps(record))\n"
        " os.replace(part, receipt)\n"
        "def await_log(name):\n"
        " deadline = time.monotonic() + 30\n"
        " while not pathlib.Path(os.environ[name]).exists():\n"
        "  if time.monotonic() > deadline:\n"
        "   sys.exit(f'{name} never appeared')\n"
        "  time.sleep(0.01)\n"
        "save()\n"
        "result = int(os.environ.get('RESULT', '0'))\n"
        "handled = [s for s in (signal.SIGINT, signal.SIGTERM, getattr(signal, 'SIGHUP', None)) if s]\n"
        "for s in handled if os.environ.get('KEEP_DISPOSITION') != '1' else []:\n"
        " if os.environ.get('HANDLE') == 'ignore':\n"
        "  signal.signal(s, signal.SIG_IGN)\n"
        " elif os.environ.get('HANDLE') == 'count':\n"
        "  signal.signal(s, lambda n, _: (record.setdefault('signals', []).append(n), save()))\n"
        " elif os.environ.get('HANDLE') == '1':\n"
        "  signal.signal(s, lambda *_: sys.exit(result))\n"
        " else:\n"
        "  signal.signal(s, signal.SIG_DFL)\n"
        "if os.environ.get('DETACHED') == '1':\n"
        " d = subprocess.Popen([sys.executable, os.environ['LOGGER'], os.environ['DETACHED_LOG'], '1'],"
        " start_new_session=True)\n"
        " record['detached'] = d.pid\n"
        " save()\n"
        " await_log('DETACHED_LOG')\n"
        "if os.environ.get('GRANDCHILD') == '1':\n"
        " g = subprocess.Popen([sys.executable, os.environ['LOGGER'], os.environ['GRANDCHILD_LOG'], '2'])\n"
        " record['grandchild'] = g.pid\n"
        " save()\n"
        " await_log('GRANDCHILD_LOG')\n"
        "if os.environ.get('LOCK') == '1':\n"
        " locked = base / 'locked'\n"
        " (locked / 'inner').mkdir(parents=True)\n"
        " (locked / 'inner' / 'file').write_text('x')\n"
        " os.chmod(locked / 'inner', 0)\n"
        " os.chmod(locked, 0o500)\n"
        "if os.environ.get('SYMLINK_TARGET'):\n"
        " ro = base / 'ro'\n"
        " ro.mkdir()\n"
        " (ro / 'via').symlink_to(os.environ['SYMLINK_TARGET'])\n"
        " os.chmod(ro, 0o500)\n"
        "if os.environ.get('ORPHAN') == '1':\n"
        " a = subprocess.Popen([sys.executable, '-c', 'import subprocess, sys;"
        ' p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]);'
        " print(p.pid, flush=True)'], stdout=subprocess.PIPE, text=True)\n"
        " orphan = int(a.stdout.readline())\n"
        " a.wait()\n"
        " os.kill(orphan, signal.SIGKILL)\n"
        " deadline = time.monotonic() + 3\n"
        " gone = False\n"
        " while time.monotonic() < deadline and not gone:\n"
        "  try:\n"
        "   os.kill(orphan, 0)\n"
        "   time.sleep(0.01)\n"
        "  except ProcessLookupError:\n"
        "   gone = True\n"
        " record['orphan_gone'] = gone\n"
        "if os.environ.get('NOSEARCH') == '1':\n"
        " vault = base / 'vault'\n"
        " (vault / 'sub').mkdir(parents=True)\n"
        " (vault / 'sub' / 'file').write_text('x')\n"
        " os.chmod(vault, 0o600)\n"
        "if os.environ.get('DEEP'):\n"
        " d = base\n"
        " for _ in range(int(os.environ['DEEP'])):\n"
        "  d = d / 'd'\n"
        "  os.mkdir(d)\n"
        "if os.environ.get('LOCK_PARENT') == '1':\n"
        " os.chmod(pathlib.Path(os.environ['TMPDIR']).parent.parent, 0o500)\n"
        "save()\n"
        "if os.environ.get('WAIT') == '1':\n"
        " print('ready', flush=True)\n"
        " time.sleep(float(os.environ.get('WAIT_SECONDS', '60')))\n"
        "sys.exit(result)\n"
    )
    (modules / "logger.py").write_text(
        # Notes whether the scratch exists. It leaves only on its argv[2]-th TERM
        # after pytest is gone, so a runner that removes the scratch before its
        # last TERM is seen doing it; the forwarded TERM never ends it.
        "import os, pathlib, signal, sys, time\n"
        "log, terms, parent = pathlib.Path(sys.argv[1]), int(sys.argv[2]), os.getppid()\n"
        "deadline = time.monotonic() + 60\n"
        "def note(text):\n"
        "    with log.open('a') as handle:\n"
        "        handle.write(text + '\\n')\n"
        "def scratch():\n"
        "    return 'ok' if os.path.isdir(os.environ['TMPDIR']) else 'missing'\n"
        "def on_term(*_):\n"
        "    global terms\n"
        "    note('term-' + scratch())\n"
        "    terms -= os.getppid() != parent\n"
        "    if terms <= 0:\n"
        "        os._exit(0)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "while time.monotonic() < deadline:\n"
        "    note(scratch())\n"
        "    time.sleep(0.02)\n"
    )
    parent = tmp_path / "scratch-parent"
    parent.mkdir()
    return {
        **os.environ,
        "TMPDIR": str(parent),
        "PYTHONPATH": str(modules),
        "PYTEST_ADDOPTS": "",
        "RECEIPT": str(tmp_path / "receipt.json"),
        "LOGGER": str(modules / "logger.py"),
    }


@pytest.mark.parametrize("result", [0, 3])
def test_success_and_failure_remove_only_owned_scratch(
    runner_env: dict[str, str], result: int
) -> None:
    parent = Path(runner_env["TMPDIR"])
    sentinel = parent / "another-run"
    sentinel.mkdir()
    runner_env["RESULT"] = str(result)
    completed = _run(
        [sys.executable, str(RUNNER), "--", "-q"], env=runner_env, capture_output=True
    )
    assert completed.returncode == result
    record = json.loads(Path(runner_env["RECEIPT"]).read_text())
    # tmp_path must sit under tempfile.gettempdir(): pmcp's project-root walk
    # stops there, so it cannot climb into the shared parent directory.
    base, tmp = Path(record["base"]), Path(record["tmp"])
    assert base.parent == tmp
    assert base.is_relative_to(Path(record["gettempdir"]))
    assert not tmp.parent.exists()
    assert list(parent.iterdir()) == [sentinel]


def test_keep_evidence_is_explicit_and_each_run_is_unique(
    runner_env: dict[str, str],
) -> None:
    roots = []
    for _ in range(2):
        result = _run(
            [sys.executable, str(RUNNER), "--keep-temp", "--", "-q"],
            env=runner_env,
            capture_output=True,
        )
        assert result.returncode == 0
        base = Path(json.loads(Path(runner_env["RECEIPT"]).read_text())["base"])
        root = base.parent.parent
        assert (base / "scratch.txt").read_text() == "disposable"
        assert str(root).encode() in result.stderr
        if os.name == "posix":
            assert root.stat().st_mode & 0o777 == 0o700
        roots.append(root)
    assert roots[0] != roots[1]


@pytest.mark.parametrize("in_environment", [False, True])
def test_fixed_basetemp_rejected_before_creation(
    runner_env: dict[str, str], in_environment: bool
) -> None:
    fixed = str(Path(runner_env["TMPDIR"]) / "must-not-be-created")
    args = [] if in_environment else [f"--basetemp={fixed}"]
    if in_environment:
        runner_env["PYTEST_ADDOPTS"] = f"--basetemp={fixed}"
    result = _run(
        [sys.executable, str(RUNNER), "--", *args], env=runner_env, capture_output=True
    )
    assert result.returncode == 2
    assert not list(Path(runner_env["TMPDIR"]).iterdir())


def _start_waiting(runner_env: dict[str, str]) -> subprocess.Popen[str]:
    runner_env["WAIT"] = "1"
    child = _popen(
        [sys.executable, str(RUNNER), "--", "-q"],
        env=runner_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    with _killed_on_failure(runner_env, child):
        assert _readline(child) == "ready"
    return child


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


POSIX_SIGNALS = (
    [signal.SIGINT, signal.SIGTERM, signal.SIGHUP] if os.name == "posix" else []
)


@pytest.mark.skipif(os.name != "posix", reason="POSIX signal forwarding")
@pytest.mark.parametrize("signum", POSIX_SIGNALS)
def test_interruption_waits_for_pytest_then_cleans(
    runner_env: dict[str, str], signum: int
) -> None:
    child = _start_waiting(runner_env)
    with _killed_on_failure(runner_env, child):
        child.send_signal(signum)
        child.communicate(timeout=RUN_TIMEOUT)
        # The stand-in keeps the default disposition, so it dies by the signal.
        assert child.returncode == 128 + signum
        assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX signal forwarding")
@pytest.mark.parametrize("signum", POSIX_SIGNALS)
def test_interrupted_pytest_exit_status_is_preserved(
    runner_env: dict[str, str], signum: int
) -> None:
    runner_env["HANDLE"] = "1"
    runner_env["RESULT"] = "3"
    child = _start_waiting(runner_env)
    with _killed_on_failure(runner_env, child):
        child.send_signal(signum)
        child.communicate(timeout=RUN_TIMEOUT)
        assert child.returncode == 3
        assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
@pytest.mark.parametrize("interrupt", [False, True])
def test_group_members_stop_before_scratch_is_removed(
    runner_env: dict[str, str], interrupt: bool
) -> None:
    log = Path(runner_env["RECEIPT"]).with_name("grandchild.log")
    runner_env.update({"GRANDCHILD": "1", "GRANDCHILD_LOG": str(log), "RESULT": "4"})
    if interrupt:
        runner_env["HANDLE"] = "1"
        child = _start_waiting(runner_env)
    else:
        child = _popen(
            [sys.executable, str(RUNNER), "--", "-q"],
            env=runner_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    with _killed_on_failure(runner_env, child):
        if interrupt:
            child.send_signal(signal.SIGTERM)
        child.communicate(timeout=RUN_TIMEOUT)
        grandchild = json.loads(Path(runner_env["RECEIPT"]).read_text())["grandchild"]
        assert child.returncode == 4
        assert not _pid_alive(grandchild)
        # Ordering oracle: its SIGTERM handler saw the scratch still present.
        text = log.read_text()
        assert "term-ok" in text
        assert "missing" not in text
        assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux subreaper")
def test_detached_descendant_stops_before_scratch_is_removed(
    runner_env: dict[str, str], tmp_path: Path
) -> None:
    log = tmp_path / "detached.log"
    runner_env.update({"DETACHED": "1", "DETACHED_LOG": str(log), "RESULT": "3"})
    child = _popen(
        [sys.executable, str(RUNNER), "--", "-q"],
        env=runner_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    with _killed_on_failure(runner_env, child):
        child.communicate(timeout=RUN_TIMEOUT)
        detached = json.loads(Path(runner_env["RECEIPT"]).read_text())["detached"]
        assert child.returncode == 3
        # The runner adopted and stopped it before removing scratch.
        assert not _pid_alive(detached)
        text = log.read_text()
        assert "term-ok" in text
        assert "missing" not in text
        assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="POSIX permissions, non-root"
)
@pytest.mark.parametrize("result", [0, 3])
def test_locked_scratch_is_removed_without_changing_status(
    runner_env: dict[str, str], result: int
) -> None:
    runner_env["LOCK"] = "1"
    runner_env["RESULT"] = str(result)
    completed = _run(
        [sys.executable, str(RUNNER), "--", "-q"], env=runner_env, capture_output=True
    )
    assert completed.returncode == result, completed.stderr
    assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="POSIX permissions, non-root"
)
def test_symlink_in_read_only_dir_is_removed_not_followed(
    runner_env: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "outside.txt"
    target.write_text("keep")
    target.chmod(0o600)
    runner_env["SYMLINK_TARGET"] = str(target)
    runner_env["RESULT"] = "3"
    completed = _run(
        [sys.executable, str(RUNNER), "--", "-q"], env=runner_env, capture_output=True
    )
    assert completed.returncode == 3, completed.stderr
    assert not list(Path(runner_env["TMPDIR"]).iterdir())
    assert target.read_text() == "keep"
    assert target.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="POSIX permissions, non-root"
)
def test_directory_without_search_permission_is_removed(
    runner_env: dict[str, str],
) -> None:
    runner_env.update({"NOSEARCH": "1", "RESULT": "3"})
    completed = _run(
        [sys.executable, str(RUNNER), "--", "-q"], env=runner_env, capture_output=True
    )
    assert completed.returncode == 3, completed.stderr
    assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="path length limits")
def test_very_deep_scratch_keeps_status_without_traceback(
    runner_env: dict[str, str],
) -> None:
    runner_env.update({"DEEP": "1100", "RESULT": "3"})
    try:
        completed = _run(
            [sys.executable, str(RUNNER), "--", "-q"],
            env=runner_env,
            capture_output=True,
            text=True,
        )
        assert completed.returncode == 3
        assert "Traceback" not in completed.stderr
        leftovers = list(Path(runner_env["TMPDIR"]).iterdir())
        # Removed, or retained with a notice naming it (3.10's recursive rmtree).
        assert not leftovers or (
            f"Could not remove pytest scratch {leftovers[0]}" in completed.stderr
        )
    finally:
        # Never leave a tree that recursive cleanup in later sessions cannot remove.
        for leftover in list(Path(runner_env["TMPDIR"]).iterdir()):
            _deep_remove(leftover)


def _deep_remove(path: Path) -> None:
    """Remove a tree too deep for recursive helpers on older Pythons."""
    stack = [str(path)]
    while stack:
        current = stack[-1]
        with os.scandir(current) as entries:
            subdirs = []
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append(entry.path)
                else:
                    os.unlink(entry.path)
        if subdirs:
            stack.extend(subdirs)
        else:
            os.rmdir(stack.pop())


@pytest.mark.skipif(os.name != "posix", reason="POSIX nohup semantics")
def test_inherited_sighup_ignore_is_kept(runner_env: dict[str, str]) -> None:
    runner_env.update({"KEEP_DISPOSITION": "1", "WAIT_SECONDS": "1"})
    runner_env["WAIT"] = "1"

    def ignore_hangup() -> None:
        _default_signals()
        signal.signal(signal.SIGHUP, signal.SIG_IGN)

    child = _popen(
        [sys.executable, str(RUNNER), "--", "-q"],
        env=runner_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        preexec_fn=ignore_hangup,
    )
    with _killed_on_failure(runner_env, child):
        assert _readline(child) == "ready"
        child.send_signal(signal.SIGHUP)
        child.communicate(timeout=RUN_TIMEOUT)
        assert child.returncode == 0
        assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="POSIX permissions, non-root"
)
def test_cleanup_failure_keeps_status_and_names_retained_path(
    runner_env: dict[str, str],
) -> None:
    parent = Path(runner_env["TMPDIR"])
    runner_env["LOCK_PARENT"] = "1"
    runner_env["RESULT"] = "3"
    try:
        completed = _run(
            [sys.executable, str(RUNNER), "--", "-q"],
            env=runner_env,
            capture_output=True,
            text=True,
        )
        # The parent is not owned by the run, so it is never chmodded back.
        assert parent.stat().st_mode & 0o777 == 0o500
    finally:
        parent.chmod(0o700)
    (root,) = parent.iterdir()
    assert completed.returncode == 3
    assert f"Could not remove pytest scratch {root}" in completed.stderr
    assert "Traceback" not in completed.stderr


def test_second_separator_cannot_hide_owned_basetemp(
    runner_env: dict[str, str],
) -> None:
    result = _run(
        [sys.executable, str(RUNNER), "--", "--", "-q"],
        env=runner_env,
        capture_output=True,
    )
    assert result.returncode == 2
    assert not list(Path(runner_env["TMPDIR"]).iterdir())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux subreaper")
def test_adopted_orphan_is_reaped_while_pytest_runs(
    runner_env: dict[str, str],
) -> None:
    """A killed orphan must not linger as a zombie that still looks alive."""
    runner_env["ORPHAN"] = "1"
    completed = _run(
        [sys.executable, str(RUNNER), "--", "-q"], env=runner_env, capture_output=True
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(Path(runner_env["RECEIPT"]).read_text())["orphan_gone"] is True


def _run_patched(
    runner_env: dict[str, str], patch: str
) -> subprocess.CompletedProcess[str]:
    """Run the runner's main() with one module global replaced."""
    code = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('pytest_temp', {str(RUNNER)!r})\n"
        "m = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(m)\n"
        f"{patch}\n"
        f"sys.argv = [{str(RUNNER)!r}, '--', '-q']\n"
        "sys.exit(m.main())\n"
    )
    return _run(
        [sys.executable, "-c", code], env=runner_env, capture_output=True, text=True
    )


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux subreaper")
def test_failed_subreaper_retains_scratch_and_keeps_status(
    runner_env: dict[str, str],
) -> None:
    runner_env["RESULT"] = "3"
    completed = _run_patched(runner_env, "m._become_subreaper = lambda: False")
    (root,) = Path(runner_env["TMPDIR"]).iterdir()
    assert completed.returncode == 3
    assert "could not become a child subreaper" in completed.stderr
    assert f"Retained pytest scratch {root}" in completed.stderr
    assert "Traceback" not in completed.stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc drain")
def test_drain_failure_retains_scratch_and_keeps_status(
    runner_env: dict[str, str],
) -> None:
    runner_env["RESULT"] = "3"
    completed = _run_patched(
        runner_env,
        "def broken(*_):\n"
        "    raise PermissionError('synthetic /proc denial')\n"
        "m._drain_adopted = broken",
    )
    (root,) = Path(runner_env["TMPDIR"]).iterdir()
    assert completed.returncode == 3
    assert f"Retained pytest scratch {root}" in completed.stderr
    assert "synthetic /proc denial" in completed.stderr
    assert "Traceback" not in completed.stderr


@pytest.mark.skipif(os.name != "posix", reason="POSIX SIGCHLD semantics")
@pytest.mark.parametrize("result", [0, 3])
def test_inherited_sigchld_ignore_keeps_pytest_status(
    runner_env: dict[str, str], result: int
) -> None:
    """With SIGCHLD ignored the kernel discards statuses; a failure must not pass."""
    runner_env["RESULT"] = str(result)

    def ignore_sigchld() -> None:
        _default_signals()
        signal.signal(signal.SIGCHLD, signal.SIG_IGN)

    completed = _run(
        [sys.executable, str(RUNNER), "--", "-q"],
        env=runner_env,
        capture_output=True,
        preexec_fn=ignore_sigchld,
    )
    assert completed.returncode == result, completed.stderr
    assert not list(Path(runner_env["TMPDIR"]).iterdir())


BASH = shutil.which("bash")


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or BASH is None, reason="Linux + bash"
)
def test_exec_keeps_callers_background_jobs(
    runner_env: dict[str, str], tmp_path: Path
) -> None:
    """A shell that execs the runner hands it its background jobs; never touch them."""
    bgpid = tmp_path / "bg.pid"
    runner_env["RESULT"] = "3"
    script = (
        # Redirect the job's output so it does not hold the captured pipes open.
        f"sleep 300 >/dev/null 2>&1 & echo $! > {shlex.quote(str(bgpid))}; "
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(RUNNER))} -- -q"
    )
    assert BASH is not None  # skipif, restated for mypy
    try:
        completed = _run(
            [BASH, "-c", script], env=runner_env, capture_output=True, text=True
        )
        pid = int(bgpid.read_text())
        assert completed.returncode == 3, completed.stderr
        assert _started_here(pid, runner_env), "the caller's background job was killed"
        # Supervision was complete despite the job, so the scratch is gone.
        assert "etained" not in completed.stderr
        assert not list(Path(runner_env["TMPDIR"]).iterdir())
    finally:
        _kill_started(runner_env)  # the job outlives a clean run by design


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or BASH is None, reason="Linux + bash"
)
def test_exec_with_tee_keeps_status_and_evidence_line(
    runner_env: dict[str, str], tmp_path: Path
) -> None:
    log = tmp_path / "run.log"
    runner_env["RESULT"] = "3"
    script = (
        f"exec > >(tee {shlex.quote(str(log))}) 2>&1; "
        f"exec {shlex.quote(sys.executable)} {shlex.quote(str(RUNNER))} --keep-temp -- -q"
    )
    assert BASH is not None  # skipif, restated for mypy
    completed = _run(
        [BASH, "-c", script], env=runner_env, capture_output=True, text=True
    )
    assert completed.returncode == 3
    deadline = time.monotonic() + 10
    while "Retained pytest evidence" not in (log.read_text() if log.exists() else ""):
        assert time.monotonic() < deadline, "evidence line never reached the tee log"
        time.sleep(0.05)


@linux_only
def test_child_hidden_from_proc_is_neither_adopted_nor_waited_for(
    runner_env: dict[str, str],
) -> None:
    """hidepid can hide a caller's job, for example one running under sudo."""
    runner_env["RESULT"] = "3"
    try:
        completed = _run_patched(
            runner_env,
            "import subprocess\n"
            "job = subprocess.Popen(['sleep', '300'], stdout=subprocess.DEVNULL,"
            " stderr=subprocess.DEVNULL)\n"
            "print(job.pid, flush=True)\n"
            "m._live = lambda _predicate: []\n"
            "assert m._has_children(), 'missed a child that /proc does not show'",
        )
        assert completed.returncode == 3, completed.stderr
        job = int(completed.stdout.split()[0])
        assert _started_here(job, runner_env), "the caller's job was killed"
        assert "etained" not in completed.stderr
        assert not list(Path(runner_env["TMPDIR"]).iterdir())
    finally:
        _kill_started(runner_env)  # the job outlives a clean run by design


def _await_exit(pid: int, kill: Callable[[], None], message: str) -> None:
    """Call kill(), then wait until pid, alive until now, has exited.

    A pidfd is readable once its process exits, even if nothing reaps it.
    """
    if not sys.platform.startswith("linux"):
        raise AssertionError("pidfds are Linux-only")
    pidfd = os.pidfd_open(pid)
    try:
        kill()
        eventually_sync(
            lambda: select.select([pidfd], [], [], 0)[0],
            timeout=GONE_TIMEOUT,
            interval=0.05,
            message=message,
        )
    finally:
        os.close(pidfd)


@linux_only
@pytest.mark.parametrize("handle", ["", "ignore"])
def test_killed_runner_still_stops_pytest_and_cleans(
    runner_env: dict[str, str], handle: str
) -> None:
    """SIGKILL of the runner ends pytest, even one that ignores SIGTERM."""
    log = Path(runner_env["RECEIPT"]).with_name("grandchild.log")
    runner_env.update(
        {
            "HANDLE": handle,
            "WAIT_SECONDS": "600",
            "GRANDCHILD": "1",
            "GRANDCHILD_LOG": str(log),
        }
    )
    child = _start_waiting(runner_env)
    with _killed_on_failure(runner_env, child):
        record = json.loads(Path(runner_env["RECEIPT"]).read_text())
        _await_exit(record["pid"], child.kill, "pytest outlived its killed runner")
        eventually_sync(
            lambda: not list(Path(runner_env["TMPDIR"]).iterdir()),
            timeout=GONE_TIMEOUT,
            interval=0.05,
            message="scratch outlived the killed runner",
        )
        assert not _started_here(record["grandchild"], runner_env)
        assert "missing" not in log.read_text()
        child.communicate(timeout=RUN_TIMEOUT)


@linux_only
def test_pytest_dies_when_its_supervisor_is_killed(runner_env: dict[str, str]) -> None:
    """Nothing is left to escalate then, so the kernel must end pytest."""
    runner_env.update({"HANDLE": "ignore", "WAIT_SECONDS": "600"})
    child = _start_waiting(runner_env)
    with _killed_on_failure(runner_env, child):
        record = json.loads(Path(runner_env["RECEIPT"]).read_text())
        assert _started_here(record["ppid"], runner_env)
        _await_exit(
            record["pid"],
            # Its pid cannot be reused: pytest, still waiting, is its child.
            lambda: os.kill(record["ppid"], signal.SIGKILL),
            "pytest outlived its killed supervisor",
        )
        _, stderr = child.communicate(timeout=RUN_TIMEOUT)
        assert child.returncode == 128 + signal.SIGKILL
        (root,) = Path(runner_env["TMPDIR"]).iterdir()
        assert f"pytest scratch: {root}" in stderr
        assert "the supervisor was killed by signal 9" in stderr


@pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")
def test_signal_to_callers_process_group_reaches_pytest_once(
    runner_env: dict[str, str],
) -> None:
    """Ctrl-C signals the whole foreground group; pytest must see one interrupt.

    A control: it passed before the runner had a supervisor, and must still.
    """
    runner_env.update({"HANDLE": "count", "WAIT": "1", "WAIT_SECONDS": "2"})
    child = _popen(
        [sys.executable, str(RUNNER), "--", "-q"],
        env=runner_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    with _killed_on_failure(runner_env, child):
        assert _readline(child) == "ready"
        os.killpg(child.pid, signal.SIGINT)
        child.communicate(timeout=RUN_TIMEOUT)
        assert child.returncode == 0
        record = json.loads(Path(runner_env["RECEIPT"]).read_text())
        assert record["signals"] == [signal.SIGINT]


@pytest.fixture
def windows_removal(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The runner as on Windows, where a read-only entry refuses deletion."""
    spec = importlib.util.spec_from_file_location("pytest_temp_windows", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "POSIX", False)
    unlink = os.unlink

    def windows_unlink(path: Any, *, dir_fd: int | None = None) -> None:
        mode = os.stat(path, dir_fd=dir_fd, follow_symlinks=False).st_mode
        if not stat.S_ISLNK(mode) and not mode & stat.S_IWRITE:
            raise PermissionError(errno.EACCES, "Access is denied", path)
        unlink(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "unlink", windows_unlink)
    return module


@pytest.mark.skipif(os.name != "posix", reason="stubs Windows deletion on POSIX")
def test_read_only_file_is_removed_on_windows(
    windows_removal: ModuleType, tmp_path: Path
) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    (root / "objects").mkdir(parents=True)
    (root / "objects" / "pack").write_text("x")
    (root / "objects" / "pack").chmod(0o444)
    outside.write_text("keep")
    outside.chmod(0o444)
    (root / "link").symlink_to(outside)
    windows_removal._remove_owned(root)
    assert not root.exists()
    assert outside.read_text() == "keep"
    assert stat.S_IMODE(outside.stat().st_mode) == 0o444


@pytest.mark.skipif(os.name != "posix", reason="stubs Windows deletion on POSIX")
def test_read_only_hard_link_is_not_made_writable_on_windows(
    windows_removal: ModuleType, tmp_path: Path
) -> None:
    """The attribute is shared with every other name of the file."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    outside.write_text("keep")
    outside.chmod(0o444)
    os.link(outside, root / "linked")
    with pytest.raises(PermissionError, match="other hard links"):
        windows_removal._remove_owned(root)
    assert stat.S_IMODE(outside.stat().st_mode) == 0o444
