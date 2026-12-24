"""Exact-value redaction of resolved secrets (Consiliency/pmcp#487 plan 3.7).

A process-local registry of every value pmcp itself must never show: the
1Password service-account token, as soon as it is read, and every value an
``op://`` reference resolved to, before any child that receives it is
spawned. Values are kept for the life of the process.

Redaction here is UNCONDITIONAL -- it does not depend on
``options.redact_secrets`` or on any pattern -- and callers run it BEFORE they
truncate or serialize, so a value cut in half by a size cap is never shown
either. Each value is matched in its raw form and its JSON-string-escaped
forms (``json.dumps`` with and without ``ensure_ascii``), longest first, so a
value inside a JSON document is caught too. Transformed forms (base64, split
across chunks, re-encoded by a child) are out of scope and documented.

No pmcp imports at load time: every layer -- logging, policy, the manager,
the installer, the handlers -- imports this without a cycle.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import threading
from array import array
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, TypeVar

#: What a registered value is replaced with.
REDACTION_MARKER = "[REDACTED]"

#: Values shorter than this are never registered: they are refused as
#: resolved values anyway (``output_invalid``), and redacting a short common
#: string would mangle unrelated output.
_MIN_LENGTH = 8

_lock = threading.Lock()
_values: set[str] = set()
_pattern: re.Pattern[str] | None = None
#: Bumped under ``_lock`` each time ``_values`` actually changes; never reset.
#: The compiled byte matcher (:func:`scan_registered_bytes`) is keyed by it.
_generation = 0


def _forms(value: str) -> set[str]:
    forms = {value}
    for ensure_ascii in (True, False):
        escaped = json.dumps(value, ensure_ascii=ensure_ascii)[1:-1]
        forms.add(escaped)
    return {form for form in forms if len(form) >= _MIN_LENGTH}


def register_secret_value(value: str | None) -> None:
    """Remember ``value`` (and its JSON-escaped forms) for exact redaction."""
    global _pattern, _generation
    if not value or len(value) < _MIN_LENGTH:
        return
    forms = _forms(value)
    with _lock:
        if forms <= _values:
            return
        _values.update(forms)
        _generation += 1
        ordered = sorted(_values, key=len, reverse=True)
        _pattern = re.compile("|".join(re.escape(form) for form in ordered))


def has_registered_secrets() -> bool:
    """Whether any value is registered (cheap fast path for callers)."""
    return _pattern is not None


def redact_registered(text: str) -> str:
    """``text`` with every registered value replaced by :data:`REDACTION_MARKER`."""
    pattern = _pattern
    if pattern is None or not isinstance(text, str) or not text:
        return text
    if pattern.search(text) is None:
        return text
    # Every occurrence of every registered form, overlapping ones included,
    # merged into spans: two registered values that overlap in the text
    # leave no residue of either (#499 r1 T1).
    with _lock:
        forms = list(_values)
    spans: list[tuple[int, int]] = []
    for form in forms:
        start = text.find(form)
        while start != -1:
            spans.append((start, start + len(form)))
            start = text.find(form, start + 1)
    spans.sort()
    merged: list[list[int]] = []
    for begin, end in spans:
        if merged and begin <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([begin, end])
    out: list[str] = []
    cursor = 0
    for begin, end in merged:
        out.append(text[cursor:begin])
        out.append(REDACTION_MARKER)
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


#: Nesting beyond this is replaced by the marker (fail closed), never walked
#: into a ``RecursionError`` (#499 r2).
_MAX_DEPTH = 200


def redact_registered_in(value: Any) -> Any:
    """Redact every registered value inside ``value``, recursively.

    Strings are redacted in place; mapping keys too. A non-string scalar
    (a number, an unknown object) is judged by its rendering -- a JSON
    number is the same digits as the registered value it came from -- and
    replaced by its redacted rendering, a string, when it holds one (#499 r2
    A7): the result stays valid JSON. Nesting deeper than ``_MAX_DEPTH`` is
    replaced by :data:`REDACTION_MARKER`. When nothing registered occurs in
    the value's JSON rendering it is returned untouched.
    """
    pattern = _pattern
    if pattern is None:
        return value
    try:
        rendered: str | None = json.dumps(value, default=str, ensure_ascii=False)
    except (TypeError, ValueError, RecursionError):
        rendered = None
    if rendered is not None and pattern.search(rendered) is None:
        return value
    return _redact_in(value, 0)


def keep_every_entry(entries: Sequence[tuple[Any, Any, bool]]) -> dict[Any, Any]:
    """A mapping of ``(key, item, own)`` entries that loses none of them.

    Two keys that redaction made equal would leave one entry
    (Consiliency/pmcp#409, #502). Each later one gets a number: `[REDACTED]`,
    `[REDACTED] (2)`. ``own`` marks a key redaction did not change; it keeps
    its name wherever it stands. The number counts equal keys in order and
    skips a name any entry already has, so it says nothing about the value."""
    result = {key: item for key, item, _ in entries}
    if len(result) == len(entries):
        return result
    names = set(result)
    used = {key for key, _, own in entries if own}
    last: dict[Any, int] = {}
    result = {}
    for key, item, own in entries:
        if not own and key in used:
            number = last.get(key, 1) + 1
            while f"{key} ({number})" in names:
                number += 1
            last[key] = number
            key = f"{key} ({number})"
            names.add(key)
        used.add(key)
        result[key] = item
    return result


def _redact_scalar(value: Any) -> Any:
    rendered = json.dumps(value) if isinstance(value, (int, float)) else str(value)
    redacted = redact_registered(rendered)
    return value if redacted == rendered else redacted


def _redact_in(value: Any, depth: int) -> Any:
    if depth > _MAX_DEPTH:
        return REDACTION_MARKER
    if isinstance(value, str):
        return redact_registered(value)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, list):
        return [_redact_in(item, depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact_in(item, depth + 1) for item in value)
    if isinstance(value, dict):
        entries = []
        for key, item in value.items():
            shown = (
                redact_registered(key) if isinstance(key, str) else _redact_scalar(key)
            )
            entries.append((shown, _redact_in(item, depth + 1), shown is key))
        return keep_every_entry(entries)
    return _redact_scalar(value)


def bound_nesting(value: Any) -> Any:
    """``value`` with whatever is nested deeper than ``_MAX_DEPTH`` replaced
    by :data:`REDACTION_MARKER`, and every registered value redacted. For a
    value ``json.dumps`` cannot write because it is nested too deeply."""
    return _redact_in(value, 0)


def redact_registered_in_place(value: dict[str, Any]) -> None:
    """:func:`redact_registered_in` applied to ``value`` itself (keys too)."""
    if _pattern is None:
        return
    entries = []
    for key, item in value.items():
        shown = redact_registered_in(key)
        entries.append((shown, redact_registered_in(item), shown is key))
    value.clear()
    value.update(keep_every_entry(entries))


def reset_registered_secrets() -> None:
    """Forget every registered value. **Test-only seam.**"""
    global _pattern, _generation
    with _lock:
        if _values:
            _generation += 1
        _values.clear()
        _pattern = None


class SecretValueFilter(logging.Filter):
    """Redact registered values from a record's FULLY formatted message.

    Installed on the root logger. When the formatted message (``msg % args``)
    carries a registered value, the record's ``msg`` becomes the redacted
    text and its ``args`` are cleared; a precomputed ``exc_text`` and
    ``stack_info`` are redacted too. A record with nothing registered in it
    is left as it is.

    A filter on the root LOGGER alone never sees a record logged on a child
    logger (propagation skips ancestor loggers' filters), so the rendering
    itself is redacted as well, for every record whatever its path:
    ``LogRecord.getMessage``, ``Formatter.formatException`` and
    ``Formatter.format`` (``pmcp.argument_errors._install_display_escaping``).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if _pattern is not None:
            _redact_record(record)
        return True


def _redact_record(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except Exception:  # a malformed record: logging reports it itself
        return
    redacted = redact_registered(message)
    if redacted != message:
        record.msg = redacted
        record.args = None
    if record.exc_text:
        record.exc_text = redact_registered(record.exc_text)
    if record.stack_info:
        record.stack_info = redact_registered(record.stack_info)


_installed = False
_install_lock = threading.Lock()


def install_log_redaction() -> None:
    """Install exact-value redaction on logging. Idempotent.

    The :class:`SecretValueFilter` on the root logger, and the rendering
    hooks of ``pmcp.argument_errors`` (installed on ``import pmcp``; ensured
    here).
    """
    global _installed
    with _install_lock:
        if _installed:
            return
        _installed = True
        logging.getLogger().addFilter(SecretValueFilter())
    from pmcp.argument_errors import install_log_scrubber

    install_log_scrubber()


# --- bounded byte scanning ----------------------------------------------------
#
# `redact_registered*` rewrite text. A binary payload cannot be rewritten: it
# is forwarded byte-identical or withheld whole, so it gets a yes/no scan
# instead. The scan is one pass of a multi-pattern automaton (Aho-Corasick)
# over each payload -- never one search per registered form -- with every
# quantity bounded by the caller: the number of forms, their UTF-8 size, and
# the total bytes of work.

#: The four verdicts of :func:`scan_registered_bytes`.
SCAN_CLEAN = "clean"
SCAN_MATCH = "match"
SCAN_LIMIT = "limit"
SCAN_INCOMPLETE = "incomplete"

#: The worker looks at its cancellation flag at least this often (bytes).
_SCAN_CHECKPOINT_BYTES = 262144

#: Storage a matcher's flat arrays may use, per admitted UTF-8 pattern byte:
#: every array live while it is built and every array kept afterwards, each
#: counted with its fixed object header. A build that would exceed it is
#: `incomplete`.
_MATCHER_BYTES_PER_PATTERN_BYTE = 64

#: What an ``array`` and a ``bytearray`` occupy beyond their items (the object
#: header, and a ``bytearray``'s terminator), measured on this interpreter.
_ARRAY_FIXED_BYTES = sys.getsizeof(array("B", [0])) - 1
_BYTEARRAY_FIXED_BYTES = sys.getsizeof(bytearray(1)) - 1

#: Unsigned index types, narrowest first, with the item size of each. A
#: matcher uses the narrowest that holds its largest index, which is what
#: lets the smallest registrable value fit the storage ceiling.
_INDEX_TYPES = tuple((code, array(code).itemsize) for code in "BHIQ")

#: **Test-only seam**: called at every scan checkpoint, on the worker.
_scan_checkpoint_hook: Callable[[], None] | None = None


@dataclass(frozen=True)
class RegisteredByteScan:
    """The verdict of one :func:`scan_registered_bytes` call, with the
    accounting that bounds it. Carries sizes and counts only -- never a
    payload, a pattern or a match position."""

    verdict: str
    #: UTF-8 bytes of the admitted patterns (the last attempt's snapshot).
    pattern_bytes: int = 0
    #: Total payload bytes offered.
    payload_bytes: int = 0
    #: Work charged against ``work_limit``: per attempt, the pattern bytes
    #: once plus every payload byte once.
    work_charged: int = 0
    #: Payload bytes the matcher actually passed over.
    bytes_scanned: int = 0
    #: Automaton transitions taken (goto plus failure), at most twice
    #: ``bytes_scanned``.
    transitions: int = 0
    #: States of the matcher used, at most ``pattern_bytes + 1``.
    states: int = 0
    #: Flat-array bytes of the matcher used, object headers included:
    #: resident, and at its build peak.
    storage_bytes: int = 0
    peak_storage_bytes: int = 0
    #: Matchers compiled by this call (0 when the cached one was reused).
    compiled: int = 0
    #: Snapshots taken: 1, or 2 when the registry changed mid-scan.
    attempts: int = 0


class _ScanCancelled(Exception):
    pass


class _ByteMatcher:
    """A compiled multi-pattern byte matcher in at most three flat arrays.

    States are numbered breadth-first, so the children of a state are a
    contiguous run and no per-edge target is stored. With ``n`` the admitted
    pattern bytes (a trie over them has at most ``n + 1`` states):

    - ``data[k]`` for ``k < n`` is the byte on the edge INTO state ``k + 1``,
      and ``data[out_at + s]`` whether a pattern ends at state ``s`` or along
      its failure chain;
    - ``ints[s]`` and ``ints[s + 1]`` bound the edges state ``s`` owns in
      ``data``, and ``ints[fail_at + s]`` is its failure link;
    - ``skip[b]`` is 1 when byte ``b`` leaves the root. When exactly one byte
      does -- always so for a single pattern -- there is no table: ``skip`` is
      ``None`` and ``root_byte`` is that byte.
    """

    __slots__ = (
        "data",
        "fail_at",
        "generation",
        "ints",
        "out_at",
        "pattern_bytes",
        "peak_storage_bytes",
        "root_byte",
        "skip",
        "states",
        "storage_bytes",
    )

    def __init__(
        self,
        generation: int,
        pattern_bytes: int,
        ints: array[int],
        data: bytearray,
    ) -> None:
        self.generation = generation
        self.pattern_bytes = pattern_bytes
        self.states = 0
        self.storage_bytes = 0
        self.peak_storage_bytes = 0
        self.fail_at = 0
        self.out_at = 0
        self.root_byte = 0
        # The built arrays are handed in. An empty placeholder here would be a
        # second array, with its own fixed header, live beside the real one
        # and outside the planned peak.
        self.ints = ints
        self.data = data
        self.skip: bytearray | None = None


def _build_matcher(
    patterns: list[bytes],
    pattern_bytes: int,
    generation: int,
    cancel: threading.Event | None,
) -> _ByteMatcher | None:
    """Compile ``patterns`` (``pattern_bytes`` bytes in total), or ``None``
    when the state or storage bound would be exceeded.

    A trie over ``n`` pattern bytes has at most ``n + 1`` states, so each
    array is allocated once at its upper bound: the peak is known, fixed
    object headers included, before anything is allocated, and nothing grows
    by reallocation. Two arrays hold everything while the build runs -- one of
    indexes (its width chosen by the largest index) and one of bytes -- and
    the matcher is handed those two, so no other array is live beside them. The
    256-byte root table is allocated only after the index array has given its
    construction sections back, and not at all when a single byte leaves the
    root; with the narrow index widths, that keeps every set of values that
    can be registered inside the ceiling, the smallest single value included.
    The build is one breadth-first pass over the sorted patterns: a state is
    a range of them sharing a prefix, its children the runs of that range by
    next byte.
    """
    capacity = pattern_bytes + 1
    budget = _MATCHER_BYTES_PER_PATTERN_BYTE * pattern_bytes
    typecode, item = next(
        ((code, size) for code, size in _INDEX_TYPES if capacity < 1 << (8 * size)),
        (None, 0),
    )
    if typecode is None:
        return None
    # `ints` sections: edges (one more than the states), fail, then the three
    # construction sections lo, hi and depth. `data`: labels, then out.
    kept_ints = 2 * capacity + 1
    data_bytes = _BYTEARRAY_FIXED_BYTES + pattern_bytes + capacity
    building = _ARRAY_FIXED_BYTES + item * (kept_ints + 3 * capacity) + data_bytes
    # Shrinking an array may leave it a sixteenth, plus a few items, of slack.
    resident = (
        _ARRAY_FIXED_BYTES + item * (kept_ints + (kept_ints >> 4) + 8) + data_bytes
    )
    root_bytes = len({pattern[0] for pattern in patterns if pattern})
    if root_bytes != 1:
        resident += _BYTEARRAY_FIXED_BYTES + 256
    planned = max(building, resident)
    if planned > budget:
        return None
    ordered = sorted(pattern for pattern in patterns if pattern)
    fail_at = capacity + 1
    lo_at = fail_at + capacity
    hi_at = lo_at + capacity
    depth_at = hi_at + capacity
    out_at = pattern_bytes
    ints = array(typecode, [0]) * (depth_at + capacity)
    data = bytearray(pattern_bytes + capacity)
    find = data.find

    states = 1
    ints[hi_at] = len(ordered)
    state = 0
    while state < states:
        if cancel is not None and not state & 0xFFF and cancel.is_set():
            raise _ScanCancelled
        first, last, level = (
            ints[lo_at + state],
            ints[hi_at + state],
            ints[depth_at + state],
        )
        ints[state] = states - 1
        while first < last and len(ordered[first]) == level:
            first += 1
        while first < last:
            byte = ordered[first][level]
            run = first + 1
            while run < last and ordered[run][level] == byte:
                run += 1
            if states >= capacity:
                return None
            child = states
            states += 1
            data[child - 1] = byte
            ints[lo_at + child] = first
            ints[hi_at + child] = run
            ints[depth_at + child] = level + 1
            link = 0
            if state:
                link = ints[fail_at + state]
                while True:
                    edge = find(byte, ints[link], ints[link + 1])
                    if edge >= 0:
                        link = edge + 1
                        break
                    if not link:
                        break
                    link = ints[fail_at + link]
            ints[fail_at + child] = link
            if len(ordered[first]) == level + 1 or data[out_at + link]:
                data[out_at + child] = 1
            first = run
        state += 1
    ints[states] = states - 1

    # The construction sections go back before the root table is allocated.
    del ints[lo_at:]
    # The matcher takes over the two arrays; it allocates none of its own.
    matcher = _ByteMatcher(generation, pattern_bytes, ints, data)
    matcher.states = states
    matcher.fail_at = fail_at
    matcher.out_at = out_at
    # What the kept arrays really occupy, headers and any slack included.
    matcher.storage_bytes = sys.getsizeof(ints) + sys.getsizeof(data)
    if root_bytes == 1:
        matcher.root_byte = data[0]
    else:
        skip = bytearray(256)
        for edge in range(ints[1]):
            skip[data[edge]] = 1
        matcher.skip = skip
        matcher.storage_bytes += sys.getsizeof(skip)
    matcher.peak_storage_bytes = max(planned, matcher.storage_bytes)
    if matcher.peak_storage_bytes > budget:
        return None
    return matcher


def _scan_payload(
    matcher: _ByteMatcher,
    data: bytes,
    cancel: threading.Event | None,
    counts: list[int],
) -> bool:
    """Whether any pattern occurs in ``data``: one pass, one automaton.

    ``counts`` accumulates ``[bytes passed over, transitions taken]``. At the
    root a byte that starts no pattern cannot leave it, so those are passed
    over with one C-level search -- of the chunk itself for the one byte that
    leaves the root, else of a copy translated through the root table; every
    other byte takes one goto attempt plus the failure links it falls back
    through, which over a whole payload number at most its length.
    """
    data_find = matcher.data.find
    flags = matcher.data
    ints = matcher.ints
    fail_at = matcher.fail_at
    out_at = matcher.out_at
    skip = matcher.skip
    root_byte = matcher.root_byte
    state = 0
    transitions = 0
    position = 0
    size = len(data)
    try:
        while position < size:
            hook = _scan_checkpoint_hook
            if hook is not None:
                hook()
            if cancel is not None and cancel.is_set():
                raise _ScanCancelled
            chunk = data[position : position + _SCAN_CHECKPOINT_BYTES]
            if skip is None:
                root_find, mark = chunk.find, root_byte
            else:
                root_find, mark = chunk.translate(skip).find, 1
            length = len(chunk)
            index = 0
            while index < length:
                if not state:
                    index = root_find(mark, index)
                    if index < 0:
                        break
                byte = chunk[index]
                edge = data_find(byte, ints[state], ints[state + 1])
                transitions += 1
                while edge < 0 and state:
                    state = ints[fail_at + state]
                    transitions += 1
                    edge = data_find(byte, ints[state], ints[state + 1])
                state = edge + 1
                if flags[out_at + state]:
                    counts[0] += index + 1
                    return True
                index += 1
            position += length
            counts[0] += length
        return False
    finally:
        counts[1] += transitions


#: Serializes matcher construction and scans: one admission at a time per
#: registry, so concurrent reads never multiply construction or storage.
_scan_serial = threading.Lock()
#: The matcher of the latest complete snapshot. Read and written only while
#: holding ``_scan_serial``; published only for the generation it was built
#: from.
_matcher_cache: _ByteMatcher | None = None


def scan_registered_bytes(
    payloads: Sequence[bytes],
    *,
    work_limit: int,
    max_forms: int,
    max_form_bytes: int,
    cancel: threading.Event | None = None,
) -> RegisteredByteScan:
    """Whether a registered form occurs in any of ``payloads``.

    The UTF-8 encoding of every registered form (the raw value and its
    JSON-escaped forms, as held for redaction) is matched against each payload
    exactly as given. Other encodings of a value -- base64 of it, a different
    escaping, compression -- are not detected.

    The verdict is one of four fixed strings:

    - ``clean``: no form occurs, and the registry did not change underneath.
    - ``match``: a form occurs.
    - ``limit``: more than ``max_forms`` forms, more than ``max_form_bytes``
      of UTF-8 patterns, or more than ``work_limit`` bytes of work. Work is
      charged before it is done: the pattern bytes once, then every payload
      byte once, per attempt.
    - ``incomplete``: the scan could not be completed -- a form with no UTF-8
      encoding, a matcher over its state or storage bound, cancellation, any
      failure, or a registry that changed during the scan and again during the
      one retry. Never ``clean`` by default.

    Blocking and CPU-bound: call it off the event loop (:func:`run_scan_job`).
    The registry lock is held only to bound and copy the snapshot.
    """
    with _scan_serial:
        try:
            return _scan_serialized(
                payloads, work_limit, max_forms, max_form_bytes, cancel
            )
        except _ScanCancelled:
            return RegisteredByteScan(SCAN_INCOMPLETE)
        except Exception:  # fail closed: an unfinished scan is never clean
            return RegisteredByteScan(SCAN_INCOMPLETE)


def _scan_serialized(
    payloads: Sequence[bytes],
    work_limit: int,
    max_forms: int,
    max_form_bytes: int,
    cancel: threading.Event | None,
) -> RegisteredByteScan:
    global _matcher_cache
    datas = [bytes(payload) for payload in payloads]
    payload_bytes = sum(len(data) for data in datas)
    charged = 0
    compiled = 0
    counts = [0, 0]
    matcher: _ByteMatcher | None = None
    pattern_bytes = 0

    def result(verdict: str, attempts: int) -> RegisteredByteScan:
        return RegisteredByteScan(
            verdict,
            pattern_bytes=pattern_bytes,
            payload_bytes=payload_bytes,
            work_charged=charged,
            bytes_scanned=counts[0],
            transitions=counts[1],
            states=matcher.states if matcher is not None else 0,
            storage_bytes=matcher.storage_bytes if matcher is not None else 0,
            peak_storage_bytes=(
                matcher.peak_storage_bytes if matcher is not None else 0
            ),
            compiled=compiled,
            attempts=attempts,
        )

    # One retry: a registry that changes twice under one scan is refused
    # rather than chased.
    for attempt in (1, 2):
        matcher = None
        pattern_bytes = 0
        with _lock:
            generation = _generation
            if len(_values) > max_forms:
                return result(SCAN_LIMIT, attempt)
            # A form's UTF-8 size is at least its length, so a snapshot whose
            # lengths already exceed the byte bound is refused before it is
            # copied.
            code_points = 0
            for form in _values:
                code_points += len(form)
                if code_points > max_form_bytes:
                    return result(SCAN_LIMIT, attempt)
            snapshot = tuple(_values)

        if snapshot:
            cached = _matcher_cache
            patterns: list[bytes] = []
            if cached is not None and cached.generation == generation:
                matcher = cached
                pattern_bytes = cached.pattern_bytes
            # Not kept past this point: a stale matcher must be free to go
            # the moment the cache lets go of it, before the next is built.
            cached = None
            if matcher is not None:
                if pattern_bytes > max_form_bytes:
                    return result(SCAN_LIMIT, attempt)
            else:
                for form in snapshot:
                    try:
                        encoded = form.encode("utf-8")
                    except UnicodeEncodeError:
                        return result(SCAN_INCOMPLETE, attempt)
                    pattern_bytes += len(encoded)
                    if pattern_bytes > max_form_bytes:
                        return result(SCAN_LIMIT, attempt)
                    patterns.append(encoded)
            charged += pattern_bytes + payload_bytes
            if charged > work_limit:
                return result(SCAN_LIMIT, attempt)
            if matcher is None:
                # The stale matcher is released before the new one is built,
                # so two generations are never resident together: this was
                # its last reference (`cached` is already dropped).
                _matcher_cache = None
                matcher = _build_matcher(patterns, pattern_bytes, generation, cancel)
                del patterns
                if matcher is None:
                    return result(SCAN_INCOMPLETE, attempt)
                compiled += 1
                with _lock:
                    current = _generation == generation
                if not current:
                    continue
                _matcher_cache = matcher
            for data in datas:
                if _scan_payload(matcher, data, cancel, counts):
                    return result(SCAN_MATCH, attempt)
        else:
            # Nothing registered: no matcher, no work to charge.
            _matcher_cache = None

        with _lock:
            unchanged = _generation == generation
        if unchanged:
            return result(SCAN_CLEAN, attempt)
    return result(SCAN_INCOMPLETE, 2)


_T = TypeVar("_T")
_scan_executor: ThreadPoolExecutor | None = None
_scan_executor_lock = threading.Lock()


def _get_scan_executor() -> ThreadPoolExecutor:
    """The registry's one scan worker thread. Never the default executor: a
    multi-megabyte scan must not occupy a slot other blocking work shares."""
    global _scan_executor
    with _scan_executor_lock:
        if _scan_executor is None:
            _scan_executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="pmcp-secret-scan"
            )
        return _scan_executor


async def run_scan_job(job: Callable[[threading.Event], _T]) -> _T:
    """Run ``job(cancel)`` on the registry's single scan worker.

    ``cancel`` is set when the awaiting task is cancelled; the job is expected
    to notice it at its next checkpoint (:func:`scan_registered_bytes` does).
    The worker is occupied until the job actually returns -- cancellation
    frees the caller, not the slot -- and a cancelled job's result is
    discarded.
    """
    cancel = threading.Event()
    future = _get_scan_executor().submit(job, cancel)
    try:
        return await asyncio.wrap_future(future)
    except asyncio.CancelledError:
        cancel.set()
        raise
