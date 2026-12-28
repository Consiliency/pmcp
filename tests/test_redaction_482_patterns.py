"""The policy's patterns, and the tokens with a fixed form, are also read in the
decoded views of JSON-escaped text (Consiliency/pmcp#482). Every value is
invented."""

from __future__ import annotations

import json
import random
import re
import time
from typing import Any

import pytest

from pmcp import auth, redaction_additive
from pmcp.auth import sanitize_auth_diagnostic
from pmcp.policy import policy as policy_module
from pmcp.policy.policy import DEFAULT_REDACTION_PATTERNS, PolicyManager
from tests._matcher_growth_probe import grew_nonlinearly

BIG = 10**8


def _policy(*patterns: str) -> PolicyManager:
    """The default patterns and ``patterns``."""
    policy = PolicyManager()
    policy._policy.limits.max_output_bytes = BIG
    if patterns:
        policy._policy.redaction.patterns = [*DEFAULT_REDACTION_PATTERNS, *patterns]
    policy._compile_redaction_patterns()
    return policy


def _nested(text: str, depth: int) -> str:
    """``text`` inside ``depth`` JSON documents, each the text of the next."""
    for _ in range(depth):
        text = json.dumps({"text": text})
    return text


def _unnested(text: str, depth: int) -> str:
    for _ in range(depth):
        text = json.loads(text)["text"]
    return text


def _shown(policy: PolicyManager, text: str, depth: int) -> dict[str, str]:
    """``text`` at ``depth`` on every policy surface, decoded again."""
    nested = _nested(text, depth)

    def result(output: Any, **options: bool) -> Any:
        return policy.process_output(output, redact=True, **options)["result"]

    outputs = {
        "redact_secrets": policy.redact_secrets(nested),
        "string result": result(nested),
        "structured result": result({"t": nested, "n": 1})["t"],
        "list": result([1, [nested]])[1][0],
        "key": next(iter(result({nested: 1}))),
    }
    return {surface: _unnested(out, depth) for surface, out in outputs.items()}


# ======================================================= operator patterns = #

#: A pattern, a text, and the text without what the pattern matches.
OPERATOR = [
    (r'"pin": "\w+"', 'a "pin": "quokka" b', 'a "pin": "[REDACTED]" b'),
    (r"(?m)^PIN \w+$", "a\nPIN quokka\nb", "a\n[REDACTED]\nb"),
    (r"(?m)^PIN \w+$", "PIN quokka\nb", "[REDACTED]\nb"),
    (r"(?m)^PIN \w+$", "a\nPIN quokka", "a\n[REDACTED]"),
    (r"(?<!\S)PIN\d+(?!\S)", "PIN12 a\tPIN34", "[REDACTED] a\t[REDACTED]"),
    (r"PIN\t\w+", "a PIN\tquokka b", "a [REDACTED] b"),
    (r"PIN: \w+\r\nTAN: \w+", "PIN: ab\r\nTAN: cd e", "PIN: [REDACTED] e"),
    (r"\bACME[a-z]+", "a\nACMEquokka b", "a\n[REDACTED] b"),
    (r"cl\u00e9 [a-z]+", "a cl\u00e9 quokka b", "a [REDACTED] b"),
    (r"\U0001f511[a-z]+", "a \U0001f511quokka b", "a [REDACTED] b"),
    (r"CORP\\[a-z]+", "a CORP\\quokka b", "a [REDACTED] b"),
    (r"acct\n[^\s\"]+", 'a "acct\nquokka" b', 'a "[REDACTED]" b'),
]


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize(("pattern", "text", "want"), OPERATOR)
def test_an_operator_pattern_matches_what_the_text_says(
    pattern: str, text: str, want: str, depth: int
) -> None:
    """At every depth, in a value and in a key; the text around a match, and
    every document the text is in, stay as they were."""
    for surface, out in _shown(_policy(pattern), text, depth).items():
        if depth == 0 and surface in ("redact_secrets", "string result"):
            assert "quokka" not in out  # plain text: read as before
        else:
            assert out == want, surface


def test_a_pattern_also_reads_what_a_string_spells_with_a_slash_or_a_code() -> None:
    policy = _policy(r"acct/[a-z]+")
    for text in (r'{"t": "a acct\/quokka b"}', r'{"t": "a \u0061cct\u002fquokka b"}'):
        assert json.loads(policy.redact_secrets(text)) == {"t": "a [REDACTED] b"}


