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
from tests.test_redaction_nested_values import _encoded, _Urls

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


def test_a_name_of_a_plain_url_counts_after_a_semicolon() -> None:
    for name in ("code", "key", "ticket"):
        _assert_withheld(f"https://h.test/f?page=2;{name}=quokka;size=10 end", "size")


def test_a_semicolon_without_a_name_belongs_to_the_value() -> None:
    _assert_withheld("GET /f?a=1;sig=red;quokka end", "end")


def test_a_quoted_value_behind_a_link() -> None:
    for link in ("https://h.test/f?token=", "https://h.test/f?a=1&code=", "/f?sig="):
        for quote in "\"'":
            text = f"see {link}{quote}quokka{quote} now"
            _assert_withheld(text, "see", "now", depths=(0,))
            _assert_withheld(text, "see")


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
        "download?sig=quokka",
        "mailto:ann@h.test?sig=quokka",
        "/items(5)?sig=quokka",
        "/f#sig=quokka",
        "/f#token=quokka",
        "/f?a=1#token=quokka",
        # as in a plain URL
        "/f?code=quokka",
        "/f?session=quokka",
        "https://h.test/f?code=quokka",
        "https://h.test/f?key=quokka",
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
    urls = _Urls(700)
    read = 0
    for _ in range(3_000):
        url = urls.url(urls.random.choice([1, 2, 3]), "sig=quokka")
        sure = set(A._nested_pairs(url, sure=True))
        assert sure <= set(A._nested_pairs(url)), url
        read += bool(sure)
    assert read > 1_000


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


@pytest.mark.parametrize(
    "field",
    [
        {"password": "quokka"},
        {"token": "quokka"},
        {"session": "quokka"},
        {"access_token": 'two "words" and a\nquokka'},
        {"client_secret": "C:\\quokka"},
        {"tokens": ["quokka", "ab quokka"]},
        {"text": 'see https://h.test/f?token="quokka" now'},
        {"content": [{"type": "text", "password": "quokka"}]},
        {"password\tquokka": 1},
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


def test_a_task_keeps_ordinary_fields_and_its_shape() -> None:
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
    }
    assert _raw_of(raw) == raw
    link = '<a href="https://h.test/f?a=1&sig={}">x</a>'
    assert _raw_of({"t": link.format("quokka"), "n": [1]}) == {
        "t": link.format("[REDACTED]"),
        "n": [1],
    }
    # only what stands under the key
    assert _raw_of({"token": ["quokka", {"a": "red"}, 5]}) == {
        "token": ["[REDACTED]", {"a": "red"}, 5]
    }


def test_a_task_follows_a_pattern_that_reads_a_key() -> None:
    policy = PolicyManager()
    policy._policy.redaction.patterns = [r'"pin": "?\w+"?']
    policy._compile_redaction_patterns()
    link = '<a href="https://h.test/f?sig={}">x</a>'
    raw = {"pin": "quokka", "a": [{"pin": 1234, "b": link.format("quokka")}]}
    out = policy.redact_fields(raw)
    assert "quokka" not in json.dumps(out) and "1234" not in json.dumps(out)
    assert out["a"][0]["b"] == link.format("[REDACTED]")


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
    "file names": lambda n: "/go?to=a" + ".php?a" * 4 * n,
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
