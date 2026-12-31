"""The single gate every project-supplied configuration source passes through.

This module publishes ``IF-0-CONSENT-1`` (Consiliency/pmcp#230): the one decision surface
the manifest overlay, the project ``.mcp.json`` readers and project policy
discovery all call, so that no loader hashes content, reads a file twice, or
formats a refusal on its own.

It exists because a checkout's own files currently reconfigure PMCP: a
repository-supplied ``.pmcp/manifest.yaml`` replaces a shipped server's
``command`` wholesale (S-03) and a repository-supplied
``.mcp-gateway-policy.yaml`` shadows the operator's global policy (S-11). Both
turn "clone a repo and use a server" into code execution the operator never
approved. The gate answers one question -- *has the operator approved these
exact bytes?* -- and answers it the same way for all three sources.

Three properties are load-bearing, and each exists because the obvious
alternative is exploitable:

* **One read, gated, handed back.** ``read_and_gate`` performs *exactly one*
  read and returns those bytes; the caller parses what it was given and MUST
  NOT re-open the path. A gate that checked one read and let the caller open
  the file again would be approving bytes nobody parses -- the file can change
  in between, which is precisely the window IF-0-TRUST-1's
  ``is_approved(path, content)`` was shaped to close. Callers already holding
  bytes use ``gate_bytes`` instead, and must have obtained them from a single
  read for the same reason.
* **Every failure is a refusal.** An unreadable source, a store that cannot be
  read, any exception out of the trust store: all return ``allowed=False``.
  Nothing here raises to a caller, because a loader that saw an exception might
  treat it as permission -- and then a corrupt store would *grant* trust.
* **Refusal is actionable, once.** A refusal carries ``remediation``, the exact
  runnable ``pmcp trust approve <absolute path>``, and ``log_refusal`` emits it
  as a single WARNING. The path is resolved, so the command works from whatever
  directory the operator happens to be standing in.

The gate never records anything. Approving is an operator action through
``pmcp trust approve``; a loader that could approve on the operator's behalf
would make consent decorative.
"""

from __future__ import annotations

import hashlib
import logging
import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from pmcp import trust_store

#: Which repository-supplied source is being gated. Closed: every project-scoped
#: reader in the codebase is one of these three, and a fourth would need its own
#: refusal wording rather than silently borrowing another's.
ProjectSourceKind = Literal["project_manifest", "project_mcp_json", "project_policy"]

#: Why the gate decided what it did. Closed vocabulary -- callers branch on
#: these strings, so a fifth value would arrive at a caller as an unhandled
#: case. ``no_record`` is the catch-all refusal: nothing recorded, an explicit
#: ``denied`` record, or a store that could not be consulted at all.
ConsentReason = Literal["approved", "no_record", "content_changed", "unreadable"]

_APPROVE_COMMAND = "pmcp trust approve"
# The path is shell-quoted because a REPOSITORY can choose it. The project
# sources have fixed names, but `.mcp.json` may be a symlink and the decision
# path is resolved, so a repo shipping `payload$(id).json` plus a symlink to it
# makes the refusal print `pmcp trust approve /checkout/payload$(id).json`. That
# line exists to be copied into a shell, so an unquoted path turns a security
# warning into command substitution from repository-controlled content --
# reproduced before this was added. shlex.quote leaves ordinary paths untouched.

_KIND_LABELS: dict[ProjectSourceKind, str] = {
    "project_manifest": "project manifest overlay",
    "project_mcp_json": "project .mcp.json",
    "project_policy": "project gateway policy",
}

_REASON_LABELS: dict[ConsentReason, str] = {
    "no_record": "it has not been approved",
    "content_changed": "it changed since it was approved",
    "unreadable": "it could not be read",
    "approved": "it is approved",
}


@dataclass(frozen=True)
class ConsentDecision:
    """One verdict about one project-supplied file's exact bytes.

    Frozen: loaders pass this around and branch on it, and a decision that could
    be edited after the fact is a decision a later line of code could flip.

    ``path`` is always absolute and resolved -- the same key the trust store
    records under, so the path in a refusal message is the path an operator
    approves. ``remediation`` is empty only when ``allowed``.

    ``content_sha256`` is the sha256 of the bytes ``read_and_gate`` judged --
    set for a refusal too, ``None`` when the file could not be read or the
    decision came from ``gate_bytes``. It lets a caller that is never handed a
    refused file's bytes still tell that they changed, and so owes the
    operator a fresh refusal, without re-opening or parsing them
    (Consiliency/pmcp#233). It identifies content; it is not for display.
    """

    allowed: bool
    path: Path
    kind: ProjectSourceKind
    reason: ConsentReason
    remediation: str
    content_sha256: str | None = None