def test_resource_text_is_read_by_the_configured_patterns_alone() -> None:
    policy = _policy()
    policy._policy.redaction.patterns = [r'"pin": "\w+"', r"(?m)^PIN \w+$"]
    policy._compile_redaction_patterns()
    text = json.dumps({"t": 'PIN ab\n"pin": "cd"\nsk-abcdefgh password=x', "n": 1})
    done = policy.process_output(text, redact=True, configured_patterns_only=True)
    assert json.loads(done["result"]) == {
        "t": '[REDACTED]\n"pin": "[REDACTED]"\nsk-abcdefgh password=x',
        "n": 1,
    }
    unset = _policy()
    unset._policy.redaction.patterns = []
    unset._compile_redaction_patterns()
    assert unset.redact_configured_patterns(text) == text


# ================================= default patterns and fixed token shapes = #

_BREAKS = ["\n", "\t", "\r\n", "\u2003", "\n\n"]
_PATTERN_TOKENS = [
    "sk-abcdefgh",
    "ghp_abcdefghijklmnop",
    "github_pat_abcdefghijklmnop",
]
_KEY_ID = "AKIAABCDEFGHIJKLMNOP"
_SHAPED_TOKENS = [
    _KEY_ID,
    "xoxb-1234567890ab",
    "ghp_a1b2c3d4e5f6g7h8i9",
    "aaaaaaaaaa.bbbbbbbbbb.cccccccccc",
]


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize("line_break", _BREAKS, ids=ascii)
def test_a_token_right_after_a_line_break_is_withheld(
    line_break: str, depth: int
) -> None:
    policy = _policy()
    want = f"a{line_break}[REDACTED] b"
    for token in [*_PATTERN_TOKENS, _KEY_ID]:
        text = f"a{line_break}{token} b"
        for surface, out in _shown(policy, text, depth).items():
            if surface != "key" or token != _KEY_ID:
                assert out == want, (surface, token)
    out = sanitize_auth_diagnostic(_nested(f"a{line_break}{_KEY_ID} b", depth))
    assert _unnested(out, depth) == want
    for token in _SHAPED_TOKENS:
        nested = _nested(f"a{line_break}{token} b", depth)
        assert token not in sanitize_auth_diagnostic(nested)
        assert token not in policy.redact_secrets(nested)
        result = policy.process_output({"t": nested}, redact=True)["result"]
        assert token not in json.dumps(result)


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("a token\tquokka b", "a token\t[REDACTED] b"),
        ("password\n=\nquokka b", "password\n=\n[REDACTED] b"),
        ("aws_secret\t: 'quokka' b", "aws_secret\t: '[REDACTED]' b"),
    ],
)
def test_a_default_pattern_reads_over_an_escaped_break(
    text: str, want: str, depth: int
) -> None:
    out = _shown(_policy(), text, depth)
    assert out["structured result"] == want
    assert "quokka" not in "".join(out.values())


def test_a_fixed_shape_in_a_key_stays_as_it_does_unescaped() -> None:
    for key in ("AKIAABCDEFGHIJKLMNOP", "a\nAKIAABCDEFGHIJKLMNOP"):
        assert _policy().process_output({key: 1}, redact=True)["result"] == {key: 1}


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize(
    "text",
    [
        "a disk\nsk-\nabcdefgh",
        "sk-a\nbcdefgh",
        "ghp_abcde\nfghijklmnop",
        "AKIAABCD\nEFGHIJKLMNOP",
        "zeta\nkiwi",
        "ACM\nEquokka",
        "xACMEquokka",
        "caf\u00e9sk-abcdefgh",
        "a \\ b \\\\ c",
    ],
)
def test_decoding_joins_no_words(text: str, depth: int) -> None:
    policy = _policy(r"\bzetakiwi\b", r"\bACME[a-z]+")
    for surface, out in _shown(policy, text, depth).items():
        assert out == text, surface


def test_a_list_after_the_word_token_keeps_its_bullet() -> None:
    output = {"t": "the token\n\n- item"}
    assert _policy().process_output(output, redact=True)["result"] == output


# ============================================== beside what was there before = #


def test_a_marker_is_kept_as_it_is() -> None:
    policy = _policy(r"note:\n.*", r"\bzeta\s\w+")
    for text, want in (
        ("a\ntoken\n[REDACTED], b", "a\ntoken\n[REDACTED], b"),
        ("a\nzeta\n[REDACTED] b", "a\nzeta\n[REDACTED] b"),
        ("note:\n[REDACTED]", "note:\n[REDACTED]"),
        ("note:\n[REDACTED], [REDACTED].\nb", "note:\n[REDACTED], [REDACTED].\nb"),
        ("note:\n[REDACTED] ab", "note:\n[REDACTED][REDACTED]"),
        ("note:\nab [REDACTED]", "note:\n[REDACTED][REDACTED]"),
    ):
        out = policy.process_output({"t": text}, redact=True)["result"]
        assert out == {"t": want}
        assert policy.process_output(out, redact=True)["result"] == out


