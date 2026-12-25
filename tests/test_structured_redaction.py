"""Structured results keep their data through redaction, and redaction never
raises (Consiliency/pmcp#410, #290, #409, #502). Every value is invented."""

from __future__ import annotations

import json
import random
import re
from typing import Any
from urllib.parse import unquote

import pytest

from pmcp.auth import redact_auth_url, sanitize_auth_diagnostic
from pmcp.policy.policy import DEFAULT_REDACTION_PATTERNS, PolicyManager
from pmcp.secret_registry import (
    keep_every_entry,
    redact_registered_in,
    redact_registered_in_place,
    register_secret_value,
)
from pmcp.types import InvokeOutput

BIG = 10**8


def _policy() -> PolicyManager:
    policy = PolicyManager()
    policy._policy.limits.max_output_bytes = BIG
    return policy


def _result(output: Any, *, redact: bool = True) -> Any:
    return _policy().process_output(output, redact=redact)["result"]


def _nested(text: str, depth: int) -> str:
    """``text`` inside ``depth`` JSON documents, each the text of the next."""
    for _ in range(depth):
        text = json.dumps({"text": text})
    return text


def _unnested(text: str, depth: int) -> str:
    for _ in range(depth):
        text = json.loads(text)["text"]
    return text


# ================================================== redaction never raises = #

_ODD = ["\ud800", "\udc00", "\ud83d\ude00", "\ud800x\udfff", "\U0001f600"]
_ODD_PLACES = [
    "note {}",
    "https://a.test/?q=x{}&token=abcd1234",
    "https://a{}.test/?q=1",
    "https://a.test/{}?q=1",
    "https://a.test/?{}=1#{}",
    "password=x{}",
    "Authorization: Basic {}abc",
]


@pytest.mark.parametrize("place", _ODD_PLACES)
@pytest.mark.parametrize("odd", _ODD, ids=ascii)
def test_a_lone_surrogate_never_raises(odd: str, place: str) -> None:
    """A downstream can send `"\\ud800"`. `quote` and `encode` raised on the
    character it decodes to, so a successful call came back as an error."""
    text = place.replace("{}", odd)
    outputs = [
        sanitize_auth_diagnostic(text),
        _policy().redact_secrets(text),
        redact_auth_url(text),
    ]
    for redact in (True, False):
        for depth in range(5):
            leaf = _nested(text, depth)
            outputs.append(_result(leaf, redact=redact))
            _result({"t": leaf, leaf: 1}, redact=redact)
    for output in outputs:
        assert isinstance(output, str)
        output.encode("utf-8")
    assert "abcd1234" not in "".join(outputs[:3])


@pytest.mark.parametrize("limit", [30, 150, 10_000])
def test_a_reply_holding_a_lone_surrogate_can_be_sent(limit: int) -> None:
    """The model gateway.invoke answers with refuses such a character in
    ``summary``, and the wire refuses it everywhere."""
    for output in ("x\ud800" * 60, {"t": "x\ud800" * 60}):
        done = _policy().process_output(output, max_bytes=limit)
        reply = InvokeOutput(
            tool_id="a::b",
            ok=True,
            result=done["result"],
            truncated=done["truncated"],
            summary=done["summary"],
            raw_size_estimate=done["raw_size"],
        )
        json.dumps(reply.model_dump(), indent=2, allow_nan=False).encode("utf-8")
        assert _policy().output_fits(done["result"], limit)


def test_text_with_an_encoding_is_not_changed() -> None:
    text = "caf\u00e9 \U0001f600 \u2028 \ufeff \x00"
    assert _result(text) == _result(text, redact=False) == text


def test_a_registered_value_is_withheld_around_a_surrogate() -> None:
    """Both spellings: the value as registered, lone surrogate included, and
    one that appears only once a split pair is joined."""
    register_secret_value("quokka\ud800wombat9")
    register_secret_value("numbat\U0001f600dingo9")
    text = "a quokka\ud800wombat9 b numbat\ud83d\ude00dingo9 c"
    want = "a [REDACTED] b [REDACTED] c"
    assert sanitize_auth_diagnostic(text) == want
    assert _result(text) == _result(text, redact=False) == want


