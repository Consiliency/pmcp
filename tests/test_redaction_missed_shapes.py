"""Credential shapes the additive rules used to miss: single-quoted auth-params
(Consiliency/pmcp#494), signed-URL signatures (#411), strong query names
spelled with other joiners (#422), and secrets a `+` splits in a URL query
(#421).

Every withheld case runs on the four public surfaces at JSON-escape depths
0-2, beside look-alikes that must come out as the frozen pre-additive redactor
prints them. All secrets are synthetic.
"""

from __future__ import annotations

import json
import random
import re
import string
from urllib.parse import parse_qsl, quote, unquote

import pytest

import pmcp.redaction_additive as A
from pmcp.auth import redact_auth_url
from pmcp.policy.policy import PolicyManager
from tests.test_redaction_478_escaped import (
    BENIGN_ORACLES,
    BENIGN_SURFACES,
    DEPTHS,
    SURFACES,
    E,
    P,
    _leaks,
    dumps,
)

FAKE = "fakeQuokka9"
#: Consiliency/pmcp#421's reproducer: each half is too short to judge alone.
PLUS = "BNVOQ9Al+x7Kp2QzR="
PLUS_PIECES = ["BNVOQ9Al", "x7Kp2QzR"]


def _assert_withheld(text: str, secrets: list[str], depth: int) -> None:
    for secret in secrets:
        assert secret in text
        assert _leaks(dumps(text, depth), secret) == [], secret


def _assert_unchanged(text: str, depth: int) -> None:
    x = dumps(text, depth)
    for name, run in BENIGN_SURFACES.items():
        assert run(x) == BENIGN_ORACLES[name](x), name


def _assert_url_kept(text: str, depth: int) -> None:
    """A benign URL loses nothing: the output is the frozen redactor's, or the
    input itself where Consiliency/pmcp#401 puts back the `\\"` that the
    frozen redactor, which predates it, prints as `%5C"`. In a structured
    result an escaped character outside the BMP is itself again (#410)."""
    x = dumps(text, depth)
    for name, run in BENIGN_SURFACES.items():
        out, oracle = run(x), BENIGN_ORACLES[name](x)
        if name == "POd":
            printed = oracle if isinstance(oracle, str) else json.dumps(oracle)
            printed = re.sub(
                r"((?:%5C)+)ud83c\1udf89",
                lambda match: match.group().replace("%5C", "\\"),
                printed,
            )
            oracle = printed if isinstance(oracle, str) else json.loads(printed)
        assert "REDACTED" not in str(oracle), name
        assert out in (oracle, {"t": x} if name == "POd" else x), name


# ============================================ single-quoted params (#494) ==== #

SINGLE_QUOTED = [
    ("Authorization: Digest response='ab12cd34ef'", ["ab12cd34ef"]),
    ("Proxy-Authorization: Digest response='ab12cd34ef'", ["ab12cd34ef"]),
    ("Authorization: Digest response='ab12cd34ef' was rejected", ["ab12cd34ef"]),
    ("Authorization: AWS4-HMAC-SHA256 Signature='ab12cd34ef'", ["ab12cd34ef"]),
    ("Authorization: OAuth oauth_token='fakeQuokka9'", [FAKE]),
    ("Authorization: OAuth oauth_signature='fakeQuokka9='", [FAKE]),
    (
        "Authorization: Digest username='u1', realm='my realm', response='ab12cd34ef'",
        ["u1", "my realm", "ab12cd34ef"],
    ),
    (
        "Authorization: Digest username='u1', x-extra='y', response='ab12cd34ef'",
        ["ab12cd34ef"],
    ),
    (
        "Authorization: Digest username='u1',\n  response='ab12cd34ef'",
        ["ab12cd34ef"],
    ),
    (
        "Authorization: Digest username='u1' realm='r' response='ab12cd34ef'",
        ["ab12cd34ef"],
    ),
    # mixed quoting: the list counted already, and stopped before the quote
    ("Authorization: Digest username=\"u1\", response='ab12cd34ef'", ["ab12cd34ef"]),
    ("Authorization: Digest realm=\"r\" response='ab12cd34ef'", ["ab12cd34ef"]),
    # cut off before its closing quote
    ("Authorization: Digest response='ab12cd34ef", ["ab12cd34ef"]),
]