def test_what_is_put_back_after_a_url_stays_put_back() -> None:
    """The tail of a URL that a quote ends is put back only when no rule changed
    the text (Consiliency/pmcp#483, on hold). What only the decoded views show
    is withheld after that, so the result is still an object."""
    html = '<a href="https://a.test/w?v=1">x</a>'
    policy = _policy(r'"pin": "\w+"')
    for secret in ("sk-abcdefgh", '"pin": "ab"', "AKIAABCDEFGHIJKLMNOP"):
        out = policy.process_output({"t": html, "s": f"a\n{secret}"}, redact=True)
        want = '"pin": "[REDACTED]"' if "pin" in secret else "[REDACTED]"
        assert out["result"] == {"t": html, "s": f"a\n{want}"}
    text = json.dumps({"t": html, "s": "a\nAKIAABCDEFGHIJKLMNOP"})
    out = json.loads(sanitize_auth_diagnostic(text))
    assert out == {"t": html, "s": "a\n[REDACTED]"}


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("?v=1\nsk-abcdefgh x", "?v=1%5Cn[REDACTED] x"),
        ("?v=1&\nsk-abcdefgh&b=2 x", "?v=1&%5Cn[REDACTED]=&b=2 x"),
        ("?v=%C3%A9\nsk-abcdefgh%20&b=2 x", "?v=%C3%A9%5Cn[REDACTED]%20&b=2 x"),
        ("/w\nsk-abcdefgh?b=2 x", "/w\n[REDACTED]?b=2 x"),
        ("?v=1#\nsk-abcdefgh x", "?v=1 x"),
    ],
)
def test_a_token_that_a_url_ran_into_is_withheld_alone(text: str, want: str) -> None:
    """The URL rule reads over the break and prints the rest its own way."""
    out = _policy().process_output({"t": f"https://a.test{text}"}, redact=True)
    assert out["result"] == {"t": f"https://a.test{want}"}


def test_a_position_after_the_last_pair_of_a_query_has_an_offset() -> None:
    assert redaction_additive._requoted_offsets("a=1&", [4]) == ({4: 3}, 3)


def test_keys_made_equal_are_numbered() -> None:
    policy = _policy(r'"pin": "\w+"')
    output = {"a\nsk-abcdefgh": 1, "a\nsk-ijklmnop": 2, "a\nghp_abcdefghijkl": 3}
    assert policy.process_output(output, redact=True)["result"] == {
        "a\n[REDACTED]": 1,
        "a\n[REDACTED] (2)": 2,
        "a\n[REDACTED] (3)": 3,
    }


# ================================================ against what it was before = #

_PATTERNS = [
    r"(?-i:ACME-[A-Z]{8})",
    r"(?-i:PIN:[A-Z0-9]{6})",
    r"https://int\.test/\S+",
    r'"pin": "[^"]+"',
    r"\bzeta \w+ omega\b",
    r"<k>[^<]*</k>",
    r"\U0001f600\w+",
    r"(?m)^NOTE \w+$",
]
#: Texts that a pattern withholds, and the part that must not be seen.
_SECRETS = {
    "ghp_aaaaBBBBccccDDDD": "aaaaBBBB",
    "sk-abcdefgh": "abcdefgh",
    "ACME-QWERTYUI": "QWERTYUI",
    "PIN:QWE123": "QWE123",
    "https://int.test/Abc": "Abc",
    '"pin": "wombat"': "wombat",
    "zeta kiwi omega": "kiwi",
    "<k>lima</k>": "lima",
    "\U0001f600tango": "tango",
    "password = sierra": "sierra",
    'password="uniform"': "uniform",
    "token\tvictor": "victor",
    "NOTE yankee": "yankee",
}
_OTHER = [
    *("Title: foo", "a:b", "C++", "caf\u00e9", "%41%2b", "&", "=", "+", "# H", "\\"),
    *("'", '"', "?q=", ").", "", " ", "https://a.test", "https://a.test/?v=1"),
    *('<a href="https://a.test/w?v=1">', "[REDACTED]", "%5BREDACTED%5D", "\\n"),
]
_JOINERS = ["\n", "\r\n", "\t", "\u00a0", "\n\n", " ", " ", '"', "/", ""]


