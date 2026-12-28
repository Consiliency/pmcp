"""Where a name and its value can stand in a URL: behind a `&` or a `;`, in the
query or the fragment of a relative link, in a URL that is encoded as a whole or
stands in another one, and in the `raw` of a task. Each is read as in a plain
`http(s)://` URL. Every value is invented.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest

import pmcp.redaction_additive as A
from pmcp.auth import sanitize_auth_diagnostic
from pmcp.policy.policy import PolicyManager
from tests.test_redaction_478_escaped import DEPTHS, SURFACES, E, P, dumps
from tests.test_redaction_nested_values import _encoded

NAMES = ["sig", "X-Amz-Signature", "api.key"]


def _assert_withheld(text: str, *kept: str, depths: tuple[int, ...] = DEPTHS) -> None:
    for depth in depths:
        for surface, run in SURFACES.items():
            out = run(dumps(text, depth))
            assert "quokka" not in out, (surface, depth, text)
            for word in kept:
                assert word in out, (surface, depth, text)


# ======================================================= where a name stands = #


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize(
    "url",
    [
        "https://h.test/f?page=2;{}=quokka;size=10",
        "/f?page=2;{}=quokka;size=10",
        "wss://h.test/f?page=2;{}=quokka&size=10",
        "page.html?page=2&{}=quokka&size=10",
        "download?page=2&{}=quokka&size=10",
        "h.test?{}=quokka&size=10",
        "mailto:ann@h.test?{}=quokka&size=10",
        "/items(5)?{}=quokka&size=10",
        "/items/{{id}}?{}=quokka&size=10",
        "/items[5]?{}=quokka&size=10",
        "/f#{}=quokka&size=10",
        "/f?page=2#{}=quokka&size=10",
        "page.html?page=2#{}=quokka&size=10",
    ],
)
def test_a_named_value_is_withheld_alone(url: str, name: str) -> None:
    _assert_withheld(f"GET {url.format(name)} end", "size", "10", "end", "GET")


@pytest.mark.parametrize("name", NAMES)
def test_one_pair_is_enough_after_a_file_or_an_address(name: str) -> None:
    for link in ("page.html", "h.test:8080", "mailto:ann@localhost"):
        _assert_withheld(f"GET {link}?{name}=quokka end", "end")
    _assert_withheld(f"GET page.html?page=2#{name}=quokka end", "end")


def test_a_name_of_a_plain_url_counts_after_a_semicolon() -> None:
    for name in ("code", "key", "ticket"):
        _assert_withheld(f"https://h.test/f?page=2;{name}=quokka;size=10 end", "size")


def test_a_semicolon_without_a_name_belongs_to_the_value() -> None:
    _assert_withheld("GET /f?a=1;sig=red;quokka end", "end")


def test_a_quoted_value_behind_a_link() -> None:
    for link in ("https://h.test/f?token=", "https://h.test/f?a=1&api_key="):
        for quote in "\"'":
            for value in ("quokka", "two quokka words"):
                text = f"see {link}{quote}{value}{quote} now"
                _assert_withheld(text, "see", "now", depths=(0,))


def test_the_quote_that_closes_a_link_opens_no_value() -> None:
    for rest in ('" + token + "&a=1"', '">two words</a> <a href="/g">', '", "n": "x"'):
        out = P(f'x = "https://h.test/f?token={rest}')
        assert out.endswith(rest), out
    out = P('x = "/f?token="quokka and two, words')  # nothing closes this one
    assert out.endswith(" and two, words"), out


@pytest.mark.parametrize("name", [*NAMES, "access_key", "token.x", "session.id"])
def test_a_result_with_a_quoted_value_stays_an_object(name: str) -> None:
    for quote in "\"'":
        x = {"t": f"see https://h.test/f?{name}={quote}Zq123x9{quote} now", "n": 1}
        result = PolicyManager().process_output(x, redact=True)["result"]
        assert isinstance(result, dict) and result["n"] == 1


def test_the_plain_names_count_in_a_relative_url_in_a_value() -> None:
    for name in ("code", "session", "sid", "SID", "token"):
        for value in ("quokka", "a%20quokka"):
            _assert_withheld(
                f"/go?to={_encoded(f'/f?a=1&{name}={value}', 1)}&b=2", "b=2"
            )


def test_a_fragment_behind_a_query_or_in_markup() -> None:
    _assert_withheld("see page.html?a=1#sig=quokka end", "?a=1#sig=", "end")
    _assert_withheld("(see `/a#sig=quokka`). end", "/a#sig=", "`). end", depths=(0,))
    _assert_withheld("(see /a#sig=quokka). end", "/a#sig=", "). end", depths=(0,))
    # escaped in JSON that holds no query
    _assert_withheld("GET \\/a#s\\u0069g=quokka", "GET", depths=(0,))
    _assert_withheld("https://h.test/f?a=1;KEY=quokka&b=2", "a=1", "b=2")


def test_an_encoded_url_behind_an_escape() -> None:
    for url in ("/f?sig=quokka", "https://h.test/f?sig=quokka"):
        _assert_withheld(f"x\n{_encoded(url, 1)}\nend", "x", "end")
        x = {"t": f"x\n{_encoded(url, 1)}\nend"}
        result = PolicyManager().process_output(x, redact=True)["result"]
        assert result == {"t": "x\n[REDACTED]\nend"}
    # the slashes can stay as they are
    _assert_withheld("x https%3A//h.test/f%3Fsig%3Dquokka end", "x", "end")


def test_an_encoded_url_ends_where_it_is_not_encoded() -> None:
    inner = _encoded("/f?sig=quokka", 1)
    _assert_withheld(f"[{inner}] {{{inner}}} end", "]", "}", "end", depths=(0,))
    _assert_withheld(f"(see {inner}). end", ").", "end", depths=(0,))
    _assert_withheld(f"https://h.test/p/{inner}?page=2 end", "page=2", depths=(0,))


def test_a_value_after_a_semicolon_ends_at_an_escape() -> None:
    x = {"t": "GET /f?a=1;sig=quokka\nnext line"}
    want = {"t": "GET /f?a=1;sig=[REDACTED]\nnext line"}
    assert PolicyManager().process_output(x, redact=True)["result"] == want


def test_an_unencoded_login_is_withheld_alone() -> None:
    text = "/go?to=https://ann:quokka@h.test/a%20b?page=2&size=10"
    _assert_withheld(text, "/a%20b?page=2", "size=10", depths=(0,))


@pytest.mark.parametrize("times", [1, 2, 3, 4])
def test_an_encoded_url_that_stands_alone(times: int) -> None:
    for url in (
        "https://h.test/f?page=2&sig=quokka",
        "https://h.test/f?token=quokka",
        "https://ann:quokka@h.test/f",
        "/f?a=1&api.key=quokka",
        "mailto:ann@h.test?sig=quokka",
    ):
        encoded = _encoded(url, times)
        _assert_withheld(f"next: {encoded} end", "next", "end")
        _assert_withheld(f"to={encoded}&size=10", "to=", "size=10")
        _assert_withheld(f"https://h.test/proxy/{encoded} end", "/proxy/", "end")


# ======================================================== a URL in a URL ===== #

OUTER = ["/go?page=2&to={}&size=10", "https://h.test/go?page=2&to={}&size=10"]


@pytest.mark.parametrize("times", [1, 2, 3])
@pytest.mark.parametrize(
    "inner",
    [
        "/f?a=1;sig=quokka",
        "page.html?sig=quokka",
        "download?page=2&sig=quokka",
        "mailto:ann@h.test?sig=quokka",
        "/items(5)?sig=quokka",
        "/f#sig=quokka",
        "/f#token=quokka",
        "/f?a=1#token=quokka",
        "/f#a=1&sig=quokka",
        # as in a plain URL
        "/f?code=quokka",
        "/f?session=quokka",
        "/proxy?/f?code=quokka",
        "https://h.test/f?code=quokka",
        "https://h.test/f?key=quokka",
        "https://h.test/f?page=2&Key=quokka",
        "https://ann:quokka@h.test/f",
        "https://quokka@h.test/f",
        # a value that opens with a `?`, in a URL that was not encoded again
        "/a?u=/f?access_key=?x9quokka1111",
    ],
)
def test_a_url_in_a_value_is_read_like_a_plain_one(inner: str, times: int) -> None:
    for outer in OUTER:
        text = outer.format(_encoded(inner, times))
        _assert_withheld(text, "page=2", "size=10", depths=(0,))
        # in escaped text an older rule can take the next parameter too
        _assert_withheld(text, "page=2")


def test_an_unencoded_url_in_a_rewritten_one() -> None:
    _assert_withheld("https://h.test/go?page=2&to=/f?code=quokka&size=10", "page=2")


def test_a_later_query_is_read_as_well() -> None:
    """A query that opens early does not end the reading of the one behind it."""
    url = "page.html?a=1?b=2?c=3?d=4?u=/f?access_key=ab?cd9quokka"
    assert A._holds_a_named_secret(_encoded(url, 1))


# ============================================================ ordinary text == #

ORDINARY = [
    "is the build ready?sig=1 or not",
    "ok = build.ready?sig=1:0",
    "ok=a?sig=b&&c==1:0",
    "const id = row.id?sig=a:b",
    "re.compile(r'/v1/(?:token)=abc12345')",
    "re.compile(r'/v1/(a|b)?token.x=abc12345')",
    "re.compile(r'/v(\\d+)?sig=(\\w+)')",
    'url = f"{base}/items/{id}?sig={sig}"',
    "#sig=1",
    "# Tokens\nPR #12 = done; color=#fff;",
    "[top](#token) and [a](/docs/a#code)",
    "/docs/a#top and /docs/b?lang=en#L10",
    "GET /a?page=2;size=10;sort-key=price 200",
    "GET list.php?page=2&size=10 200",
    "mailto:ann@h.test?subject=hi;body=sign",
    "GET /items(5)?expand=owner&max=3 200",
    "for (;;) { a = b; sig = 1; }",
    "100%25 of %2Fdocs%2Fa and https%3A%2F%2Fh.test%2Ff%3Fpage%3D2%23top",
    "npm view @scope%2Fpkg",
    "https://git.test/api/projects/group%2Fproject",
    "/go?to=https%3A%2F%2Fh.test%2F%40ann%2Fpost%3Flang%3Den%23top",
    "/go?to=%2Fitems%3Fcode%255B%255D%3DSKU-12345%26country_code%3DUS",
    "/go?to=mailto%3Aann%40h.test%3Fsubject%3Dhi",
    "/go?to=%2Fitems%3Fcode%3DUS",
    "/search?q=status%3Fcode%3D404&page=2",
    "/search?q=order%23code%3DABC",
    "/search?q=ok%3Fsig%3D1%3A0",
    "f(a.b*?x=1&sig=2)",
    "is it (ready)?sig=1 or not",
    "GET /f?a=1;key=name 200",
    'GET /f?page="red"&size=10 200',
    'link = "/f?sig=" + sig + "&a=1"',
    '<a href="/f?sig=">text</a> <a href="/g">x</a>',
    "C:\\new\\token\\a.txt and \\\\srv\\share\\x#1",
    '{"a": "/f?b=1;c=2", "b": {"c": [1, null]}, "d": "x#y=z"}',
]


@pytest.mark.parametrize("text", ORDINARY)
def test_an_ordinary_text_is_unchanged(text: str) -> None:
    assert E(text) == P(text) == text
    for depth in (1, 2):
        written = dumps(text, depth)
        assert E(written) == P(written) == written
    x = {"t": text, "n": [1, None]}
    assert PolicyManager().process_output(x, redact=True)["result"] == x


def test_a_result_stays_an_object() -> None:
    x = {"t": "GET /f?page=2;sig=quokka;size=10 end", "n": [1, None]}
    want = {"t": "GET /f?page=2;sig=[REDACTED];size=10 end", "n": [1, None]}
    assert PolicyManager().process_output(x, redact=True)["result"] == want


# ===================================================== the `raw` of a task === #


def _raw_of(raw: dict[str, Any]) -> dict[str, Any]:
    """``raw`` as `gateway.tasks_get` returns it."""
    from pmcp.types import McpTaskRecord
    from tests.test_secret_refs_487 import _task_gateway

    gateway, clients = _task_gateway()
    clients.tasks[("svc", "t1")] = McpTaskRecord(
        task_id="t1", status="working", raw=raw, server_name="svc", tool_id="svc::a"
    )
    answer = asyncio.run(gateway.tasks_get({"server_name": "svc", "task_id": "t1"}))
    assert answer.task is not None
    return answer.task.raw


#: A token with a fixed form, which a rule replaces before it looks further.
TOKEN = "ghp_" + "a1B2" * 9


@pytest.mark.parametrize(
    "field",
    [
        {"password": "quokka"},
        {"token": "quokka"},
        {"session": "quokka"},
        {"nextToken": "quokka"},
        {"access_token": 'two "words" and a\nquokka'},
        {"client_secret": "C:\\quokka"},
        {"tokens": ["quokka", "ab quokka"]},
        {"secret": f"{TOKEN} quokka"},
        {"secret": [f"{TOKEN}\nquokka", 1]},
        {"code": '"quokka"'},
        {"password_hash": "quokka\\"},
        {"text": 'see https://h.test/f?token="quokka" now'},
        {"content": [{"type": "text", "password": "quokka"}]},
        {"password\tquokka": 1},
        {"password_hash": ["quokka"]},
        {"token_list": ["quokka", "a"], "rows": [{"token_url": ["quokka"]}]},
        {"nextPageToken": ["quokka", "quokka"]},
        {"words": ["wombat"], "secret_values": ["wombat", "quokka"]},
        {"x" * 5_000 + "_token": ["quokka", "ab quokka"]},
    ],
)
def test_a_task_withholds_what_a_result_does(field: dict[str, Any]) -> None:
    raw = {"taskId": "t1", "ttl": 300_000, "note": 'a "b" c', **field}
    result = PolicyManager().process_output(raw, redact=True)["result"]
    assert "quokka" not in json.dumps(result)
    shown = _raw_of(raw)
    assert "quokka" not in json.dumps(shown)
    assert len(shown) == len(raw)
    for key in ("taskId", "ttl", "note"):
        assert shown[key] == raw[key]


def test_a_task_keeps_ordinary_fields() -> None:
    raw = {
        "taskId": "t1",
        "ttl": 300_000,
        "passwordless": True,
        "max_tokens": 512,
        "token": None,
        "password": "",
        "code": "US",
        "content": [{"type": "text", "text": 'say "hi"\n<a href="/f?a=1">x</a>'}],
        "path": "C:\\new\\a.txt",
        "nextCursor": "page-2",
    }
    assert _raw_of(raw) == raw


def test_a_task_keeps_ordinary_items_of_a_list() -> None:
    raw = {
        "code": ["US", "DE", 5, None],
        "rows": [{"code": ["US"]}, {"status_code": ["ok", ""]}],
        "token": ["", True],
    }
    assert _raw_of(raw) == raw
    assert PolicyManager().process_output(raw, redact=True)["result"] == raw


def test_a_task_judges_a_value_with_its_own_key() -> None:
    marker = "[REDACTED]"
    raw = {
        "name": "quokka",
        "password": "quokka",
        "token_url": "wombat",
        "rows": {"token_url": ["wombat"]},
        # also what the string shows without its key
        "status_code": 'password="quokka"',
        "exit_code": "/f?credential=ab12#u=1",
    }
    assert PolicyManager().redact_fields(raw) == {
        "name": "quokka",
        "password": marker,
        "token_url": "wombat",
        "rows": {"token_url": [marker]},
        "status_code": f'password= {marker}"{marker}"',
        "exit_code": f"/f?credential={marker}",
    }


def test_a_task_keeps_ids_that_are_keys() -> None:
    ids = {f"ch_3MmlLrLkdIwHu7ix0snN0B{n}": {"amount": n} for n in range(10, 15)}
    raw = {"charges": ids, "01HZX9V7Q8K3M5N2P4R6T8W0YB": [1]}
    assert _raw_of(raw) == raw
    assert PolicyManager().process_output(raw, redact=True)["result"] == raw
    # also beside a key that is withheld; equal keys are numbered
    keys = {f"password\t{word}": 1 for word in ("quokka", "wombat")}
    assert _raw_of({**raw, **keys}) == {
        **raw,
        "password\t[REDACTED]": 1,
        "password\t[REDACTED] (2)": 1,
    }
    quoted = {'password="quokka" end': 1}
    result = PolicyManager().process_output(quoted, redact=True)["result"]
    assert _raw_of(quoted) == result == {'password= [REDACTED]"[REDACTED]" end': 1}
    # and beside keys whose redaction breaks the JSON
    broken = {"password:": 1, "Bearer quokka": 1}
    want = {**raw, "password:": 1, "Bearer [REDACTED]": 1}
    assert _raw_of({**raw, **broken}) == want


def test_containers_in_a_task_stay_what_they_are() -> None:
    marker = "[REDACTED]"
    link = '<a href="https://h.test/f?a=1&sig={}">x</a>'
    for raw, want in (
        (
            {"headers": {"Authorization": ["Bearer quokka"], "Accept": ["text/a"]}},
            {"headers": {"Authorization": [marker], "Accept": ["text/a"]}},
        ),
        ({"session": ["Bearer quokka", {"a": 1}]}, {"session": [marker, {"a": 1}]}),
        ({"token": ["quokka", [], None, 5]}, {"token": [marker, [], None, 5]}),
        ({"password": [["red"], "quokka"]}, {"password": [["red"], marker]}),
        (
            {"t": link.format("quokka"), "n": [1]},
            {"t": link.format(marker), "n": [1]},
        ),
    ):
        assert _raw_of(raw) == want


def test_a_task_follows_configured_patterns_value_by_value() -> None:
    policy = PolicyManager()
    policy._policy.redaction.patterns = [
        r'"pin":\s*\[[^\]]*\]',  # a list
        r'"box": \{[^}]*\}',  # an object
        r'"code": "?\w+"?',  # a string or a number
        r'"path": "C:\\\\[^"]+"',  # a value as JSON spells it
        r"\bACME\w+",  # a part of a string
        '"name": "\u00e9[^"]+"',  # a letter that JSON escapes
        r'LAST\w+"\n',  # the end of a string
    ]
    policy._compile_redaction_patterns()
    marker = "[REDACTED]"
    raw = {
        "pin": [1234, "quokka"],
        "box": {"a": "quokka", "b": 1},
        "rows": [{"code": 1234, "n": 7}, {"code": "quokka", "n": "red"}],
        "path": "C:\\quokka",
        "text": "by ACMEquokka today",
        "pins": [1, [2, {"a": None}]],
        "ch_3MmlLrLkdIwHu7ix0snN0B15": 1,
        "name": "\u00e9 quokka",
        "end": [3, "a LASTquokka"],
    }
    assert policy.redact_fields(raw) == {
        "pin": [marker, marker],
        "box": {marker: marker, f"{marker} (2)": marker},
        "rows": [{"code": marker, "n": 7}, {"code": marker, "n": "red"}],
        "path": marker,
        "text": f"by {marker} today",
        "pins": [1, [2, {"a": None}]],
        "ch_3MmlLrLkdIwHu7ix0snN0B15": 1,
        "name": marker,
        "end": [3, marker],
    }


@pytest.mark.parametrize(
    ("patterns", "raw", "want"),
    [
        # a pattern reads the JSON around a value
        ([r'(?<="pin": ")[^"]+'], {"pin": "1-2", "n": 5}, {"pin": "*", "n": 5}),
        ([r'\w+(?=",)'], {"a": "1-quokka", "n": 5}, {"a": "*", "n": 5}),
        ([r'"pin": "\w{2}'], {"pin": "quokka"}, {"pin": "*"}),
        ([r'\w+(?=": "red")'], {"quokka": "red", "n": 5}, {"*": "red", "n": 5}),
        ([r'"ann_\w+"'], {"ann_quokka": "ann"}, {"*": "ann"}),
        # or only what stands next to it
        ([r"\s5"], {"n": [7, 5]}, {"n": [7, "*"]}),
        ([r'\{\s*"'], {"a": {"b": 1}}, {"a": {"b": 1}}),
        # or its escapes
        ([r"a\\nq\w+"], {"t": "a\nquokka", "n": 5}, {"t": "*", "n": 5}),
        ([r"C:\\\\\w+"], {"p": "C:\\quokka"}, {"p": "*"}),
        ([r'\\"quokka\\"'], {"t": 'a "quokka"'}, {"t": "*"}),
        # it runs over the end of a string, or takes a part of a number
        ([r"pin=\S+"], {"t": "a pin=quokka", "n": 5}, {"t": "a pin= *", "n": 5}),
        ([r"\d{3}"], {"n": 12345, "t": "a 123 b"}, {"n": "*", "t": "a * b"}),
        # a string before it holds quotes and commas
        ([r'"n": \d+'], {"t": 'a "b, c" \\', "n": 5}, {"t": 'a "b, c" \\', "n": "*"}),
        # an object is taken with the names in it, and only there
        (
            [r'"box": \{[^}]*\}'],
            {"box": {"quokka": [1]}, "quokka": 2},
            {"box": {"*": ["*"]}, "quokka": 2},
        ),
        # it runs from one name into the next, so a name is lost from the text
        (
            [r"password[\s\S]{0,40}"],
            {"a password=quokka": 1, "a name of a field that is long": 2, "n": 3},
            {"a password= *": "*", "*": 2, "n": 3},
        ),
        # one match spoils another, in a string on its own
        ([r"^red", r"red \w+"], {"t": "red quokka, blue"}, {"t": "*"}),
        ([r"\d{4}", r'\w+(?=",)'], {"t": '["quokka1234", 1]'}, {"t": "*"}),
        ([r"\d{4}", r"PIN \d+"], {"t": "a PIN 1234 b"}, {"t": "*"}),
        # or does not
        ([r"to=\w+", r"ghp\w+"], {"t": "a to=ghp1 b"}, {"t": "a to= * b"}),
    ],
)
def test_a_pattern_that_reads_more_than_a_string(
    patterns: list[str], raw: dict[str, Any], want: dict[str, Any]
) -> None:
    policy = PolicyManager()
    policy._policy.redaction.patterns = patterns
    policy._compile_redaction_patterns()
    shown = json.dumps(policy.redact_fields(raw))
    assert shown.replace("[REDACTED]", "*") == json.dumps(want)


# ==================================================================== cost === #

COSTLY: dict[str, Callable[[int], str]] = {
    "semicolons": lambda n: "/go?a=1" + ";b=1" * 4 * n,
    "encoded semicolons": lambda n: "/go?to=%2Ff%3Fa=1" + ";b=/c?d=1" * n,
    "fragments": lambda n: "/a#" + "b=1#" * 4 * n,
    "encoded fragments": lambda n: "/go?to=%2Fa" + "#b=1" * 4 * n,
    "encoded URLs": lambda n: (_encoded("https://h.test/f?a=1", 1) + " ") * n,
    "one encoded URL": lambda n: _encoded("https://h.test/f?" + "a=1&" * 4 * n, 1),
    "encoded slashes": lambda n: "%2F" * 8 * n,
    "brackets": lambda n: "/go?to=%2F(a)" + "?(a)" * 4 * n,
    "file names": lambda n: "/go?to=a" + ".php?a=1" * 3 * n,
}


@pytest.mark.parametrize("name", COSTLY)
def test_the_names_take_linear_work(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    policy = PolicyManager()

    def cost(count: int) -> int:
        text = COSTLY[name](count)
        counts = [0]
        monkeypatch.setattr(A, "WORK", counts)
        policy.redact_secrets(text)
        sanitize_auth_diagnostic(text, max_length=None)
        return counts[0]

    assert cost(2_000) < 5 * cost(500)


@pytest.mark.parametrize(
    "shape",
    [
        lambda n: {"x" * 8 * n + "_token": [f"{i:x}" for i in range(n)]},
        lambda n: {"x" * 8 * n: [f"{i:x}" for i in range(n)]},
        lambda n: {"x" * 120 + "_token": [f"{i:x}" for i in range(n)]},
        lambda n: [{f"{i:x}" + "x" * 100 + "_token": f"{i:x}"} for i in range(n)],
        lambda n: {"token": [["a b"], "a b" * n] * 9},
    ],
)
def test_a_task_takes_linear_work(
    shape: Callable[[int], Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = PolicyManager()

    def cost(count: int) -> int:
        counts = [0]
        monkeypatch.setattr(A, "WORK", counts)
        policy.redact_fields(shape(count))
        return counts[0]

    assert cost(400) < 5 * cost(100)
