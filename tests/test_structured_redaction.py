"""Structured results keep their data through redaction, and redaction never
raises (Consiliency/pmcp#410, #290, #409, #502). Every value is invented."""

from __future__ import annotations

import json
from typing import Any

import pytest

from pmcp.auth import redact_auth_url, sanitize_auth_diagnostic
from pmcp.policy.policy import PolicyManager
from pmcp.secret_registry import register_secret_value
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