def _only_adds_markers(before: str, after: str) -> bool:
    """Is ``after`` ``before`` with some stretches replaced by the marker?"""
    first, *middle = after.split("[REDACTED]")
    if not middle:
        return after == before
    last = middle.pop()
    at = len(first)
    if not before.startswith(first):
        return False
    for kept in middle:
        found = before.find(kept, at)
        if found < 0:
            return False
        at = found + len(kept)
    return before.endswith(last) and at <= len(before) - len(last)


def _entries(value: Any) -> int:
    if isinstance(value, dict):
        return len(value) + sum(map(_entries, value.values()))
    return 1 + sum(map(_entries, value)) if isinstance(value, list) else 1


def test_random_results_only_gain_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the new step the output is what it was before. With it, nothing
    comes back, an object stays one with all its entries, no marker is cut, and
    what plain text would not show is not shown."""
    rng = random.Random(482)
    policy = _policy(*_PATTERNS)
    old = _policy(*_PATTERNS)
    monkeypatch.setattr(old, "_escaped_spans", lambda raw, **options: [])
    changed = 0
    for _ in range(400):
        pieces = []
        for _ in range(rng.randrange(1, 6)):
            pool = list(_SECRETS) if rng.random() < 0.4 else _OTHER
            pieces += [rng.choice(_JOINERS), rng.choice(pool)]
        text = "".join(pieces)
        nested = _nested(text, rng.randrange(3))
        output = rng.choice(
            [{"hint": nested}, {nested: 1}, [nested, {"b": nested}], {"a": {nested: 2}}]
        )
        source = json.dumps(output, indent=2)
        for json_text in (True, False):
            before = old.redact_secrets(source, json_text=json_text)
            after = policy.redact_secrets(source, json_text=json_text)
            assert _only_adds_markers(before, after), ascii(output)
            changed += before != after
        was = old.process_output(output, redact=True)["result"]
        now = policy.process_output(output, redact=True)["result"]
        if not isinstance(was, str):
            assert type(now) is type(was) and _entries(now) == _entries(was)
        seen = json.dumps(now, ensure_ascii=False)
        assert "REDACTED" not in re.sub(r"\[REDACTED\]|%5BREDACTED%5D", "", seen)
        plain = policy.redact_secrets(text)
        for secret in _SECRETS.values():
            if secret in text and secret not in plain:
                assert secret not in seen, ascii(output)
    assert changed > 150


def test_a_diagnostic_only_gains_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    rng = random.Random(4820)
    pool = [*_SHAPED_TOKENS, *_SECRETS, *_OTHER]
    texts = []
    for _ in range(300):
        words = (rng.choice(_JOINERS) + rng.choice(pool) for _ in range(4))
        texts.append(_nested("".join(words), rng.randrange(1, 3)))
    now = [sanitize_auth_diagnostic(text, max_length=None) for text in texts]
    monkeypatch.setattr(auth, "escaped_spans", lambda raw, rules: [[]])
    was = [sanitize_auth_diagnostic(text, max_length=None) for text in texts]
    assert all(map(_only_adds_markers, was, now))
    assert sum(map(str.__ne__, was, now)) > 10


# ==================================================================== cost = #


@pytest.mark.parametrize(
    "unit",
    [
        "\\nsk-abcdefgh ",
        "https://a.test/?v=1\\nsk-abcdefgh&b=%41 ",
        "\\nsk-abcdefgh",
        "\\",
        "\\ud83d\\ude00",
        "[REDACTED]\\nPIN ab",
        "\\\\\\npassword=",
    ],
)
def test_the_views_take_linear_work(unit: str, monkeypatch: pytest.MonkeyPatch) -> None:
    policy = _policy(r"(?m)^PIN \w+$", r'"pin": "\w+"')

    def cost(text: str) -> int:
        counts = [0]
        monkeypatch.setattr(redaction_additive, "WORK", counts)
        policy.redact_secrets(text)
        sanitize_auth_diagnostic(text)
        return counts[0]

    for start in ("", "https://a.test/?v=1"):
        small, large = (cost(start + unit * count) for count in (500, 2_000))
        assert large < 5 * small


def _backslashes_beside_a_marker(count: int) -> str:
    return (
        r'{"a":"-----BEGIN\u0020PRIVATE KEY-----'
        + "\\" * count
        + '[REDACTED]-----END PRIVATE KEY-----"}'
    )


def test_a_run_of_backslashes_beside_a_marker_takes_linear_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The work count cannot see a regex that starts again at each backslash
    of a run, so this one is judged on CPU time. A shared host can run at half
    its speed for one size and not for the other. So the sizes are a factor of
    16 apart, where linear work grows about 14 times and that regex about 150
    times, and their samples take turns."""

    def costs(samples: int) -> tuple[list[float], list[float]]:
        taken: tuple[list[float], list[float]] = [], []
        for _ in range(samples):
            for count, times in zip((1_000, 16_000), taken, strict=True):
                text = _backslashes_beside_a_marker(count)
                started = time.thread_time()
                sanitize_auth_diagnostic(text, max_length=None)
                times.append(time.thread_time() - started)
        return taken

    real = costs(5)
    assert not grew_nonlinearly(*real, limit=48), real
    name = "_CONTROL_ESCAPE_RE"
    monkeypatch.setattr(redaction_additive, name, re.compile(r"\\+[bfnrt]"))
    slow = costs(1)
    assert grew_nonlinearly(*slow, limit=48), slow