@pytest.mark.parametrize("redact", [True, False])
def test_very_deep_nesting_keeps_its_outer_levels(redact: bool) -> None:
    deep: Any = "password=hunter2"
    for _ in range(20_000):
        deep = {"a": deep, "k": 1}
    out = _result(deep, redact=redact)
    assert out["k"] == out["a"]["a"]["k"] == 1
    assert "hunter2" not in json.dumps(out)


def test_nan_and_a_large_flat_result_come_through() -> None:
    assert str(_result({"n": float("nan")})["n"]) == "nan"
    rows = [{"id": n, "price": 9.99, "page": 2} for n in range(5_000)]
    assert _result(rows) == rows


# ================================== a URL ends where its JSON string breaks = #

#: Ordinary text whose URL runs into a JSON escape once it is serialized.
UNCHANGED = [
    "Link: https://a.test/w?v=1\nTitle: foo",
    "- [a](https://a.test/w?v=1)\n- [b](https://b.test/w?v=2)\n",
    "https://a.test/w?v=1\r\nhttps://b.test/w?page=2&z=a:b\nhttps://c.test/\tdone",
    "https://a.test/?q=caf\u00e9&b=\U0001f600 menu",
    "https://a.test/?v=1\u00a0price: 9.99\u2028id=7",
    "https://a.test/x\n- item\n## Heading",
    'https://a.test/?v=1\t100% C++ & a=b&&c "q"',
    "https://a.test/?p=1\nC:\\Users\\bob x",
    "https://a.test/?v=1\nbob@example.test",
    "https://a.test/?v=1\n",
]


@pytest.mark.parametrize("depth", range(4))
@pytest.mark.parametrize("text", UNCHANGED)
def test_text_after_a_url_comes_through(text: str, depth: int) -> None:
    out = _result({"t": _nested(text, depth), "code": 404})
    assert isinstance(out, dict)
    assert _unnested(out["t"], depth) == text


def _as_main(output: Any, policy: PolicyManager | None = None) -> Any:
    """``output`` as the rules print it, with nothing put back."""
    text = json.dumps(output, indent=2)
    return json.loads((policy or _policy()).redact_secrets(text))


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("a:b+c x", "a%3Ab%20c x"),
        ("a:b&c x", "a%3Ab&c= x"),
        ("a:b&&c=1 x", "a%3Ab&c=1 x"),
        ("a:%c3%a9 x", "a%3A%C3%A9 x"),
        ("# Heading", " Heading"),
    ],
)
def test_a_line_the_url_rule_lost_a_character_of_stays_as_it_printed_it(
    line: str, shown: str, depth: int
) -> None:
    """A `+`, a `#`, an empty parameter, the case of an escape: what the rule
    printed does not spell the line. The lines around it come back."""
    text = f"https://a.test/?v=1\nhttps://b.test/w\n{line}\nEnd: x"
    output = {"t": _nested(text, depth)}
    broken = "%5C" * 2**depth + "n"
    want = _nested(f"https://a.test/?v=1\nhttps://b.test/w@@{shown}\nEnd: x", depth)
    assert _result(output) == {"t": want.replace("@@", broken)}


def test_a_line_with_a_dropped_fragment_stays_as_the_url_rule_printed_it() -> None:
    out = _result({"t": "https://a.test/?v=1\na:b\nsee:c#h x"})
    assert out == {"t": "https://a.test/?v=1\na:b%5Cnsee%3Ac x"}


def test_an_escaped_ampersand_in_a_nested_url_comes_through() -> None:
    """Go's encoder writes `&` as `\\u0026`, so a page link in the text of a
    result reads `?page=2\\u0026size=5`."""
    text = r'{"next": "https://api.test/x?page=2\u0026size=5 ", "n": 1}'
    assert _result({"text": text}) == {"text": text}