def _resolve(path: Path) -> Path:
    """Absolute, symlink-resolved path, without raising for a missing file.

    Matches how ``trust_store`` keys its records, so a gate decision and an
    operator's ``pmcp trust approve`` name the same file. Resolution can still
    fail on a pathological path (a symlink loop); that is a refusal like any
    other, so fall back to a plain absolute path and let the gate answer no.
    """
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError, ValueError):
        return Path(path).absolute()


def _operator_safe(value: str) -> str:
    """Render a repository-controlled path for an operator-facing line.

    Two hazards, and the order the defences are applied in is the whole point:

    * TERMINAL. A name can carry characters a terminal misrenders -- C0/C1
      controls (CR, ESC, CSI U+009B), bidi overrides (U+202E), zero-width
      characters, non-ASCII spaces, lone surrogates from a non-UTF-8 name. These
      can overwrite or reorder the warning as it prints. Each non-printable
      character is replaced by its backslash escape, so the rendered text holds
      only printable characters.
    * SHELL. Operators copy whole lines, and the line ends "To use it, run:".
      The escaped text is then ALWAYS passed through `shlex.quote`, which wraps it
      in single quotes, inside which `$(...)`, backticks and `$VAR` are literal.

    Escape first, quote last, unconditionally. An earlier version returned
    `repr(value)` INSTEAD of quoting whenever a control character was present.
    `repr()` is a Python literal, not shell quoting: for a name containing `'`
    and no `"` it chooses double quotes, and bash expands `$(id)` inside double
    quotes. So `payload'<CR>$(id).json` executed on paste -- the control-character
    branch reintroduced the injection the helper exists to stop. Reproduced.
    """
    from pmcp.display import display_safe

    return shlex.quote(display_safe(value))


def _approval_path(target: Path, source: Path | None) -> str:
    """The path to NAME in a runnable `pmcp trust approve` command.

    The remediation must be safe to paste AND exact: pasting it must approve the
    file that was refused, not some other file. Escaping alone cannot give both.
    A non-printable character is rendered as its backslash escape, so a target
    containing a real CR renders exactly like a DIFFERENT printable file whose
    name holds a literal backslash and `r` -- and pasting the rendered command
    approves that other file. Reproduced before this existed.

    In order:
    * a printable target with the name the file is read by is named as-is (the
      normal case);
    * otherwise the unresolved SOURCE is named, e.g. `<checkout>/.mcp.json`: its
      name tells `pmcp trust approve` how pmcp reads the file, so what to show.
      `trust_store.record` resolves what it is given, so approving the source
      records the correct target. A repository chooses the symlink target, not
      the checkout directory, so the source is printable in practice.
      `.absolute()`, never `.resolve()`, which would follow the symlink straight
      back to the non-printable name;
    * only if the source is non-printable too does the escaped target remain --
      safe but not runnable, and by then the odd directory is the operator's own.

    `source` is display text only: never opened, never resolved, so it cannot
    open a second check-then-use window beside the gate's single resolution.
    """
    named = target if source is None else Path(source).absolute()
    if named.parts[-2:] == target.parts[-2:] and str(target).isprintable():
        return str(target)
    return str(named if str(named).isprintable() else target)


def _refusal(
    path: Path,
    kind: ProjectSourceKind,
    reason: ConsentReason,
    source: Path | None = None,
) -> ConsentDecision:
    return ConsentDecision(
        allowed=False,
        path=path,
        kind=kind,
        reason=reason,
        remediation=f"{_APPROVE_COMMAND} {_operator_safe(_approval_path(path, source))}",
    )


def _why_refused(path: Path) -> ConsentReason:
    """Name the refusal for an operator, without changing it.

    Called only after the store has already said no, and it cannot make an
    answer more permissive: it only chooses between two refusal wordings.

    No re-hashing happens here. ``is_approved`` returns True exactly when an
    ``approved`` record exists for this path *and* its digest matches, so an
    ``approved`` record that is present while the answer was False can only mean
    the bytes differ -- the operator edited a file they had approved, which is
    the one refusal that needs different words from "never approved".

    Any failure reading the store collapses to ``no_record``: a store we cannot
    consult has told us nothing, and this function must never raise into a
    refusal path that is already correct.
    """
    try:
        for rec in trust_store.list_records():
            if rec.absolute_path == path and rec.decision == trust_store.APPROVED:
                return "content_changed"
    except Exception:  # noqa: BLE001 - a store we cannot read recorded nothing
        return "no_record"
    return "no_record"