def test_a_fixed_shape_needs_no_usable_operator_pattern() -> None:
    """All configured patterns are invalid: the built-in shapes still apply."""
    policy = _policy()
    policy._policy.redaction.patterns = ["("]
    policy._compile_redaction_patterns()
    assert policy._redaction_regexes == []
    text = json.dumps({"t": "id\nAKIAIOSFODNN7EXAMPLZ"})
    assert "AKIAIOSFODNN7EXAMPLZ" not in policy.redact_secrets(text)


# ============================================= what a match leaves in place = #


def test_the_backslash_of_a_quote_after_a_match_stays() -> None:
    """The match in the decoded text ends with the backslash that escapes the
    quote after it. Without that backslash the inner document does not parse."""
    inner = json.dumps({"t": 'a "cl\u00e9 quokka" b'}, ensure_ascii=False)
    out = _policy(r"cl\u00e9 [^\s\"]+").redact_secrets(json.dumps({"t": inner}))
    assert json.loads(json.loads(out)["t"]) == {"t": 'a "[REDACTED]" b'}


def test_an_escape_beside_a_marker_is_no_value() -> None:
    """The `t` of `\\t` is not a letter of a value."""
    text = json.dumps({"t": "note:\n[REDACTED]\t "})
    assert _policy(r"\[REDACTED\]\s+").redact_secrets(text) == text


def test_an_escape_that_the_url_rule_encoded_is_no_value() -> None:
    """Nor are the characters of `%5Cn`, which the URL rule printed for `\\n`."""
    text = json.dumps({"t": "see https://a.test/?a=1&PIN12\n&b=2 ok"})
    out = _policy(r"PIN\d+", r"PIN\d+\n").redact_secrets(text)
    assert json.loads(out) == {"t": "see https://a.test/?a=1&[REDACTED]%5Cn=&b=2 ok"}


@pytest.mark.parametrize(
    ("patterns", "text", "want"),
    [
        # The input is a document. The first pattern's marker breaks it, so the
        # strings can only be told apart in the input.
        (
            (r'"n": \d+', r'\nPIN", "\w+'),
            r'{"n": 1, "t": ["a\nPIN", "quokka b"]}',
            '{"n": [REDACTED], "t": ["a[REDACTED]", "[REDACTED] b"]}',
        ),
        # The input is no document: JSON has no `\q`. The URL rule drops the
        # fragment, so the strings can only be told apart in the output.
        (
            (r'\nPIN", "\w+',),
            r'{"u": "https://a.test/#\q", "t": ["a\nPIN", "quokka b"]}',
            '{"u": "https://a.test/", "t": ["a[REDACTED]", "[REDACTED] b"]}',
        ),
    ],
    ids=["document before", "document after"],
)
def test_a_match_over_two_strings_leaves_what_is_between_them(
    patterns: tuple[str, ...], text: str, want: str
) -> None:
    assert _policy(*patterns).redact_secrets(text) == want


def test_without_recorded_edits_the_result_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The matches in the input cannot be carried to the output then, so the
    output is read for them. The password moves everything after it."""
    real = policy_module._sanitize_base

    def unrecorded(text: str) -> str:
        out = real(text)
        record = auth._URL_TAIL_RECORD.get()
        assert record is not None and record.base_edits is not None
        record.base_edits = None
        return out

    monkeypatch.setattr(policy_module, "_sanitize_base", unrecorded)
    text = json.dumps({"p": "password=hunter22-hunter22", "t": 'a "pin": "quokka" b'})
    out = _policy(r'"pin": "\w+"').redact_secrets(text)
    assert json.loads(out) == {
        "p": "password= [REDACTED]",
        "t": 'a "pin": "[REDACTED]" b',
    }