@pytest.mark.parametrize("depth", range(4))
@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("https://a.test/?token=hunter22\nTitle: x", "hunter22"),
        ("https://a.test/?code=hunter22&v=1\nTitle: x", "hunter22"),
        ("https://a.test/?v=1\nfoo&token=hunter22 x", "hunter22"),
        ("https://a.test/?v=1\nfoo&key=hunter22 x", "hunter22"),
        ("https://a.test/?v=1\nhttps://b.test/?token=hunter22\nx", "hunter22"),
        ("https://a.test/?v=1\npassword: hunter22", "hunter22"),
        ("https://a.test\nuser:hunter22@b.test/ x", "hunter22"),
        ("https://a.test/x\n#hunter22 x", "hunter22"),
        ("https://a.test/?q=caf\u00e9&token=hunter22 x", "hunter22"),
        ("https://a.test/?q=1\n%FF%FEhunter: x", "%FF"),
    ],
)
def test_what_was_withheld_after_a_url_stays_withheld(
    text: str, secret: str, depth: int
) -> None:
    assert secret not in json.dumps(_result({"t": _nested(text, depth)}))


#: Withheld on their own, by a default pattern, an operator's, the base rules or
#: a shape rule. `Passcode:0000` is an operator's too; read as a host and a port,
#: its value is dropped.
_OPERATOR_PATTERNS = [
    r"(?-i:ACME-[A-Z]{8})",
    r"(?-i:PIN:[A-Z0-9]{6})",
    r"Passcode:\d+",
    r"https://int\.test/\S+",
]
_WITHHELD_ALONE = [
    "ghp_aaaaBBBBccccDDDD",
    "sk-svcacct-QwErTyUi-AsDfGhJk",
    "ACME-QWERTYUI",
    "Passcode:0000",
    "PIN:QWE123",
    "https://int.test/Abc",
    "https://User:Pw77@b.test/x",
    "tenant_id=Quokka77",
    "BNVOQ9Al+x7Kp2QzR=",
    "qZ8vK2mN5pX7wR3tLd9",
]
_BREAKS = ["\n", "\r\n", "\t", "\u00a0", "\n\n"]


def _operator_policy() -> PolicyManager:
    policy = _policy()
    policy._policy.redaction.patterns = [
        *DEFAULT_REDACTION_PATTERNS,
        *_OPERATOR_PATTERNS,
    ]
    policy._compile_redaction_patterns()
    return policy


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize("line_break", _BREAKS, ids=ascii)
@pytest.mark.parametrize("secret", _WITHHELD_ALONE)
def test_a_secret_after_a_bare_host_never_shows_its_spelling(
    secret: str, line_break: str, depth: int
) -> None:
    """The URL rule reads the word as part of the host: it lower-cases it and
    drops `:0000`. No other rule then knows it, so it must stay that way."""
    policy = _operator_policy()
    assert secret not in policy.redact_secrets(f"a {secret} b")
    for text in (
        f"https://a.test{line_break}{secret}",
        f"see https://A.test{line_break}{secret} and more",
    ):
        output = {"t": _nested(text, depth)}
        shown = policy.process_output(output, redact=True)["result"]
        assert secret not in json.dumps(shown)
        assert "0000" not in json.dumps(shown)


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize("line_break", _BREAKS, ids=ascii)
@pytest.mark.parametrize("secret", _WITHHELD_ALONE)
@pytest.mark.parametrize(
    "url", ["https://a.test/x", "https://a.test/?v=1", "https://a.test/?q=caf\u00e9&b"]
)
def test_a_line_that_a_rule_would_change_is_not_respelled(
    url: str, secret: str, line_break: str, depth: int
) -> None:
    """The rules read `PIN%3AQWE123`, which they do not know. It must not come
    back as `PIN:QWE123`. The text rules' own output is the bound: a spelling
    shows only if it showed before anything was put back."""
    policy = _operator_policy()
    output = {"t": _nested(f"{url}{line_break}{secret}, x", depth)}
    before = policy.redact_secrets(json.dumps(output, indent=2))
    shown = policy.process_output(output, redact=True)["result"]
    text = shown if isinstance(shown, str) else json.dumps(shown)
    if secret not in before:
        assert secret not in text