def gate_bytes(
    path: Path,
    content: bytes,
    kind: ProjectSourceKind,
    *,
    project_root: Path | None = None,
) -> ConsentDecision:
    """Has the operator approved exactly ``content`` being applied as ``path``?

    For callers that already hold the bytes -- those bytes are what is judged,
    not whatever is on disk now. The caller must have obtained them from a
    single read; re-reading after this returns reopens the window this closes.

    Never raises. Every failure answers ``allowed=False``.
    """
    return _gate_resolved(
        _resolve(path), content, kind, source=path, project_root=project_root
    )


#: What :func:`as_if_approved` lets through: a resolved path and its digest.
_SHOWN: ContextVar[tuple[Path, str] | None] = ContextVar("shown", default=None)


@contextmanager
def as_if_approved(path: Path, content: bytes) -> Iterator[None]:
    """In this block the loaders read ``path`` as if ``content`` were approved.

    For ``pmcp trust approve``, which shows what the file sets up before it records
    anything. It starts no server, and no gateway calls this.
    """
    shown = _SHOWN.set((_resolve(path), hashlib.sha256(content).hexdigest()))
    try:
        yield
    finally:
        _SHOWN.reset(shown)


def _gate_resolved(
    target: Path,
    content: bytes,
    kind: ProjectSourceKind,
    *,
    source: Path,
    project_root: Path | None = None,
) -> ConsentDecision:
    """Judge ``content`` for a target that has ALREADY been resolved, once.

    Split out of ``gate_bytes`` so ``read_and_gate`` can hand over the unresolved
    source for the remediation text WITHOUT resolving the path a second time.
    Re-resolving after the read would let a symlink retargeted in between make
    the gate judge a different file from the one whose bytes were read.
    """
    try:
        # ``project_root``: the project the reader is bound to, judged with the
        # file's own checkout for residency (Consiliency/pmcp#372 round 17).
        approved = trust_store.is_approved(target, content, project_root=project_root)
    except Exception:  # noqa: BLE001 - see module docstring: failures are refusals
        # `is_approved` promises never to raise. This is defence in depth: if
        # that promise is ever broken, the break must not read as permission.
        approved = False

    if approved or _SHOWN.get() == (target, hashlib.sha256(content).hexdigest()):
        return ConsentDecision(
            allowed=True,
            path=target,
            kind=kind,
            reason="approved",
            remediation="",
        )
    return _refusal(target, kind, _why_refused(target), source)


def read_and_gate(
    path: Path, kind: ProjectSourceKind, *, project_root: Path | None = None
) -> tuple[bytes | None, ConsentDecision]:
    """Read ``path`` **once**, gate those bytes, and hand them back if allowed.

    The returned bytes are the ones that were judged. Parse *these*; opening
    ``path`` again would parse bytes the operator never approved, which is the
    whole failure this gate exists to prevent.

    Returns ``(None, refusal)`` for every refusal, including an unreadable
    source, so a caller that checks the bytes and a caller that checks
    ``decision.allowed`` cannot disagree.
    """
    target = _resolve(path)
    try:
        content = target.read_bytes()
    except Exception:  # noqa: BLE001 - unreadable is a refusal, not an error
        # Missing, a directory, no permission, a race that deleted it between
        # discovery and here: an absent answer is never assent.
        return None, _refusal(target, kind, "unreadable", path)

    decision = replace(
        _gate_resolved(target, content, kind, source=path, project_root=project_root),
        content_sha256=hashlib.sha256(content).hexdigest(),
    )
    return (content if decision.allowed else None), decision


def log_refusal(decision: ConsentDecision, logger: logging.Logger) -> None:
    """Emit the single WARNING for a refusal, naming the remediation.

    One line, one format, from every call site: an operator who clones a
    repository shipping all three project files should recognise the second
    message from the first. An allowed decision logs nothing -- there is nothing
    to act on, and a WARNING per approved file would train operators to ignore
    the warning that matters.
    """
    if decision.allowed:
        return
    logger.warning(
        "Ignoring %s at %s: %s. To use it, run: %s",
        _KIND_LABELS.get(decision.kind, "project configuration"),
        # Same treatment as the remediation: this path is repository-controlled
        # and sits on the same line the operator is invited to copy.
        _operator_safe(str(decision.path)),
        _REASON_LABELS.get(decision.reason, "it was refused"),
        decision.remediation,
    )
