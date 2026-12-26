# Verification commands for new plans

Use this section when writing a new implementation/review plan. Historical plans
are evidence, not templates for fixed scratch directories. Follow `AGENTS.md` and
`CONTRIBUTING.md`; do not generate persistent `--basetemp` commands.

Record the checkout/head, machine, prepared interpreter/dependency limits, exact
selectors and one declared run sequence. Run heavy validation on `ai`. Preserve
the existing HOME/config isolation requirements before Python imports or pytest
collection. Do not silently retry a failed validation.

```bash
# Prepared environment; no fixed --basetemp. Each invocation owns unique scratch.
uv run --locked python scripts/pytest_temp.py -- tests/test_policy.py -q

# Put required evidence OUTSIDE scratch, in an owned durable directory.
# Set this to the plan's actual evidence directory before executing.
test_evidence_dir=/path/to/owned/run-evidence
mkdir -p "$test_evidence_dir"
uv run --locked python scripts/pytest_temp.py -- tests/test_policy.py -q \
  --junitxml="$test_evidence_dir/junit.xml" \
  >"$test_evidence_dir/pytest.log" 2>&1
```

The runner removes scratch after passing or failing tests, and after interrupt,
termination or hangup, once pytest exits. On POSIX it forwards those signals to
pytest's whole process group. Before deleting anything it stops every process
pytest left behind:

- Linux: the runner starts a supervisor process, in its own session, and only
  forwards signals to it. The supervisor is a child subreaper, so every orphaned
  descendant of pytest (including ones that started their own session) is
  adopted, reaped as soon as it exits, and stopped after pytest exits. Scratch is
  removed only once the kernel reports no remaining children. If the subreaper
  cannot be enabled, or that cannot be confirmed, scratch is retained and the
  reason is printed. Children the runner already had (a shell that `exec`s it
  hands over its background jobs or a `>(tee ...)` helper) are not the
  supervisor's, so they are never touched and do not prevent the cleanup.
- macOS: only pytest's process group is covered (TERM, then KILL, on CPython
  3.13+; before 3.13 the group is only checked after pytest exits and scratch is
  retained if it still exists); descendants that started their own session are
  not tracked.
- Windows: only pytest itself is stopped. Read-only files in scratch are made
  writable to remove them, except one that has other hard links: the attribute is
  shared with them, so the scratch is retained. This is tested only with a stub,
  not on a Windows host.

SIGKILL of the runner:

- Linux: the supervisor notices, sends pytest SIGTERM and, 5 seconds later,
  SIGKILL, then stops what is left and removes the scratch as usual. If the
  supervisor is killed too, the kernel kills pytest at once, but other processes
  pytest started may keep running and the scratch is retained.
- macOS and Windows: pytest keeps running and the scratch is retained.

To look for a run that was left behind, use `pgrep -af '<printed scratch root>'`.
It finds pytest itself, whose arguments name the scratch, but not every process
pytest started.

A signal the caller already ignores (for example SIGHUP under `nohup`) stays
ignored. The runner returns pytest's exit status. If scratch is retained or
cannot be removed, the runner names the path on stderr and still returns pytest's
status. If its Linux supervisor is killed, it returns 128 plus the signal number
instead, and only the `pytest scratch:` line printed at the start names the path.
Never pipe through `tee` without preserving the test exit status.

If raw scratch must be reviewed, explicitly opt in before the declared run:

```bash
uv run --locked python scripts/pytest_temp.py --keep-temp -- tests/test_policy.py -q
```

In that case the completion receipt must name the retained path printed by the
runner, evidence purpose, owner and retention deadline. Archive the needed files
and then remove only that owned path when no running/open thread or PR needs it.
Do not retain whole virtualenvs or repeat a full suite just to collect evidence
that the plan could have exported on the first run. A host crash, or a SIGKILL
that the cases above do not clean up after, requires an explicit later
liveness/ownership check; there is no unconditional global sweep.