def test_a_benign_line_beside_a_withheld_one_comes_through() -> None:
    policy = _operator_policy()
    text = "https://a.test/?v=1\nTitle: foo\nhttps://b.test/?v=1\nPIN:QWE123\nEnd: x"
    out = policy.process_output({"t": text}, redact=True)["result"]["t"]
    assert out.startswith("https://a.test/?v=1\nTitle: foo\nhttps://b.test/?v=")
    assert "QWE123" not in out


def test_text_read_as_part_of_a_host_stays_as_the_url_rule_left_it() -> None:
    assert _result({"t": "https://a.test\nTitle: Foo"}) == {
        "t": "https://a.test\ntitle Foo"
    }


#: Text of which a rule knows the original only: read as serialized, or
#: decoded too often, it is not matched. With and without a `+`, which the URL
#: rule loses.
_RAW_ONLY = [
    (None, "CORP\\token={}"),
    (None, "C:\\new\\token:{}"),
    (None, "token={}"),
    (r'"(?:hint|text)":.*PIN:\S{8}', "PIN:{} end"),
    (r"(?m)^KEY-[A-Za-z0-9+:/]{8}$", "KEY-{}"),
    (r"CORP\\\w+:\S+", "CORP\\alice:{}"),
]


@pytest.mark.parametrize("depth", range(3))
@pytest.mark.parametrize("line_break", _BREAKS, ids=ascii)
@pytest.mark.parametrize("value", ["Quo7+x/9", "Quo7:x/9"])
@pytest.mark.parametrize(("pattern", "form"), _RAW_ONLY)
def test_a_rule_reads_the_text_exactly_as_it_was(
    pattern: str | None, form: str, value: str, line_break: str, depth: int
) -> None:
    """In a value, in a document inside one, and in a key: the line stays as
    the rules printed it, its line break included."""
    policy = _policy()
    if pattern is not None:
        policy._policy.redaction.patterns = [*DEFAULT_REDACTION_PATTERNS, pattern]
        policy._compile_redaction_patterns()
    if form.startswith("KEY-") and not line_break.endswith("\n"):
        line_break += "x\n"  # `^` matches after a line feed only
    text = _nested(f"https://a.test/w?v=1{line_break}{form.format(value)}", depth)
    outputs: list[Any] = [{"hint": text}, {"t": _nested(text, 1)}]
    if "hint" not in (pattern or ""):
        outputs.append({text: 1})
    for output in outputs:
        source = json.dumps(output, indent=2)
        printed = policy.redact_secrets(source)
        shown = policy.redact_secrets(source, json_text=True)
        assert value not in printed and "Quo7+" not in shown
        if pattern and line_break == "\u00a0" and "[REDACTED]" in printed:
            continue  # a shape rule took the word the pattern looks for
        last_line = printed[max(0, printed.rfind("%5Cn")) :]
        assert shown.endswith(last_line)


@pytest.mark.parametrize(
    ("secret", "shown"),
    [
        ("sid\nabc", "\nsid%5Cnabc"),
        ("https://User:Pw77@b.test/x", "%5Cnhttps%3A//User%3APw77%40b.test/x"),
        ("token\nzz", "%5Cntoken%5Cn[REDACTED]"),
        ("code:abc", "%5Cncode%3Aabc"),
    ],
    ids=["base", "additive", "default pattern", "any"],
)
def test_each_kind_of_rule_is_asked(secret: str, shown: str) -> None:
    """In a key, where one kind of rule alone sees each of the first three. The
    default pattern also withholds its word (Consiliency/pmcp#482)."""
    out = _result({f"https://a.test/w?v=1\n{secret}": 1})
    assert out == {f"https://a.test/w?v=1{shown}": 1}


