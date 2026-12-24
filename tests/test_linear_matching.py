"""A peer's text is matched against the MCP SDK's message templates in
linear time (Consiliency/pmcp#388 round 1, codex F001).

``_downstream_error`` classifies a downstream's error message while the
response is dispatched, on the event loop. The templates used to be regexes
of lazy wildcards (``f'{method} requires params[{key!r}] for Mcp-Name'``),
which backtrack polynomially on a message that repeats a template's prefix
without its suffix: codex measured 11.77 s at 288 KB. Now a message longer
than :data:`MAX_CLASSIFIED_LENGTH` is never matched (it is treated as
unreviewed, so its code's fixed phrase is shown), and every template is a
:class:`LiteralTemplate`, matched by prefix, suffix and ``str.find``.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable

import pytest

from pmcp import sdk_rejections as sr
from pmcp.client.manager import _downstream_error

#: Thread CPU seconds. Above the measured cost (at most about 12 ms, at
#: 10 MiB), far below what the old regexes took at these sizes (seconds).
_BUDGET_S = 0.05

#: How many times a call is measured before it is over budget.
_SAMPLES = 3


def _templates() -> list[sr.LiteralTemplate]:
    _literals, patterns = sr._sdk_message_texts()
    return [*patterns, *(pattern for pattern, _masked in sr._log_patterns())]


def _codex(size: int) -> str:
    unit = "x requires params["
    return (unit * (size // len(unit) + 1))[:size]


def _assert_bounded(
    call: Callable[..., object],
    *args: object,
    input_class: str,
    size: int,
    budget: float = _BUDGET_S,
    template_index: int | None = None,
) -> None:
    """The call's own work fits the budget: its thread's CPU time, in the
    cheapest of up to ``_SAMPLES`` runs (Consiliency/pmcp#400).

    Not wall time: that also counts the time a loaded runner gives to other
    processes, and failed CI at 0.0506 s for a call costing microseconds.
    Contention only ever adds CPU time, so one run within the budget proves
    the bound, and a superlinear matcher has no such run. Wall and process
    time are reported, never judged.

    Only fixed class names, size and worker identity appear in diagnostics,
    never peer text, template contents or exception values.
    """
    samples: list[tuple[float, float, float]] = []
    while len(samples) < _SAMPLES:
        wall_start = time.perf_counter()
        process_start = time.process_time()
        thread_start = time.thread_time()
        call(*args)
        thread_cpu = time.thread_time() - thread_start
        process_cpu = time.process_time() - process_start
        wall = time.perf_counter() - wall_start
        if thread_cpu < budget:
            return
        samples.append((thread_cpu, process_cpu, wall))
    thread_cpu, process_cpu, wall = min(samples)
    diagnostics: dict[str, object] = {
        "wall_s": wall,
        "process_cpu_s": process_cpu,
        "thread_cpu_s": thread_cpu,
        "samples": len(samples),
        "worker": os.environ.get("PYTEST_XDIST_WORKER", "controller"),
        "input_class": input_class,
        "size": size,
        "budget_s": budget,
    }
    if template_index is not None:
        diagnostics["template_index"] = template_index
    assert thread_cpu < budget, json.dumps(diagnostics, sort_keys=True)


def test_timing_failure_keeps_safe_diagnostics_under_pytest_rewriting() -> None:
    sentinel = "PMCP_SYNTHETIC_PEER_SENTINEL"
    with pytest.raises(AssertionError) as failure:
        _assert_bounded(
            lambda _text: None,
            sentinel,
            input_class="diagnostic-control",
            size=1048576,
            budget=0.0,
            template_index=7,
        )
    rendered = str(failure.value)
    diagnostics = json.loads(rendered.splitlines()[0])
    assert {
        "input_class",
        "size",
        "budget_s",
        "worker",
        "wall_s",
        "process_cpu_s",
        "thread_cpu_s",
        "template_index",
    } <= diagnostics.keys()
    assert diagnostics["input_class"] == "diagnostic-control"
    assert diagnostics["size"] == 1048576
    assert diagnostics["budget_s"] == 0.0
    assert diagnostics["template_index"] == 7
    assert sentinel not in rendered


def _burn_cpu(seconds: float) -> None:
    until = time.thread_time() + seconds
    while time.thread_time() < until:
        pass


def test_time_spent_descheduled_is_not_counted_as_work() -> None:
    """A call kept off the CPU for longer than the budget is within it: the
    wall-clock oracle this replaced failed here, as it did on a loaded
    runner (Consiliency/pmcp#400). ``sleep`` never returns early."""
    wall_start = time.perf_counter()
    _assert_bounded(time.sleep, _BUDGET_S * 2, input_class="descheduled", size=0)
    assert time.perf_counter() - wall_start >= _BUDGET_S * 2


def test_one_run_within_budget_is_enough_and_none_is_a_failure() -> None:
    """Contended runs before a clean one do not fail a cheap call; work over
    the budget in every run does."""
    costs = iter([_BUDGET_S, _BUDGET_S, 0.0])
    _assert_bounded(lambda: _burn_cpu(next(costs)), input_class="contended", size=0)
    assert next(costs, None) is None  # all three runs were needed
    with pytest.raises(AssertionError) as failure:
        _assert_bounded(_burn_cpu, _BUDGET_S, input_class="costly", size=0)
    assert json.loads(str(failure.value).splitlines()[0])["samples"] == _SAMPLES


@pytest.fixture(autouse=True, scope="module")
def _warm() -> None:
    # Build every registry once, outside the timed calls.
    sr._sdk_message_texts()
    sr._message_registry()
    sr._log_patterns()


@pytest.mark.parametrize("size", [1 << 20, 10 << 20])
def test_codex_input_is_classified_in_bounded_time(size: int) -> None:
    message = _codex(size)
    _assert_bounded(
        _downstream_error,
        {"code": -32602, "message": message},
        input_class="sdk-prefix",
        size=size,
    )
    _assert_bounded(
        sr.sdk_built_message, message, -32602, input_class="sdk-prefix", size=size
    )
    # Not the peer's text: too long to be one the SDK formats, so the
    # code's fixed phrase, and why (round 2, claude N-B).
    assert str(_downstream_error({"code": -32602, "message": message})) == (
        f"{sr.sdk_message_phrase(-32602)} (the server's message was not shown: "
        f"over {sr.MAX_CLASSIFIED_LENGTH} characters)"
    )


@pytest.mark.parametrize("size", [64 << 10, 1 << 20, 10 << 20])
def test_every_template_matches_an_adversarial_input_in_bounded_time(
    size: int,
) -> None:
    """Each template's prefix repeated without its suffix, matched directly
    (past the length cap), at 64 KiB, 1 MiB and 10 MiB. Fails at the first
    slow template: a backtracking matcher takes seconds per template here."""
    for template_index, template in enumerate(_templates()):
        head = template.parts[0] + (
            template.parts[1] if len(template.parts) > 2 else ""
        )
        unit = head or "x"
        text = (unit * (size // len(unit) + 1))[:size]
        _assert_bounded(
            template.fullmatch,
            text,
            input_class="template-prefix",
            size=size,
            template_index=template_index,
        )


def test_every_template_still_matches_its_own_message() -> None:
    """A message built from each template, with every placeholder filled,
    is matched -- and one missing its last literal part is not."""
    templates = _templates()
    assert len(templates) > 50
    for template in templates:
        message = "v1".join(template.parts)
        assert template.fullmatch(message), template
        if len(template.parts) > 1 and template.parts[-1]:
            assert not template.fullmatch(message[: -len(template.parts[-1])]), template


def test_a_formatted_sdk_message_is_recognised() -> None:
    """The template codex used still classifies its real message."""
    message = "tools/call requires params['name'] for Mcp-Name"
    assert sr.sdk_built_message(message, -32602)


@pytest.mark.parametrize(
    ("parts", "text", "expected"),
    [
        (("a", "b", "c"), "abc", True),
        (("a", "b", "c"), "axbxc", True),
        (("a", "b", "c"), "abbc", True),
        (("a", "b", "c"), "ac", False),
        (("a", "", "c"), "ac", True),
        (("ab", "ba"), "aba", False),
        (("ab", "ba"), "abba", True),
        (("x",), "x", True),
        (("x",), "xx", False),
        (("", "b", ""), "zzbzz", True),
        (("", ""), "", True),
    ],
)
def test_literal_template_fullmatch_agrees_with_the_regex(
    parts: tuple[str, ...], text: str, expected: bool
) -> None:
    import re

    template = sr.LiteralTemplate(parts)
    assert template.fullmatch(text) is expected
    assert bool(re.fullmatch(template.pattern, text, re.DOTALL)) is expected


def test_a_message_over_the_cap_is_never_read_as_reviewed_or_relayed() -> None:
    """The length cap itself: a message that matches a template but is
    longer than :data:`MAX_CLASSIFIED_LENGTH` is SDK-built (its code's
    phrase is shown), never reviewed, and an SDK log record carrying one is
    masked whole."""
    filler = "y" * (sr.MAX_CLASSIFIED_LENGTH + 1)
    reviewed_shape = f"Unknown method: {filler}"
    assert not sr._reviewed_message(reviewed_shape, -32601)
    # Matches no template, so only the cap can make it SDK-built.
    assert sr.sdk_built_message(filler, -32000)
    assert not sr.sdk_built_message("y" * sr.MAX_CLASSIFIED_LENGTH, -32000)

    template, masked = next((p, m) for p, m in sr._log_patterns() if len(p.parts) > 1)
    long_message = filler.join(template.parts)
    record = logging.LogRecord(
        "mcp.server.lowlevel", logging.DEBUG, "f", 1, long_message, None, None
    )
    sr.scrub_sdk_record(record)
    assert record.msg != masked
    assert filler not in str(record.msg)


# --- every other pattern the audit found superlinear on a peer's text ---------


def test_the_elicitation_payload_object_is_found_as_the_regex_found_it() -> None:
    """``_embedded_object_text`` returns what ``re.search(r"(\\{.*\\})")``
    did, on every short text over the characters that matter."""
    import itertools
    import re

    from pmcp.auth import _embedded_object_text

    for size in range(7):
        for chars in itertools.product("{}a\n", repeat=size):
            text = "".join(chars)
            found = re.search(r"(\{.*\})", text)
            assert _embedded_object_text(text) == (found.group(1) if found else None)


@pytest.mark.parametrize(
    ("input_class", "unit"),
    [
        ("open-only", "{"),
        ("open-text", "{a"),
        ("open-lines", "{\n"),
        ("close-lines", "}\n"),
        ("text-open-lines", "a{\n"),
    ],
    ids=["open-only", "open-text", "open-lines", "close-lines", "text-open-lines"],
)
def test_the_elicitation_payload_object_is_found_in_bounded_time(
    input_class: str, unit: str
) -> None:
    from pmcp.auth import _embedded_object_text, parse_url_elicitation_error

    for size in (64 << 10, 1 << 20):  # the small size first: fail fast
        text = unit * (size // len(unit))
        _assert_bounded(
            _embedded_object_text, text, input_class=input_class, size=len(text)
        )
        _assert_bounded(
            parse_url_elicitation_error,
            text,
            input_class=input_class,
            size=len(text),
            budget=_BUDGET_S * 4,
        )


@pytest.mark.parametrize("unit", ["+.", "a", "a@", "a@a.", "-"])
def test_feedback_email_scrubbing_is_linear(unit: str) -> None:
    from pmcp.tools.handlers import GatewayTools

    text = unit * ((1 << 20) // len(unit))
    scrub = GatewayTools._scrub_sensitive_text

    class _Policy:
        @staticmethod
        def redact_secrets(value: str) -> str:
            return value

    class _Self:
        _policy_manager = _Policy()

    for size in (64 << 10, 1 << 20):  # the small size first: fail fast
        _assert_bounded(
            scrub,
            _Self(),
            text[:size],
            input_class="email-adversary",
            size=size,
            budget=_BUDGET_S * 4,
        )
    assert scrub(_Self(), "write to dev.null+x@example.org now") == (
        "write to [REDACTED_EMAIL] now"
    )


# --- the oracles above still reject the matchers they were written against ----


@pytest.fixture
def one_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    """These matchers cost seconds a run, tens of times the budget: one run
    shows it, and three would only triple the time."""
    monkeypatch.setitem(globals(), "_SAMPLES", 1)


def _failed_measurement(
    failure: pytest.ExceptionInfo[AssertionError],
) -> dict[str, object]:
    return json.loads(str(failure.value).splitlines()[0])


def test_the_template_oracle_rejects_the_backtracking_regexes(
    monkeypatch: pytest.MonkeyPatch, one_sample: None
) -> None:
    """Each template matched by its equivalent regex, as before the fix."""
    import re

    def backtracking(self: sr.LiteralTemplate, text: str) -> bool:
        return re.fullmatch(self.pattern, text, re.DOTALL) is not None

    monkeypatch.setattr(sr.LiteralTemplate, "fullmatch", backtracking)
    with pytest.raises(AssertionError) as failure:
        test_every_template_matches_an_adversarial_input_in_bounded_time(64 << 10)
    measured = _failed_measurement(failure)
    assert (measured["input_class"], measured["size"]) == ("template-prefix", 64 << 10)


def test_the_elicitation_oracle_rejects_the_unanchored_regex(
    monkeypatch: pytest.MonkeyPatch, one_sample: None
) -> None:
    """``re.search(r"(\\{.*\\})")``, which restarts at every ``{``."""
    import re

    from pmcp import auth

    def unanchored(text: str) -> str | None:
        found = re.search(r"(\{.*\})", text)
        return found.group(1) if found else None

    monkeypatch.setattr(auth, "_embedded_object_text", unanchored)
    with pytest.raises(AssertionError) as failure:
        test_the_elicitation_payload_object_is_found_in_bounded_time("open-only", "{")
    measured = _failed_measurement(failure)
    assert (measured["input_class"], measured["size"]) == ("open-only", 64 << 10)


def test_the_email_oracle_rejects_the_pattern_without_its_lookbehind(
    monkeypatch: pytest.MonkeyPatch, one_sample: None
) -> None:
    """The feedback scrubber as it was, trying every start in a long run."""
    import re

    from pmcp.tools.handlers import GatewayTools

    def scrub(_self: object, text: str) -> str:
        return re.sub(
            r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
            "[REDACTED_EMAIL]",
            text,
        )

    monkeypatch.setattr(GatewayTools, "_scrub_sensitive_text", scrub)
    with pytest.raises(AssertionError) as failure:
        test_feedback_email_scrubbing_is_linear("a")
    measured = _failed_measurement(failure)
    assert (measured["input_class"], measured["size"]) == ("email-adversary", 64 << 10)