SINGLE_QUOTED_BENIGN = [
    "authorization=failed signature='mismatch'",
    "authorization=ok response='Rejected' request_id=abc123",
    "authorization=denied response='403'",
    "authorization=none response='not found in v2'",
    "authorization=none response=''",
    "authorization=none realm='internal'",
    "authorization=none username='bob' realm='corp'",
    "authorization=none user='bob', retry='2'",
    "authorization=none user='bob', retry=2",
    "authorization=none reason='token v2 expired'",
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize(("text", "secrets"), SINGLE_QUOTED)
def test_single_quoted_auth_params_are_withheld(
    text: str, secrets: list[str], depth: int
) -> None:
    _assert_withheld(text, secrets, depth)


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("text", SINGLE_QUOTED_BENIGN)
def test_single_quoted_look_alikes_are_unchanged(text: str, depth: int) -> None:
    _assert_unchanged(text, depth)


def test_mutant_single_quoted_params_count_as_a_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "authorization=none user='bob', retry='2'"
    assert "bob" in E(text)
    monkeypatch.setattr(
        A, "_run_counts", lambda text, params: bool(params.group("more"))
    )
    assert "bob" not in E(text)


# ==================================================== query names (#411, #422) #

SIGNED_NAMES = [
    "X-Amz-Signature",
    "x-amz-signature",
    "X%2DAmz%2DSignature",
    "X-Goog-Signature",
    "x-oss-signature",
    "q-signature",
    "Signature",
    "SIGNATURE",
    "sig",
    "s%69g",
    "amp;sig",
    "hdnea",
    "hdnts",
    "hdntl",
]
STRONG_NAMES = [
    "token.x",
    "token%2Ex",
    "token[0]",
    "token%5B0%5D",
    "token[]",
    "token+x",
    "api.key",
    "api+key",
    "api%20key",
    "API.Key",
    "x.api.key",
    "user[password]",
    "password[0]",
    "client[secret]",
    "client.secret.v2",
    "accessToken[0]",
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("name", SIGNED_NAMES + STRONG_NAMES)
def test_secret_query_names_are_withheld(name: str, depth: int) -> None:
    """In the middle of a query, whose other parameters stay, and at its end."""
    middle = f"GET https://h.test/a?page=2&{name}={FAKE}&size=10 failed"
    _assert_withheld(middle, [FAKE], depth)
    for run in SURFACES.values():
        out = run(dumps(middle, depth))
        assert "?page=2&" in out and "&size=10 failed" in out
    _assert_withheld(f'<a href="https://h.test/a?page=2&{name}={FAKE}">', [FAKE], depth)


@pytest.mark.parametrize("name", SIGNED_NAMES + ["api.key", "password[0]"])
def test_an_exact_secret_name_withholds_any_value(name: str) -> None:
    text = f"https://h.test/a?page=2&{name}=quokka&size=10"
    assert _leaks(text, "quokka") == []


@pytest.mark.parametrize("depth", DEPTHS)
def test_a_signed_url_inside_a_query_value_is_withheld(depth: int) -> None:
    inner = quote(f"https://b.test/o?Expires=1700000000&Signature={FAKE}", safe="")
    _assert_withheld(f"https://h.test/go?page=2&to={inner}&size=10", [FAKE], depth)


#: Names left visible on purpose, and look-alikes of the names above.
QUERY_BENIGN = [
    "https://h.test/a?AWSAccessKeyId=FAKEID12&Key-Pair-Id=FAKEPAIR1&Policy=fakepolicy1&Expires=1700000000",
    "https://h.test/a?OSSAccessKeyId=FAKEID34",
    "https://h.test/a?signed=true&design=v2abc123&signature_version=v4abc12&sigma=ab12cd34",
    "https://h.test/a?x-key=abc12345&sort-key=price-asc-v2&sort.key=price-asc-v2&key[0]=abc12345",
    "https://h.test/a?token.type=bearer&token.expires=3600&filter[token_type]=bearer",
    "https://h.test/a?password.min.length=12&secret.arn=arn:aws:x:1&token.count=1024",
    "https://h.test/a?tokenizer.name=bert-base9&secretary[0]=abc12345",
]


@pytest.mark.parametrize("depth", DEPTHS)
def test_an_emoji_in_a_query_is_unchanged(depth: int) -> None:
    _assert_url_kept("https://h.test/s?q=happy%20birthday%20\U0001f389", depth)


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("text", QUERY_BENIGN)
def test_query_look_alikes_are_unchanged(text: str, depth: int) -> None:
    _assert_url_kept(text, depth)


# ------------------------------------------ where a named value ends ---------- #


def _signed_list(line: str) -> tuple[str, list[str]]:
    secrets = [f"fakeSig{i}Zq" for i in range(3)]
    names = ["one", "two", "three"]
    return (
        "\n".join(line.format(n=n, s=s) for n, s in zip(names, secrets)),
        secrets,
    )


#: (text, the values withheld in it). A name is the last parameter of its URL
#: and more text follows, after a line break or a tab that JSON escapes.
TEXT_AFTER_A_NAMED_VALUE = [
    ("https://h.test/a?sig=1\nERROR: disk full", ["=1"]),
    (f"https://h.test/a?page=2&sig={FAKE}\r\nERROR: disk full", [FAKE]),
    _signed_list("https://acct.blob.test/c/{n}.pdf?sv=2024&se=2026&sig={s}"),
    _signed_list("https://acct.blob.test/c/{n}.pdf?sig={s}"),
    _signed_list("https://d1.cdn.test/{n}.mp4?Expires=17&Key-Pair-Id=K1&Signature={s}"),
    (
        "row1\thttps://h.test/a?api.key=fakeSig0Zq\tactive\n"
        "row2\thttps://h.test/b?token[0]=fakeSig1Zq\tidle",
        ["fakeSig0Zq", "fakeSig1Zq"],
    ),
    ("https://h.test/a?tokens[]=ETH\nBTC price", ["=ETH"]),
    # the name is in the second URL, which the base pass reads as the value of
    # the first one's last parameter
    (f"https://h.test/a?page=1\nhttps://h.test/two.pdf?sig={FAKE}\nnext", [FAKE]),
    (f'<img src="https://h.test/a?x=1&Signature={FAKE}">\n<b>next</b>', [FAKE]),
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize(("text", "values"), TEXT_AFTER_A_NAMED_VALUE)
def test_a_named_value_takes_no_text_after_its_url(
    text: str, values: list[str], depth: int
) -> None:
    """Exactly the value goes. In a structured result the output is the input
    with the value replaced (Consiliency/pmcp#410); elsewhere it is the frozen
    redactor's, so all that kept of the following text is still there."""
    x = dumps(text, depth)
    for name, run in BENIGN_SURFACES.items():
        out = run(x)
        # A URL right before a quote keeps the frozen redactor's `%5C"`, and
        # the result its string form (Consiliency/pmcp#483).
        if name == "POd" and f'{values[-1]}"' not in text:
            wanted = x
            for value in values:
                shown = "=[REDACTED]" if value.startswith("=") else "[REDACTED]"
                wanted = wanted.replace(value, shown)
            # the URL's own brackets, before any line break, stay quoted
            wanted = wanted.replace("tokens[]", "tokens%5B%5D")
            # the shape rule, on main too, reads `3DfakeSig1Zq` as one token
            assert isinstance(out, dict)
            assert out["t"].replace("%[REDACTED]", "=[REDACTED]") == wanted
            assert all(value not in str(out) for value in values), name
            continue
        expected = BENIGN_ORACLES[name](x)
        rendered = expected if isinstance(expected, str) else json.dumps(expected)
        for value in values:
            assert value in rendered, name
            shown = "=[REDACTED]" if value.startswith("=") else "[REDACTED]"
            # `%3D`: a second URL inside the re-quoted value of the first
            rendered = rendered.replace(value, shown)
        printed = out if isinstance(out, str) else json.dumps(out)
        # the shape rule, on main too, reads `3DfakeSig1Zq` as one token
        assert printed.replace("%[REDACTED]", "%3D[REDACTED]") == rendered, name
        assert all(value not in str(out) for value in values), name


#: Values with a literal backslash, before a character that JSON escapes too
#: (`\\t`, `\\n`, `\\\\`, `\\u0041`) and before one it does not (`\\Q`).
BACKSLASH_VALUES = [
    "fake\\Quokka9",
    "fake\\tail9zz",
    "fake\\nail9zz",
    "fake\\\\cd9zz",
    "fake\\u0041bc9",
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("name", ["sig", "api.key", "token[0]"])
@pytest.mark.parametrize("value", BACKSLASH_VALUES)
def test_a_value_with_a_literal_backslash_is_withheld_whole(
    value: str, name: str, depth: int
) -> None:
    for tail in ("&size=10 ok", " ok"):
        text = f"GET https://h.test/a?page=2&{name}={value}{tail}"
        for surface, run in SURFACES.items():
            out = run(dumps(text, depth))
            assert f"=[REDACTED]{tail}" in out, surface
            for piece in ("fake", "Quokka", "ail9", "cd9", "bc9", "u0041"):
                assert piece not in out, (surface, piece)
            assert "page=2&" in out, surface


def test_mutant_an_escape_always_ends_a_named_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the open-string test, a literal `\\t` leaves its tail."""
    text = "GET https://h.test/a?sig=fake\\tail9zz ok"
    assert "ail9zz" not in E(text)
    real = A._query_value_spans
    monkeypatch.setattr(
        A,
        "_query_value_spans",
        lambda text, covers, string_start: real(text, covers, -1),
    )
    assert "ail9zz" in E(text)


@pytest.mark.parametrize("depth", DEPTHS)
def test_a_url_in_a_value_is_read_for_names(depth: int) -> None:
    for inner in (f"https%3A%2F%2Fb.test%2F%3Fsig%3D{FAKE}", f"https://b.test/?sig={FAKE}"):  # fmt: skip
        text = f"https://h.test/go?page=2&to={inner}&size=10\nnext"
        for name, run in SURFACES.items():
            out = run(dumps(text, depth))
            assert FAKE not in out, name
            assert "page=2&to=[REDACTED]&size=10" in out and "next" in out, name


# ================================================= `+` in a query value (#421) #

PLUS_CASES = [
    f"https://h.test/cb?page=2&state={PLUS}&size=10 failed",
    f"https://h.test/cb?page=2&state={PLUS.replace('=', '%3D')}&size=10 failed",
    # a benign parameter re-quoted before it, a dropped pair, a bare name
    f"https://h.test/cb?q=red+shoes&&flag&page=2&state={PLUS}&size=10 failed",
    f"https://H.test:443/cb;v=1?page=2&state={PLUS}&size=10 failed",
    f"https://a.test/?q=a+b then https://h.test/cb?page=2&state={PLUS}&size=10 failed",
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("text", PLUS_CASES)
def test_a_plus_joined_secret_is_withheld_whole(text: str, depth: int) -> None:
    """Neither half survives, and the parameters around it do."""
    x = dumps(text, depth)
    for name, run in SURFACES.items():
        out = run(x)
        for piece in PLUS_PIECES:
            assert piece not in out, name
        assert "page=2&state=[REDACTED]&size=10" in out, name


#: Beside a value the base pass redacts itself. Once the text holds an escape,
#: the Consiliency/pmcp#478 spans of `token=`, of the userinfo and of a
#: fragment are carried as one stretch of the rewritten URL and take its other
#: parameters too, on main as here: an over-redaction these rules neither add
#: nor remove.
PLUS_BESIDE_A_KEYED_SECRET = [
    f"https://h.test/cb?q=red+shoes&token=quokka&page=2&state={PLUS}&size=10 failed",
    f"https://user:quokka@h.test/cb?page=2&state={PLUS}&size=10 failed",
    f"https://h.test/cb?q=a+b&page=2&state={PLUS}&size=10#quokka failed",
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("text", PLUS_BESIDE_A_KEYED_SECRET)
def test_a_plus_joined_secret_beside_a_keyed_one(text: str, depth: int) -> None:
    for secret in [*PLUS_PIECES, "quokka"]:
        assert _leaks(dumps(text, depth), secret) == [], secret
    if depth == 0:
        for name in ("E", "P", "POs"):
            out = SURFACES[name](text)
            assert "page=2&state=[REDACTED]&size=10 failed" in out, name


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("name", ["sig", "token[0]", "api+key", "user[password]"])
def test_a_named_secret_takes_nothing_else_of_its_url(name: str, depth: int) -> None:
    """The base pass rewrites this URL in several places; the redaction still
    covers the value alone, with its name and the other parameters kept."""
    text = f"https://h.test/a?q=red+shoes&{name}={FAKE}&page=2&r=a+b failed"
    printed = quote(name.replace("+", " "))
    expected = (
        f"https://h.test/a?q=red%20shoes&{printed}=[REDACTED]&page=2&r=a%20b failed"
    )
    for surface, run in SURFACES.items():
        assert expected in run(dumps(text, depth)), surface


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("name", ["sig", "api.key"])
def test_a_named_secret_in_a_url_the_base_pass_does_not_rewrite(
    name: str, depth: int
) -> None:
    """A `\\/` scheme, a bad port, an escaped `?`: only a view reads these."""
    for text in (
        f"https:\\/\\/h.test\\/a?page=2&{name}={FAKE}&size=10",
        f"https://h.test:99999/a?page=2\\u0026{name}={FAKE}\\u0026size=10",
        f"https://h.test/a\\u003f{name}={FAKE}#frag",
        f"https://h.test/a?page=2\\u0026{name}={FAKE}\\u0026size=10",
    ):
        assert _leaks(dumps(text, depth), FAKE) == [], text


@pytest.mark.parametrize("depth", DEPTHS)
def test_a_plus_joined_secret_ends_at_an_escape(depth: int) -> None:
    """At the end of an attribute, and where the JSON text spells `&` or `+`
    as an escape (Go writes `\\u0026`); and in a URL inside one whose scheme
    the base pass does not read."""
    for text in (
        f'<a href="https://h.test/cb?page=2&state={PLUS}">next</a>',
        f"https://h.test/cb?page=2&state={PLUS}\nnext line",
        f"https://h.test/cb?page=2\\u0026state={PLUS}\\u0026size=10",
        f"https://h.test/cb?page=2&state={PLUS}".replace("+", "\\u002b"),
        f"HTTPS://a.test/?u=https://h.test/cb?page=2&state={PLUS}",
        f"HTTPS://a.test/?u=https://h.test/cb?state={PLUS}",
    ):
        for piece in PLUS_PIECES:
            assert _leaks(dumps(text, depth), piece) == [], text


@pytest.mark.parametrize("depth", DEPTHS)
def test_an_encoded_plus_is_still_withheld(depth: int) -> None:
    text = f"https://h.test/cb?page=2&state={PLUS.replace('+', '%2B')}&size=10"
    for piece in PLUS_PIECES:
        assert _leaks(dumps(text, depth), piece) == []


PLUS_BENIGN = [
    "https://h.test/s?q=red+shoes+size+10",
    "https://h.test/s?q=iPhone+15+Pro+Max+256GB&page=2",
    "https://h.test/s?q=GitHub+PostgreSQL+15+vs+MySQL8",
    "https://h.test/s?scope=openid+profile+email+offline_access",
    "https://h.test/s?since=2026-11-07T10:00:00+05:30&phone=+15551234567",
]


@pytest.mark.parametrize("depth", DEPTHS)
@pytest.mark.parametrize("text", PLUS_BENIGN)
def test_plus_joined_queries_are_unchanged(text: str, depth: int) -> None:
    _assert_url_kept(text, depth)


def test_mutant_no_search_word_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the guard the shape rule takes an ordinary product search."""
    text = "https://h.test/s?q=iPhone+15+Pro+Max+256GB&page=2"
    assert "iPhone" in E(text)
    monkeypatch.setattr(A, "_reads_as_search_word", lambda piece: False)
    assert "iPhone" not in E(text)


def test_random_plus_joined_values_are_withheld_as_before_the_url_pass() -> None:
    """Random base64 of 32 characters that the shape rule withholds outside a
    URL is withheld whole inside one."""
    rng = random.Random(421)
    alphabet = string.ascii_letters + string.digits + "+/"
    checked, bad = 0, []
    while checked < 300:
        value = "".join(rng.choice(alphabet) for _ in range(32))
        if "+" not in value[1:-1] or E(value) != A.REDACTED:
            continue
        checked += 1
        out = E(f"https://h.test/cb?page=2&state={value}&size=10")
        if out != "https://h.test/cb?page=2&state=[REDACTED]&size=10":
            bad.append((value, out))
    assert bad == [], bad[:5]


def test_an_operator_pattern_is_asked_about_the_raw_value() -> None:
    """A pattern written for a `+`-joined shape sees it whole again."""
    policy = PolicyManager()
    policy._policy.redaction.patterns = [r"qz\+[a-z]{4}\+zq"]
    policy._compile_redaction_patterns()
    text = "https://h.test/cb?page=2&state=qz+wxyz+zq&size=10"
    assert policy.redact_secrets(text) == (
        "https://h.test/cb?page=2&state=[REDACTED]&size=10"
    )
    assert "wxyz" in P(text)


def test_requoted_offsets_are_the_base_pass_offsets() -> None:
    """The offsets computed for the re-quoted query are where
    `redact_auth_url` prints each value, on random queries."""
    rng = random.Random(4210)
    units = ["a", "Z9", "+", "%2B", "%C3%A9", "%C3", "%4", "%", "=", "&", "&&", "é", "\\", "/", "~", "token", "key=", "sid=x", ";", "[", ","]  # fmt: skip
    for _ in range(3000):
        query = "".join(rng.choice(units) for _ in range(rng.randint(1, 14)))
        printed = redact_auth_url(f"https://h.test/p?{query}")
        printed = printed.partition("?")[2]
        positions, values, start = [], [], 0
        for pair in query.split("&"):
            key, equals, value = pair.partition("=")
            if value and unquote(key.replace("+", " ")).lower() not in A.QUERY_SECRET_KEYS:  # fmt: skip
                begin = start + len(key) + 1
                positions += [begin, begin + len(value)]
                values.append(value)
            start += len(pair) + 1
        offsets, length = A._requoted_offsets(query, positions)
        assert length == len(printed), query
        for value, begin, end in zip(values, positions[::2], positions[1::2]):
            expected = quote(parse_qsl(f"k={value}", keep_blank_values=True)[0][1])
            assert printed[offsets[begin] : offsets[end]] == expected, query


# =============================================================== composition = #


def test_structured_results_stay_structured() -> None:
    payload = {
        "url": f"https://h.test/a?page=2&X-Amz-Signature={FAKE}",
        "next": f"https://h.test/cb?state={PLUS}",
        "log": "Authorization: Digest response='ab12cd34ef'",
        "count": 2,
    }
    out = PolicyManager().process_output(payload, redact=True)["result"]
    assert out == {
        "url": "https://h.test/a?page=2&X-Amz-Signature=[REDACTED]",
        "next": "https://h.test/cb?state=[REDACTED]",
        "log": "Authorization: [REDACTED] [REDACTED]",
        "count": 2,
    }
    assert json.dumps(out)


# ======================================================= disclosed residuals = #

#: Kept, as the redactor before these rules keeps them; pinned so that a fix
#: has to flip them on purpose (docs/redaction-401-narrow.md).
KEPT = [
    # a signature in a relative URL: the URL rules read absolute ones
    (f"GET /a?X-Amz-Signature={FAKE} 200", FAKE),
    # a suffixed strong name whose value is a plain word
    ("https://h.test/a?token.x=quokka", "quokka"),
    # a literal `\\t` in a URL that a double quote opens before: read as the
    # escape it is in JSON text, it ends the value
    ('<a href="https://h.test/a?sig=fake\\tail9zz">', "ail9zz"),
    # one single-case word, as for a bare value
    ("Authorization: Digest response='qzhunterwombat'", "qzhunterwombat"),
]
#: Withheld although benign.
OVER_WITHHELD = [
    ("https://h.test/a?sig=1", "sig=1"),
    ("https://h.test/a?signature=v1", "signature=v1"),
    ("https://h.test/a?secret.name=prod-database", "prod-database"),
    # a search word with two numbers, in a query the shape rule takes
    ("https://h.test/s?q=DDR5+6000MHz+32GB+2x16GB", "DDR5"),
]


@pytest.mark.parametrize("depth", DEPTHS)
def test_disclosed_missed_shape_residuals(depth: int) -> None:
    for text, kept in KEPT:
        for name, run in SURFACES.items():
            assert kept in run(dumps(text, depth)), (name, text)
    for text, word in OVER_WITHHELD:
        for name, run in SURFACES.items():
            assert word not in run(dumps(text, depth)), (name, text)