def test_the_rules_are_also_asked_in_their_order() -> None:
    """The additive rules know this one only as the URL rule prints it."""
    secret = "https://b.test/w?v=1https://User:Pw77@c.test/x"
    assert "Pw77" not in _policy().redact_secrets(secret)
    output = {
        "t": f"https://a.test/w?v=1\n\n{secret}",
        f"https://a.test/?v=1\n{secret}": 1,
    }
    assert "User:Pw77@" not in json.dumps(_result(output))


def _decodes_to(printed: str, shown: str) -> bool:
    """Is ``shown`` ``printed`` with some of its percent escapes decoded once?
    A quote may also have got the backslashes back that escape it
    (Consiliency/pmcp#290)."""
    places = {0}
    for token in re.findall(r"%[0-9A-F]{2}|.", printed, re.DOTALL):
        after = set()
        for at in places:
            for form in {token, unquote(token)}:
                if shown.startswith(form, at):
                    after.add(at + len(form))
            if token == '"' and (escape := re.compile(r'\\+"').match(shown, at)):
                after.add(escape.end())
        places = after
    return len(shown) in places


def test_only_what_the_rules_printed_comes_back() -> None:
    """Every character of a structured result that the rules did not print is
    one of their own percent escapes, decoded."""
    rng = random.Random(410)
    pieces = [
        *_WITHHELD_ALONE,
        *("Quo7+x/9", "CORP\\token=Quo7+x/9", "C:\\new\\t:Q+z", "PIN:Quo7+x/9"),
        *("Title: foo", "a:b", "C++", "caf\u00e9", "\U0001f600", "%41%2b", "&", "&&"),
        *("=", "+", "#", "## H", "\\", '"', 'password="x9yzq"', "?q=", "'", ")."),
        *("https://a.test", "https://A.test/x", "https://a.test/?v=1", " ", " ", ""),
    ]
    policy = _operator_policy()
    decoded = 0
    for _ in range(1500):
        texts = []
        for _ in range(2):
            text = "https://a.test/w?v=1"
            for _ in range(rng.randrange(1, 7)):
                text += rng.choice([*_BREAKS, "", "&"]) + rng.choice(pieces)
            texts.append(_nested(text, rng.randrange(3)))
        output = rng.choice([{"hint": texts[0]}, {texts[0]: 1}, {"a": texts, "n": 7}])
        source = json.dumps(output, indent=2)
        printed = policy.redact_secrets(source)
        shown = policy.redact_secrets(source, json_text=True)
        assert _decodes_to(printed, shown), ascii(output)
        decoded += printed != shown
    assert decoded > 300


@pytest.mark.parametrize(
    ("before", "shown"),
    [
        ("Bearer hunter22", "Bearer [REDACTED]"),
        ("password=hunter22", "password= [REDACTED]"),
        ("ghp_aaaabbbbcccc", "[REDACTED]"),
        ("qZ8vK2mN5pX7wR3tLd9", "[REDACTED]"),
    ],
)
def test_a_redaction_before_the_url_moves_what_is_put_back(
    before: str, shown: str
) -> None:
    out = _result({"t": f"{before} https://a.test/w?v=1\nTitle: foo\ta:b"})
    assert out == {"t": f"{shown} https://a.test/w?v=1\nTitle: foo\ta:b"}


def test_what_a_later_rule_replaced_is_not_put_back() -> None:
    """The pattern knows the URL rule's spelling, and takes a piece with it."""
    policy = _policy()
    policy._policy.redaction.patterns = [r"%3AQuokka\d", r"id%3D\d+"]
    policy._compile_redaction_patterns()
    output = {"t": "https://a.test/w?v=1\nTitle:Quokka7;id=77;a:b x"}
    out = policy.process_output(output, redact=True)["result"]
    assert out == {"t": "https://a.test/w?v=1\nTitle[REDACTED];[REDACTED];a:b x"}


