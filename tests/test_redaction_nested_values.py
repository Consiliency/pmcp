"""Values that stand encoded inside another value: a URL in a query value,
percent-encoded any number of times, and white space that JSON text spells as
an escape after a keyword. Each is read as its plain form is.

Every withheld case runs on the four public surfaces at JSON-escape depths 0-2,
beside ordinary links and texts that must come out as the frozen pre-additive
redactor prints them. Every value is invented.
"""

from __future__ import annotations

import json
import random
from collections.abc import Callable
from urllib.parse import quote, unquote

import pytest

import pmcp.redaction_additive as A
from pmcp.auth import sanitize_auth_diagnostic
from pmcp.policy.policy import PolicyManager
from tests.test_redaction_478_escaped import DEPTHS, SURFACES, E, P, dumps

#: One plain word and one value with a credential's shape: the rules for a name
#: must not depend on the value.
VALUES = ["quokka", "fakeQuokka9"]


def _encoded(text: str, times: int) -> str:
    for _ in range(times):
        text = quote(text, safe="")
    return text


# ============================================ a URL in a query value ========= #

OUTER = [
    "/go?page=2&to={}&size=10",
    "https://h.test/go?page=2&to={}&size=10",
    "HTTPS://h.test/go?page=2&to={}&size=10",
    "wss://h.test/go?page=2&to={}&size=10",
    "//h.test/go?page=2&to={}&size=10",
]
INNER = [
    "https://b.test/f?a=1&{}={}",
    "/f?{}={}&a=1",
    "https://b.test?{}={}",
    # a URL that is the whole query of another one
    "/proxy?https://b.test/f?{}={}",
    "https://p.test/?https://b.test/f?{}={}&a=1",
    "/proxy?/f?{}={}",
    "//p.test/?//b.test/f?{}={}",
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("times", range(6))
@pytest.mark.parametrize("name", ["sig", "X-Amz-Signature", "api.key"])
def test_a_named_value_is_withheld_however_often_it_is_encoded(
    name: str, times: int, depth: int
) -> None:
    for outer in OUTER:
        for inner in INNER:
            for value in VALUES:
                text = outer.format(_encoded(inner.format(name, value), times))
                for surface, run in SURFACES.items():
                    out = run(dumps(text, depth))
                    assert value not in out, (surface, text)
                    assert "page=2" in out and "size=10" in out, (surface, text)


@pytest.mark.parametrize("times", range(1, 6))
@pytest.mark.parametrize("name", ["token", "password", "client_secret", "db_password"])
def test_a_plain_secret_name_counts_in_an_encoded_url(name: str, times: int) -> None:
    for outer in OUTER:
        for inner in INNER:
            text = outer.format(_encoded(inner.format(name, "quokka"), times))
            for surface, run in SURFACES.items():
                out = run(text)
                assert "quokka" not in out, (surface, text)
                assert "page=2" in out and "size=10" in out, (surface, text)


def test_a_url_in_a_url_in_a_url_is_read_to_the_last_one() -> None:
    """Encoded once more at each level, as programs do, or not at all."""
    encoded = plain = "/f?sig=quokka"
    for _ in range(6):
        encoded = "/a?x=1&u=" + _encoded(encoded, 1)
        plain = "/a?u=" + plain
        for text in (encoded, plain, f"https://h.test{encoded}"):
            for surface, run in SURFACES.items():
                assert "quokka" not in run(text), (surface, text)


def test_a_neighbour_does_not_hide_a_named_value() -> None:
    """The fragment and the spaces of one URL do not end the query around it."""
    for first in ("https://a.test/#/home", "/s?q=red shoes", "/a?q=`x`", "ready?"):
        for times in (1, 2):
            inner = (
                f"/x?back={_encoded(first, 1)}&next={_encoded('/f?sig=quokka', times)}"
            )
            text = "/go?to=" + _encoded(inner, 1)
            for surface, run in SURFACES.items():
                assert "quokka" not in run(text), (surface, text)


@pytest.mark.parametrize("depth", DEPTHS)
def test_an_encoded_url_that_is_the_query_itself(depth: int) -> None:
    for host in ("https://p.test/", "/proxy", "wss://p.test/a"):
        for times in range(4):
            url = _encoded("https://b.test/f?sig=quokka", times)
            text = f"GET {host}?{url}\nnext line"
            for surface, run in SURFACES.items():
                out = run(dumps(text, depth))
                assert "quokka" not in out, (surface, text)
                # the base pass may spell the line break between them `%5Cn`
                assert "GET " in out and "next" in out and "line" in out, text
            harmless = f"GET {host}?{_encoded('https://b.test/f?page=2', times)}"
            assert "REDACTED" not in E(dumps(harmless, depth)), harmless


@pytest.mark.parametrize(
    "inner",
    [
        "/a?x=1#sig=quokka",  # after a `#`
        "ready?/a?sig=quokka",  # after a `?` that opens no query
        "https://b.test/(x)?sig=quokka",  # after an address that ends in a bracket
        "/a?x=1?sig=?quokka",  # a value that opens with a `?`
        "/a?" + "?x=1" * 9 + "?sig=quokka",  # far in
    ],
)
def test_where_the_query_of_an_inner_url_opens(inner: str) -> None:
    for times in (1, 2, 3):
        text = f"/go?to={_encoded(inner, times)}&size=10"
        for surface, run in SURFACES.items():
            out = run(text)
            assert "quokka" not in out and "size=10" in out, (surface, text)


def test_a_question_in_a_value_opens_no_query() -> None:
    """As in plain text: a `?` after a word without a `/` is prose."""
    text = f"/go?to={_encoded('is it ready?sig=1', 1)}&size=10"
    assert E(text) == P(text) == text


def test_an_unencoded_inner_url_loses_only_the_value() -> None:
    for run in SURFACES.values():
        out = run("/go?to=/docs%20a/b?token=quokka&size=10")
        assert "quokka" not in out
        assert "/go?to=/docs%20a/b?token=" in out and "size=10" in out


def test_a_value_is_judged_alone_and_with_what_follows() -> None:
    """A credential-shaped value before another URL, and one that holds a `?`."""
    for value in (
        "fakeQuokka9#z?u=https://c.test/",
        "fakeQuokka9;u=https://c.test/",
        "ab?cd9Quokka",
    ):
        for text in (f"/a?x=1&token.x={value}", f"/a?q=/b?token.x={value}"):
            assert A._holds_a_named_secret(_encoded(text, 1)), text


# ------------------------------------------------- URLs made from structure -- #


class _Urls:
    """Random URLs with a secret at a random place: relative and absolute ones,
    in a value, as a whole query, or right behind other text, with any number of
    `?`, `&`, `&amp;`, `;` and fragments. An address can stand right behind the
    secret."""

    HOSTS = ["/a", "/proxy", "https://b.test/f", "https://b.test", "//h.test/x", "wss://h.test/a", "HTTPS://h.test/a", "", "https://c.test/(x)", "a/b"]  # fmt: skip
    PLAIN = ["1", "red", "a/b", "x?y", "(z)", "what?", "a;b", "b=c", "", "x-y"]
    GLUED = ",https://c.test/"

    def __init__(self, seed: int) -> None:
        self.random = random.Random(seed)

    def url(self, depth: int, secret: str | None) -> str:
        """``secret`` is a pair. A URL without one can also have a fragment,
        and a `#` or a `;` between its pairs."""
        pick = self.random.choice
        count = self.random.randrange(1, 4)
        at = self.random.randrange(count) if secret else -1
        parts = []
        for i in range(count):
            here = secret if i == at else None
            if depth and self.random.random() < (0.8 if here else 0.3):
                url = _encoded(self.url(depth - 1, here), pick([0, 1, 1, 1, 2, 3, 4]))
                parts.append(pick(["to=", "u=", "next=", "", "q=?", "q=/s?"]) + url)
            elif here:
                here = pick(["", "", "amp;"]) + here
                parts.append(here + pick(["", "", "?z", "&z=1", ";z=1", self.GLUED]))
            else:
                name = pick(["page=", "q=", "id=", "ref=", "a?b=", "flag", "x?"])
                parts.append(name + pick(self.PLAIN))
        joiners = ["&"] if secret else ["&", "&", "?", ";", "#"]
        out = pick(self.HOSTS) + "?" + parts[0]
        for part in parts[1:]:
            out += pick(joiners) + part
        return out + pick(["", "", "#top"] if secret else ["", "#top", "#/r?a=1"])


def _former_reader(value: str, depth: int = 0) -> bool:
    """`_holds_a_named_secret` before it decoded a value to the end."""
    decoded = unquote(value)
    if "?" not in decoded or depth >= A._MAX_DECODE_DEPTH:
        return False
    return any(
        inner and (A._names_a_secret(key, inner) or _former_reader(inner, depth + 1))
        for _, query, _ in A._queries(decoded)
        for key, _, inner in (pair.partition("=") for pair in query.split("&"))
    )


def test_a_secret_in_a_random_url_is_withheld() -> None:
    urls = _Urls(645)
    for _ in range(1_000):
        name = urls.random.choice(["sig", "X-Amz-Signature", "sig[]", "api.key"])
        value = urls.random.choice(VALUES)
        pair = f"{name}={urls.random.choice(['', '', 'ab?'])}{value}"
        url = urls.url(urls.random.choice([1, 1, 2, 3]), pair)
        text = f"/go?page=2&to={_encoded(url, urls.random.randrange(1, 4))} end"
        for surface, run in SURFACES.items():
            out = run(text)
            assert value not in out and "end" in out, (surface, text)


def test_the_reader_finds_what_it_found_before() -> None:
    """Whatever surrounds it, and under names that count for some values only."""
    urls = _Urls(646)
    names = ["sig", "api.key", "token.x", "access_key", "credential", "hmac"]
    values = ["fakeQuokka9", "0a1b2c3d4e5f60718293a4b5c6d7e8f9"]
    found = more = 0
    for _ in range(6_000):
        depth = urls.random.choice([1, 2, 3])
        # Behind many a `?`, a value is read up to the next one only.
        opening = urls.random.choice(["", "ab?"]) if depth == 1 else ""
        pair = f"{urls.random.choice(names)}={opening}{urls.random.choice(values)}"
        url = urls.url(depth, pair)
        value = _encoded(url, urls.random.randrange(3))
        former, now = _former_reader(value), A._holds_a_named_secret(value)
        assert now or not former, value
        found += former
        more += now and not former
    assert found > 1_000 and more > 1_000


def test_what_is_still_encoded_after_the_bound_is_withheld() -> None:
    assert A._MAX_DECODE_DEPTH == 3
    for value in ("/f?page=2", "red shoes"):
        for times in range(4):
            text = f"/go?to={_encoded(value, times)}".replace(" ", "+")
            assert E(text) == P(text) == text
        for times in range(4, 12):
            text = f"/go?to={_encoded(value, times)}&size=10"
            assert E(text) == P(text) == "/go?to=[REDACTED]&size=10"


def test_a_fixed_number_of_decodings(monkeypatch: pytest.MonkeyPatch) -> None:
    """However deep the value is encoded."""
    calls: list[int] = []
    real = A.unquote

    def counted(text: str) -> str:
        calls.append(1)
        return real(text)

    monkeypatch.setattr(A, "unquote", counted)
    for times in (4, 40, 400):
        calls.clear()
        assert A._holds_a_named_secret("%" + "25" * times + "3F")
        assert len(calls) == A._MAX_DECODE_DEPTH + 1


#: Ordinary URLs, each put into another one, up to three times encoded.
LINKS = [
    "https://b.test/f?page=2&q=shoes",
    "/docs/intro?lang=en#top",
    "https://shop.test/p/123?ref=mail&utm_source=news",
    "https://b.test/a?tokenizer=bpe&max_tokens=512",
    "https://b.test/a?sort-key=price&token_type=bearer&expires=3600",
    "https://b.test/a?signed=true&design=blue&hmac=sha256&sign=leo",
    "https://b.test/a?credentials=include&access_key=readonly",
    "https://b.test/a?secretary=ann&passwordless=yes",
    "/items?id=5&filter[name]=x&t=10:30",
    "https://b.test/a?u=https://c.test/d?e=1",
    "https://b.test/docs/index.html",
    "mailto:ann@b.test?subject=hi",
    "what?no",
]


def _without_the_rules(monkeypatch: pytest.MonkeyPatch, texts: list[str]) -> list[str]:
    """What every surface makes of ``texts`` when neither rule finds anything:
    other rules, older ones, change some ordinary texts too."""
    with monkeypatch.context() as patch:
        patch.setattr(A, "_holds_a_named_secret", lambda value, **_: False)
        patch.setattr(A, "_keyword_word_spans", lambda view, layer: [])
        return [run(text) for text in texts for run in SURFACES.values()]


@pytest.mark.parametrize("link", LINKS)
def test_an_ordinary_nested_link_comes_out_as_before(
    link: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    texts = [
        dumps(outer.format(_encoded(link, times)), depth)
        for outer in OUTER
        for times in range(4)
        for depth in DEPTHS
    ]
    before = _without_the_rules(monkeypatch, texts)
    assert [run(text) for text in texts for run in SURFACES.values()] == before


def test_a_login_chain_is_kept() -> None:
    text = "https://b.test/item?id=5&lang=en"
    for host in ("https://idp.test/auth?redirect_uri=", "https://a.test/cb?next=", "/go?to="):  # fmt: skip
        text = host + _encoded(text, 1)
        assert "REDACTED" not in E(text) + P(text)


# =============================== a keyword and escaped white space =========== #

KEYWORDS = ["password", "secret", "secret_key", "secret-key", "SecretKey", "api_key", "apikey", "api-key", "db_password", "PASSWORD", "aws_secret", "token", "bearer"]  # fmt: skip
#: White space, as `json.dumps` spells it and as a `\\u` escape of any of it.
SPACES = ["\t", "\n", "\r\n", "\n\n", " \t", "\t  ", "\u00a0", "\u2003", "\f", "\v"]


def _spelled_with_codes(text: str) -> str:
    """``text`` in a JSON string, each space and control character as `\\uXXXX`."""
    return '"' + "".join(f"\\u{ord(c):04x}" if c.isspace() else c for c in text) + '"'


@pytest.mark.parametrize("keyword", KEYWORDS)
@pytest.mark.parametrize("space", SPACES, ids=ascii)
def test_the_word_after_a_keyword_is_withheld_in_json_text(
    keyword: str, space: str
) -> None:
    text = f"a {keyword}{space}quokka b"
    texts = [dumps(text, depth) for depth in range(4)]
    texts += [_spelled_with_codes(text), json.dumps(_spelled_with_codes(text))]
    for written in texts:
        for surface, run in SURFACES.items():
            assert "quokka" not in run(written), (surface, written)


@pytest.mark.parametrize("depth", DEPTHS)
def test_only_the_word_after_the_keyword_goes(depth: int) -> None:
    text = "name\tann\npassword\tquokka two\nnext\tline"
    want = "name\tann\npassword\t[REDACTED] two\nnext\tline"
    x: object = {"t": text, "n": 1}
    y: object = {"t": want, "n": 1}
    for _ in range(depth):
        x, y = {"t": json.dumps(x)}, {"t": json.dumps(y)}
    assert PolicyManager().process_output(x, redact=True)["result"] == y
    assert json.loads(E(json.dumps(x))) == y


def test_a_key_is_read_as_a_value_is() -> None:
    out = PolicyManager().process_output({"password\tquokka": 1}, redact=True)["result"]
    assert out == {"password\t[REDACTED]": 1}
    assert json.loads(E('{"password\\tquokka": 1}')) == out


def test_a_policy_with_its_own_patterns_does_not_switch_it_off() -> None:
    policy = PolicyManager()
    policy._policy.redaction.patterns = [r"\bACME[a-z]+"]
    policy._compile_redaction_patterns()
    result = policy.process_output({"t": "password\tquokka"}, redact=True)["result"]
    assert result == {"t": "password\t[REDACTED]"}
    # resource text: the configured patterns alone, as before
    assert policy.redact_configured_patterns('{"t": "password\\tquokka"}') == (
        '{"t": "password\\tquokka"}'
    )


#: Ordinary texts that keep every word inside JSON.
TEXTS = [
    "name\tvalue\nred\tblue",
    "Passwords\nare stored hashed.",
    "The secretary\nleft early.",
    "tokens\t1024\nmodel\tsmall",
    "tokenizer\nconfig",
    "password.\nThen log in.",
    "password,\tname,\tcity",
    "password?\nClick here.",
    "Field: password\n---\nField: name",
    "password\n- item one",
    "code\nfirst",
    "session\nended",
    "inside\nthe box",
    "secret_name\nprod",
    '{"title": "password", "type": "string"}',
    '{"required": ["password", "name"],\n"x": 1}',
    # the last part of a link is no keyword
    "Reset link: https://h.test/reset-password\nOpen it today.",
    "See https://h.test/docs/secret\tand the guide",
    # nor is a folder, whose backslash is no escape
    "C:\\app\\secret\\temp\\notes.txt",
    "\\\\srv\\api_key\\new",
]
#: Ordinary texts that lose something to an older rule.
ALTERED = [
    "password:\n",
    "https://h.test/account/forgot-password\n\nQuestions? Write to us.",
    "D:\\data\\password\\readme.md",
]


@pytest.mark.parametrize("text", TEXTS + ALTERED)
def test_an_ordinary_text_comes_out_as_before(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    texts = [dumps(text, depth) for depth in DEPTHS]
    before = _without_the_rules(monkeypatch, texts)
    assert [run(text) for text in texts for run in SURFACES.values()] == before


def test_ordinary_texts_keep_every_word() -> None:
    """In JSON text, where the base pass does not take the next word."""
    for text in TEXTS:
        x = {"t": text, "n": 1}
        assert PolicyManager().process_output(x, redact=True)["result"] == x
        assert json.loads(E(json.dumps(x))) == x


def test_a_folder_name_does_not_hide_the_next_keyword() -> None:
    for text in (
        "https://h.test/reset-password\nsecret\tquokka",
        "DOMAIN\\password\tquokka",
        "https://h.test/a?x=password\nquokka",
    ):
        for depth in (1, 2):
            for surface, run in SURFACES.items():
                assert "quokka" not in run(dumps(text, depth)), (surface, text)


# ==================================================================== cost = #

COSTLY: dict[str, Callable[[int], str]] = {
    "encoded query": lambda n: "/go?to=" + _encoded("/f?a=1&b=2&" * n, 3),
    "encoded percent": lambda n: "/go?to=" + "%25" * 4 * n + "3Fx",
    "queries in queries": lambda n: "/go?to=%2F" + "?u=/" * 3 * n,
    "a URL in each value": lambda n: f"/go?a={_encoded('/f?b=1', 1)}"
    + f"&a={_encoded('/f?b=1', 1)}" * n,
    "URLs as queries": lambda n: "/go?to=%2F" + "?https://h/a" * n + "?q=1",
    "pairs in one value": lambda n: "/go?to=%2F" + "?access_key=red" * n,
    "marks that open none": lambda n: "/go?to=%2F" + "(?a" * 4 * n,
    "queries in one value": lambda n: "/go?to=%2F" + "?q=%zz" * n,
    "many short links": lambda n: f"/go?to={_encoded('/f?a=1', 3)} " * n,
    "keywords": lambda n: '"' + "password\\n" * n + '"',
    "keywords and words": lambda n: '"' + "password\\tquokka " * n + '"',
    "one keyword, many breaks": lambda n: '"password' + "\\n" * 5 * n + '"',
    "links": lambda n: '"' + "https://h.test/password\\nabc " * n + '"',
    "one long key": lambda n: '"\\n' + "a" * 10 * n + 'password\\tquokka"',
}


@pytest.mark.parametrize("name", COSTLY)
def test_nested_values_take_linear_work(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = PolicyManager()

    def cost(count: int) -> int:
        text = COSTLY[name](count)
        counts = [0]
        monkeypatch.setattr(A, "WORK", counts)
        policy.redact_secrets(text)
        sanitize_auth_diagnostic(text, max_length=None)
        return counts[0]

    assert cost(2_000) < 5 * cost(500)