def test_a_result_that_does_not_parse_is_left_as_it_was() -> None:
    """Consiliency/pmcp#483 is on hold: beside a redaction, the tail of a URL
    that a quote ends is not restored. The result is then no document, so no
    rule can read its strings, and nothing else in it is put back either."""
    output = {
        "t": '<a href="https://a.test/w?v=1">x</a> https://b.test/?v=1\nTitle: foo',
        "password": "hunter22",
    }
    out = _result(output)
    assert out == _policy().redact_secrets(json.dumps(output, indent=2))
    assert "w?v=1%5C" in out and "%5CnTitle%3A foo" in out
    assert "hunter22" not in out


def test_text_that_is_not_a_structured_result_is_redacted_as_before() -> None:
    text = json.dumps({"t": UNCHANGED[0]})
    assert "v=1%5CnTitle%3A foo" in _result(text)
    assert "v=1%5CnTitle%3A foo" in _policy().redact_secrets(text)
    assert "v=1%5CnTitle%3A foo" in sanitize_auth_diagnostic(text)


def test_respelling_does_linear_work(monkeypatch: pytest.MonkeyPatch) -> None:
    from pmcp import redaction_additive

    def cost(output: Any) -> int:
        counts = [0]
        monkeypatch.setattr(redaction_additive, "WORK", counts)
        _result(output)
        return counts[0]

    for unit in ("a:b\n", "&", "%C3", "\\", "https://b.test/?v=1\n"):
        small, large = (
            cost({"t": "https://a.test/?v=1\n" + unit * count})
            for count in (1_000, 4_000)
        )
        assert large < 5 * small, unit


def test_a_run_of_backslashes_is_only_tried_from_its_start() -> None:
    """The work count does not see a regex retry at every backslash of a long
    run, which takes quadratic time."""
    from pmcp.auth import _JSON_ESCAPE_RE

    for run in ("\\" * 5 + "n", "\\" * 5 + "u0041"):
        assert _JSON_ESCAPE_RE.fullmatch(run)
        assert not any(_JSON_ESCAPE_RE.match(run, at) for at in range(1, 5))


# ================================= a quoted value leaves its quote escaped = #

_PATTERN_KEYS = [
    "api_key",
    "apikey",
    "password",
    "secret",
    "pwd",
    "passwd",
    "aws_secret",
    "aws_access",
]


@pytest.mark.parametrize("depth", range(4))
@pytest.mark.parametrize("key", _PATTERN_KEYS)
def test_a_quoted_value_leaves_a_document(key: str, depth: int) -> None:
    """The default pattern took the backslash before the opening quote, and
    the bare quote ended the string: the whole result became text."""
    for form in ('run {}="x9yzq" now', '{}: "x9yzq"', '{}="x9 yzq\\" t"'):
        text = _nested(form.format(key), depth)
        out = _result({"t": text, "page": 2, "code": 404})
        assert isinstance(out, dict)
        assert (out["page"], out["code"]) == (2, 404)
        inner = _unnested(out["t"], depth)
        assert "[REDACTED]" in inner and "yzq" not in inner


@pytest.mark.parametrize("key", _PATTERN_KEYS)
def test_a_value_before_a_quote_leaves_a_document(key: str) -> None:
    out = _result({"t": f'say "{key}=x9yzq" ok', "d": _nested(f"{key}=x9yzq", 1)})
    assert out["t"] == f'say "{key}= [REDACTED]" ok'
    assert _unnested(out["d"], 1) == f"{key}= [REDACTED]"


def test_a_backslash_of_the_value_stays_withheld() -> None:
    """`x9yzq\\` before a quote: one backslash escapes the quote in the
    document, the value's own stays withheld."""
    out = _result({"t": 'say "password=x9yzq\\" ok'})
    assert out == {"t": 'say "password= [REDACTED]" ok'}


def test_a_key_withheld_beside_a_quoted_value_stays_withheld() -> None:
    """In a document that did not parse, the additive rules also read keys and
    bare numbers. Those redactions stand although the document parses now."""
    out = _result({"t": 'password="x9yzq"', "qZ8vK2mN5pX7wR3tLd9": 1})
    assert "qZ8vK2mN5pX7wR3tLd9" not in json.dumps(out)
    assert isinstance(out, dict)


# ================================== two redacted keys stay two entries ==== #


def test_two_redacted_keys_stay_two_entries() -> None:
    out = _result(
        {
            "ghp_aaaaaaaaaaaa": 1,
            "id": 7,
            "ghp_bbbbbbbbbbbb": 2,
            "in": {"key ghp_cccccccccccc": 3, "key ghp_dddddddddddd": 4},
            "ghp_eeeeeeeeeeee": 5,
        }
    )
    assert list(out.items()) == [
        ("[REDACTED]", 1),
        ("id", 7),
        ("[REDACTED] (2)", 2),
        ("in", {"key [REDACTED]": 3, "key [REDACTED] (2)": 4}),
        ("[REDACTED] (3)", 5),
    ]


def test_the_number_never_takes_a_real_key() -> None:
    out = _result(
        {"ghp_aaaaaaaaaaaa": 1, "ghp_bbbbbbbbbbbb": 2, "[REDACTED] (2)": "real"}
    )
    assert out == {"[REDACTED]": 1, "[REDACTED] (3)": 2, "[REDACTED] (2)": "real"}


def test_the_number_comes_from_the_position_alone() -> None:
    names = ["ghp_aaaaaaaaaaaa", "ghp_bbbbbbbbbbbb", "ghp_cccccccccccc"]
    results = [
        _result({name: n for n, name in enumerate(order)})
        for order in (names, names[::-1])
    ]
    assert results[0] == results[1]


def test_a_redacted_result_is_not_renumbered() -> None:
    once = _result({f"ghp_{n:012d}": n for n in range(3)})
    assert _result(once) == once


def test_keys_that_were_not_redacted_are_the_sources() -> None:
    assert _result({1: "a", "1": "b", "2": 3}) == {"1": "b", "2": 3}


def _registered_in_place(value: dict[Any, Any]) -> Any:
    value = dict(value)
    redact_registered_in_place(value)
    return value


@pytest.mark.parametrize("redact", [redact_registered_in, _registered_in_place])
def test_registered_keys_stay_separate_entries(redact: Any) -> None:
    """A key redaction did not change keeps its name wherever it stands."""
    register_secret_value("quokkawombat1")
    register_secret_value("8675309867")
    out = redact(
        {
            "quokkawombat1": 1,
            8675309867: 2,
            "[REDACTED] (2)": "real",
            "[REDACTED]": "own",
            "a": {"x quokkawombat1": 3, "x 8675309867": 4},
        }
    )
    assert list(out.items()) == [
        ("[REDACTED] (3)", 1),
        ("[REDACTED] (4)", 2),
        ("[REDACTED] (2)", "real"),
        ("[REDACTED]", "own"),
        ("a", {"x [REDACTED]": 3, "x [REDACTED] (2)": 4}),
    ]


def test_registered_keys_stay_separate_in_a_result() -> None:
    register_secret_value("quokkawombat1")
    register_secret_value("numbatdingo22")
    out = _result({"quokkawombat1": 1, "numbatdingo22": 2}, redact=False)
    assert out == {"[REDACTED]": 1, "[REDACTED] (2)": 2}


def test_many_equal_keys_are_numbered_in_linear_time() -> None:
    count = 20_000
    entries = [("[REDACTED]", n, False) for n in range(count)]
    entries += [(f"[REDACTED] ({n})", -n, True) for n in range(2, count)]
    out = keep_every_entry(entries)
    assert len(out) == len(entries) and out["[REDACTED] (2)"] == -2
