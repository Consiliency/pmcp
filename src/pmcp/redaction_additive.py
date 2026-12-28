"""The additive redaction rules (Consiliency/pmcp#234).

`sanitize_auth_diagnostic` and `PolicyManager.redact_secrets` first run the
redactor exactly as it was (its URL, Authorization, Bearer, keyword and JWT
rules, then the policy patterns), and then apply these rules to that
redactor's OUTPUT. A rule here can only replace text with the redaction
marker; it never restores anything. So every piece the redactor removed
stays removed, by construction, and these rules can only add.

What they add: separator-anchored keyword rules over a wider key set,
keyword lists, whitespace keywords with a credential-shaped value, Bearer
and Authorization values, secrets in URL query values (percent-decoded),
and shapes that need no keyword -- JWTs, vendor token shapes, prefixed
tokens, PEM private-key blocks and high-entropy runs.

Four guarantees, each tested (`tests/test_redaction_additive.py`,
`tests/test_redaction_478_escaped.py`):

* the floor above;
* JSON: when the text is a JSON document, a replacement is confined to
  string contents, whole escapes at a time, so a document stays a
  document (`_clip_to_json_strings`);
* linear time and memory: every loop and string build adds what it
  iterates over or copies to a test-only work counter (`WORK`);
* escaped context (Consiliency/pmcp#478): the context rules also read up to
  four decoded JSON-escape layers of the RAW input, and an
  Authorization-credential rule reads the raw text and every layer; spans
  map back over whole escapes and are carried through every earlier pass's
  recorded edits (`escape_view_spans`, `transport_spans`). Non-JSON escape
  dialects are not decoded.
"""

from __future__ import annotations

import bisect
import re
import string
from array import array
from collections.abc import Callable, Iterator
from typing import NamedTuple
from urllib.parse import quote, unquote, urlparse

from pmcp.parsing import load_json

#: Test-only work counter. None in production; the complexity tests set it to
#: `[0]`, and every loop and string build below adds what it iterates over
#: or copies, so linear time is asserted on a deterministic count.
WORK: list[int] | None = None


def work(amount: int) -> None:
    if WORK is not None:
        WORK[0] += amount


def unindented_break(text: str) -> bool:
    """Does ``text`` hold a line break with no space, tab or no-break space
    after it? The last break decides; one reverse search."""
    work(len(text))
    last = max(text.rfind("\r"), text.rfind("\n"))
    return last >= 0 and not any(c in " \t\xa0" for c in text[last + 1 :])


#: The query keys whose values the URL rule redacts (the same set as
#: `pmcp.auth.AUTH_SECRET_QUERY_KEYS`; a test pins them equal).
QUERY_SECRET_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "auth",
    "auth_code",
    "authorization",
    "bearer",
    "client_secret",
    "code",
    "id_token",
    "assertion",
    "key",
    "password",
    "refresh_token",
    "saml",
    "secret",
    "session",
    "sid",
    "ticket",
    "token",
    "jwt",
}

#: Query names that carry a signed URL's signature or token: whoever holds the
#: URL holds the access (Consiliency/pmcp#411). Read without an index and with
#: `_` for its joiners (`_names_a_secret`), so `X-Amz-Signature`,
#: `X_Amz_Signature`, `sig[]` and `__hdnea__` are all here. AWS SigV4, and the
#: services that copy its `X-<vendor>-Signature` (Google Cloud Storage,
#: Alibaba OSS, Volcengine TOS); AWS SigV2 and CloudFront (`Signature`); Azure
#: SAS (`sig`); Tencent COS (`q-signature`); Akamai (`hdnea`, `hdnts`,
#: `hdntl`). Not here, because each names a key or a policy and grants nothing
#: without the signature: `AWSAccessKeyId`, `OSSAccessKeyId`, `Key-Pair-Id`,
#: `Policy`, `Expires`. (`GoogleAccessId` is one too, but the base pass
#: withholds it: it holds `sid`.)
_SIGNED_URL_NAME_RE = re.compile(
    r"(?:q_|x_(?:[a-z0-9]+_)?)?signature|sig|hdnea|hdnts|hdntl", re.IGNORECASE
)
#: Akamai's older token, read without an index too. Only with its underscores:
#: `gda` alone is any word.
_AKAMAI_GDA_NAME = "__gda__"
#: Where a word of a joined name starts: at the start, after a `_`, or at a
#: camelCase capital.
_NAME_WORD_START = r"(?:^|_|(?-i:(?<=[a-z0-9])(?=[A-Z])))"
#: Names that hold a signature on some providers (`hmac` on Shopify, `sign` on
#: Tencent CDN and Alipay) and an algorithm, a flag or a word elsewhere
#: (`hmac=sha256`, `sign=leo`): they count only over a hex digest.
_DIGEST_NAME_RE = re.compile(
    _NAME_WORD_START + r"(?:hmac|sign|signature)$", re.IGNORECASE
)
_HEX_DIGEST_RE = re.compile(r"[0-9a-fA-F]{32}")


ADDITIVE_SECRET_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "assertion",
    "auth",
    "aws_access",
    "aws_secret",
    "client_secret",
    "code",
    "cookie",
    "credential",
    "credentials",
    "id_token",
    "jwt",
    "passwd",
    "password",
    "private_key",
    "pwd",
    "refresh_token",
    "saml",
    "secret",
    "secret_access_key",
    "session",
    "set-cookie",
    "sid",
    "tenant-id",
    "tenant_id",
    "token",
}

#: Keys that name a credential only sometimes. A plain word or number after
#: them is kept: `credentials: include` (a fetch mode), `auth=basic`,
#: `auth: none`, `{"code": -32601}` (every JSON-RPC error), `{"code":
#: "not_found"}`. Anything else -- a token, `user:pass`, a path -- is
#: redacted. Every other key in `ADDITIVE_SECRET_KEYS` is strong: its
#: value is redacted whatever it looks like. `tests/test_redaction.py`
#: derives its key-coverage property from both sets, so a key named here but
#: not redacted in every form fails that test.
WEAK_SECRET_KEYS = frozenset({"auth", "code", "credential", "credentials"})

_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"(?![A-Za-z0-9_-])"
)

# --- shape-based redaction (Consiliency/pmcp#234) -----------------------------
#
# The keyword rules below only fire on `<key><sep><value>`; everything else a
# credential can look like is caught by *shape*: a run of token characters whose
# character classes alternate the way random bytes do and English, identifiers,
# hex digests and timestamps do not. tests/test_redaction.py holds the two
# corpora this is tuned against: prose that must survive byte-identical, and
# credentials that must not survive at all. Both are acceptance criteria; a
# redactor tested on only one of them drifts toward redacting everything or
# nothing.

#: A maximal run of token characters. `.` is excluded on purpose so module
#: paths, versions and hostnames split into short words (JWTs, which are
#: dot-joined, have their own rule above). `/` and `+` are included so a classic
#: base64 blob stays one run and is scored whole.
_OPAQUE_RUN_RE = re.compile(r"[A-Za-z0-9_+/-]+={0,2}")
#: Uniform hex, optionally `0x`-prefixed: git SHAs, digests, UUIDs, request ids
#: and the `<Foo object at 0x7f3a2b1c4d50>` in every traceback. Kept.
_UNIFORM_HEX_RE = re.compile(r"^(?:0[xX])?(?:[0-9a-f]+|[0-9A-F]+)$")
_SEGMENT_SPLIT_RE = re.compile(r"[_+/-]+")
#: `-` and `_` join identifiers (`pmcp-7d9f8b6c5-x2k9q`, `x86_64-linux-gnu`);
#: a run containing them is scored segment by segment, never as a whole, or
#: the concatenation of short hyphenated pieces reads as random.
_IDENTIFIER_JOINER_RE = re.compile(r"[_-]")

#: A segment (or a whole run) is "opaque" when it is at least this long ...
_OPAQUE_MIN_SEGMENT = 10
_OPAQUE_MIN_RUN = 16
#: ... and at most this long. Longer is a payload, not a credential: base64
#: image data and encoded files come back through `process_output` with
#: redaction on, and no vendor issues a single unbroken token this long (JWTs
#: are dot-joined and have their own rule; private keys are PEM blocks).
_OPAQUE_MAX_RUN = 256
#: ... and its lower/upper/digit classes change hands at least this many times,
#: at more than this fraction of adjacent positions. camelCase identifiers
#: (`ResourceServerAuthError`: 3/22) and timestamps (`20260922T101500Z`: 3/15)
#: sit under the ratio; random alphanumerics sit far above it.
_OPAQUE_MIN_TRANSITIONS = 3
_OPAQUE_MIN_TRANSITION_RATIO = 0.25

#: Short lowercase prefix, up to two short qualifiers, then a body of 12-256
#: alphanumerics that mixes letters and digits: `sk-live-…`, `ghp_…`,
#: `glpat-…`, `hf_…`, `npm_…`. A prefix is evidence in itself, so the body is
#: held to a weaker test than a bare run (a letter and a digit rather than the
#: transition score). Whole-alpha and whole-numeric bodies are NOT matched:
#: `ghp_abcdefghijklmnop` is the probe tests/test_project_source_consent_policy.py
#: uses to prove the *policy* defaults still apply, and it must stay invisible
#: to this engine or that proof goes vacuous.
_PREFIXED_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"[a-z]{2,8}(?:[_-][a-z0-9]{1,8}){0,2}[_-]"
    r"(?=[A-Za-z0-9]*[0-9])(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{12,256}"
    r"(?![A-Za-z0-9_-])"
)

#: Documented fixed vendor shapes the transition score cannot see. This list is
#: a supplement to the shape rules, not the defence: a prefix nobody listed is
#: still caught above if its body is random. Each entry says why it is here.
_VENDOR_SHAPE_RES = (
    # AWS access key ids: a 4-letter family prefix + 16 upper-alnum. Uniformly
    # upper-case with few digits, so the transition score does not fire.
    re.compile(
        r"(?<![A-Za-z0-9])(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|APKA)"
        r"[A-Z0-9]{16}(?![A-Za-z0-9])"
    ),
    # Slack tokens: `xox[abeprs]-` then numeric segments; only the last segment
    # carries transitions, and on a short one the score misses.
    re.compile(r"(?<![A-Za-z0-9])xox[abeprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9])"),
    # Google API keys: `AIza` + 35 base64url; caught by shape too, listed so the
    # whole key is one replacement.
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])"),
    # PEM private-key blocks: one replacement for the block, not one per line.
    # The body never scans past the next BEGIN: `.*?` alone made every
    # unterminated BEGIN scan to the end of the text, which is quadratic in
    # the number of BEGINs (rev 9: 5.6 s on 264 KB of them; F9 of rev 9's
    # board).
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:(?!-----BEGIN ).)*?"
        r"-----END [A-Z ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
)


#: camelCase never puts two capitals after a lower-case letter; random
#: mixed-case text does so within a few characters.
_CAMEL_BREAKER_RE = re.compile(r"[a-z][A-Z]{2}")
_DIGIT_RUN_RE = re.compile(r"[0-9]+")
_LOWER_RUN_RE = re.compile(r"[a-z]+")


def _char_class(char: str) -> int:
    if char.isdigit():
        return 2
    return 1 if char.isupper() else 0


def _looks_opaque(alnum: str, minimum: int) -> bool:
    """Does an alphanumeric string read as random bytes rather than a name?

    Each clause names the false positive it exists to prevent; the corpora in
    tests/test_redaction.py hold the evidence.
    """
    length = len(alnum)
    if length < minimum or _UNIFORM_HEX_RE.match(alnum):
        return False
    transitions = sum(
        1 for a, b in zip(alnum, alnum[1:]) if _char_class(a) != _char_class(b)
    )
    ratio = transitions / (length - 1)
    if transitions < _OPAQUE_MIN_TRANSITIONS or ratio <= _OPAQUE_MIN_TRANSITION_RATIO:
        return False  # `ResourceServerAuthError`, `20260922T101500Z`, `sha256sum`
    digit_runs = len(_DIGIT_RUN_RE.findall(alnum))
    if digit_runs < 2:
        # Identifiers embed ONE number (`X509Cert`, `Rsa2048Key`,
        # `Oauth2ClientError`, `UnicodeDecodeError`); random text scatters
        # digits. With at most one, demand the mixed-case signature camelCase
        # cannot produce, and a ratio above what acronym-bearing names reach
        # (`parseJSON2Dict`: 0.31, `toHTML5String`: 0.33).
        return ratio > 0.35 and _CAMEL_BREAKER_RE.search(alnum) is not None
    if length < _OPAQUE_MIN_RUN:
        # Short, with two numbers: `s3bucket2024` still carries a whole word.
        longest_word = max(len(run) for run in _LOWER_RUN_RE.findall(alnum + "a"))
        return longest_word <= 4
    return True


def _run_is_opaque(run: str) -> bool:
    if len(run) > _OPAQUE_MAX_RUN:
        return False  # a payload (base64 image data, an encoded file)
    alnum = "".join(c for c in run if c.isalnum())
    if not alnum or _UNIFORM_HEX_RE.match(alnum):
        return False
    if _IDENTIFIER_JOINER_RE.search(run) is None and _looks_opaque(
        alnum, _OPAQUE_MIN_RUN
    ):
        return True  # a bare alphanumeric or classic-base64 run, scored whole
    return any(
        _looks_opaque(segment, _OPAQUE_MIN_SEGMENT)
        for segment in _SEGMENT_SPLIT_RE.split(run.rstrip("="))
    )


def _reads_as_route(run: str) -> bool:
    """Is a long `/`-joined run a URL path rather than a base64 payload?

    A route is short pieces, at least two of them plain words
    (`/api/v1/organizations/acme/secrets/<id>/versions/latest`). Base64 puts
    a `/` every ~64 characters at random, so a payload of any length has
    pieces over `_ROUTE_MAX_PIECE` and, in practice, no two word pieces.
    """
    pieces = run.split("/")
    if max(len(piece) for piece in pieces) > _ROUTE_MAX_PIECE:
        return False
    return sum(1 for piece in pieces if _ROUTE_WORD_RE.fullmatch(piece)) >= 2


#: One replacement: ``text[start:end]`` becomes ``replacement``. Every pass
#: reads the ORIGINAL text and returns spans; nothing is rewritten until
#: `apply_redaction_spans` applies them all at once, so no pass can consume a
#: boundary -- a closing quote, an escaping backslash -- that another pass
#: needs (Consiliency/pmcp#234, revs 2-3: the `Bearer` pass ate a closing
#: quote, the URL pass ate the backslash that escaped one).
Span = tuple[int, int, str]

REDACTED = "[REDACTED]"


def _counted(matches: Iterator[re.Match[str]]) -> Iterator[re.Match[str]]:
    """Each match of a pass, counted as the work of reading it (the
    test-only work counter, `work`)."""
    for match in matches:
        work(match.end() - match.start() + 1)
        yield match


def _run_spans(start: int, run: str) -> list[Span]:
    work(len(run))
    if len(run) > _OPAQUE_MAX_RUN and not _reads_as_route(run):
        # A payload (JPEG base64 starts `/9j/` and carries a `/` every ~64
        # characters): the bound applies to the whole run BEFORE any path
        # splitting, or every piece between two slashes is scored on its own
        # and an ordinary image comes back as `[REDACTED]/[REDACTED]/...`.
        return []
    if "/" in run and (run.startswith("/") or _WORDY_PIECES_RE.search(run)):
        # A path: keep the route and replace only the credential-shaped
        # pieces (`/v1/[REDACTED]/status`), so the reader still learns which
        # endpoint failed. Base64 with `/` in it (an AWS secret key) has no
        # leading slash and no words, and is scored -- and replaced -- whole.
        spans: list[Span] = []
        offset = start
        for piece in run.split("/"):
            if _run_is_opaque(piece):
                spans.append((offset, offset + len(piece), REDACTED))
            offset += len(piece) + 1
        return spans
    return [(start, start + len(run), REDACTED)] if _run_is_opaque(run) else []


#: Two `/`-separated pieces that are plain lower-case words: a route, not a blob.
#: For a run past `_OPAQUE_MAX_RUN`: the longest piece a route may have and
#: the plain-word piece shape `_reads_as_route` counts.
_ROUTE_MAX_PIECE = 64
_ROUTE_WORD_RE = re.compile(r"[a-z]{3,}")
_WORDY_PIECES_RE = re.compile(r"(?:^|/)[a-z]{3,}/(?:[^/]*/)*[a-z]{3,}(?:/|$)")


def fixed_shape_spans(text: str) -> list[Span]:
    """Spans of every token with a fixed form in ``text``: JWTs, the vendor
    supplement and prefixed tokens."""
    work(len(text) * (2 + len(_VENDOR_SHAPE_RES)))  # one scan per pattern
    spans: list[Span] = [
        (m.start(), m.end(), REDACTED) for m in _counted(_JWT_RE.finditer(text))
    ]
    for vendor_re in _VENDOR_SHAPE_RES:
        spans.extend((m.start(), m.end(), REDACTED) for m in vendor_re.finditer(text))
    spans.extend(
        (m.start(), m.end(), REDACTED) for m in _PREFIXED_TOKEN_RE.finditer(text)
    )
    return spans


def _shape_spans(text: str) -> list[Span]:
    """Spans of every credential-shaped run in ``text``: the fixed forms and
    scored opaque runs."""
    spans = fixed_shape_spans(text)
    work(len(text))
    for m in _counted(_OPAQUE_RUN_RE.finditer(text)):
        spans.extend(_run_spans(m.start(), m.group(0)))
    return spans


#: A word (`bucket`, `Token`, `not_found`, `invalid_grant`) or a number (`401`,
#: `-32601`, `0x80070005`), sentence punctuation allowed after it (`token:`,
#: `bucket.`): the values prose and status payloads put after a keyword, and
#: never what a credential looks like.
_PLAIN_WORD_RE = re.compile(r"[A-Za-z_]+")
_NUMBER_RE = re.compile(r"[+-]?[0-9]+|0[xX][0-9a-fA-F]+")


def _is_plain_word_or_number(value: str) -> bool:
    value = value.strip("\"'").rstrip(".:!?")
    return bool(_PLAIN_WORD_RE.fullmatch(value) or _NUMBER_RE.fullmatch(value))


def _value_could_be_a_credential(value: str) -> bool:
    """The test a whitespace-separated keyword value must pass to be redacted.

    Not a plain word or number, and either digit-bearing and 6+ characters
    (`abc123def456`, `hunter2`) or punctuated and 8+ (`secret-bearer`,
    `correct-horse-battery`). `token bucket`, `session expired`, `token v2`
    and `code 401` all fail it; `--token abc123def456` passes.
    """
    value = value.strip("\"'")
    if _is_plain_word_or_number(value):
        return False
    if any(c.isdigit() for c in value):
        return len(value) >= 6
    return len(value) >= 8


#: `code` names a credential in the OAuth sense -- bare (`code=`, the
#: callback parameter) or under one of these qualifiers (`auth_code=`,
#: `device_code=`) -- and is then a weak key: a plain word or number is kept
#: (`{"code": -32601}` is every JSON-RPC error and `{"code": "not_found"}`
#: every REST one), anything else is redacted.
_CODE_QUALIFIERS = frozenset({"", "auth", "authorization", "oauth", "device", "user"})
#: Under a status or descriptive qualifier (`status_code=401`,
#: `error_code=invalid_grant`, `exit_code=137`, `zip_code=94105`,
#: `sqlstate_code=42P01`) `code` names a status, and its value is left to the
#: shape rules, which still catch an opaque one. Under any OTHER qualifier
#: (`otp_code=`, `mfa_code=`, `verification_code=`, `recovery_code=`) it is
#: a weak key: a credential-shaped value is redacted, as main redacted it.
#: An unknown qualifier therefore fails closed. Matched against the
#: qualifier's last `_`/`-` segment. Nothing here names a credential or a
#: redeemable value: `key_code`, `promo_code`, `coupon_code` and
#: `discount_code` are weak keys (tests/_redaction_grammar.py states this set
#: as an accepted class and a test pins the two equal).
_STATUS_CODE_QUALIFIERS = frozenset(
    {
        "status",
        "error",
        "exit",
        "http",
        "response",
        "return",
        "result",
        "reason",
        "zip",
        "postal",
        "country",
        "lang",
        "language",
        "currency",
        "iso",
        "area",
        "region",
        "locale",
        "event",
        "op",
        "opcode",
        "char",
        "byte",
        "source",
        "color",
        "colour",
        "product",
        "item",
        "sku",
        "sqlstate",
        "state",
        "exception",
        "fault",
        "ret",
        "rc",
        "err",
        "errno",
    }
)


def _last_segment(qualifier: str) -> str:
    return re.split(r"[_-]", qualifier.rstrip("_-").lower())[-1]


#: Where a key may start in addition to after a non-identifier character:
#: right after a JSON escape (`\\n`, `\\t`, `\\b`, `\\f`, `\\"`, `\\\\`, `\\/`,
#: `\\u00a0`). `process_output` serialises a dict leaf with
#: `json.dumps(ensure_ascii=True)`, so every control character, every
#: non-ASCII character and 25 of the 29 `str.isspace()` characters reach the
#: redactor as an escape whose last character is alphanumeric
#: (`\\u00a0password=`), which would otherwise read as a glued prefix. Main's
#: `\\b[A-Za-z0-9_-]*` swallowed the escape's tail and redacted (F3 of rev 9's
#: board).
_JSON_ESCAPE_BOUNDARY = r"(?<=\\[nrtbf/\"\\])|(?<=\\u[0-9a-fA-F]{4})"
#: ... and what a qualifier or a glued prefix may NOT start on: the tail of
#: such an escape (the `u00a0` of `\\u00a0password`, the `n` of
#: `\\npassword`), which would otherwise be read as part of the key. The key
#: NAME may start there (`\\token=x` is `token` in raw text), and anything
#: else after a backslash may be a qualifier or glued prefix
#: (`DOMAIN\\password=`, `C:\\secret=`, `\\dbpassword=`), as `\\b` made it on
#: main (F8 of rev 9's board).
_NOT_ON_AN_ESCAPE_TAIL = r"(?!(?<=\\)(?:[nrtbf]|u[0-9a-fA-F]{4}))"
#: A whitespace character as `json.dumps` spells it: `\t \n \r \f`, or a
#: `\uXXXX` escape of one of the other `str.isspace()` characters. Between
#: `Bearer`/`Authorization:` and a value in a serialised leaf, main's
#: `\s+[^\s,;]+` took such an escape as part of the value and redacted it
#: with the token (`Bearer \u2006(tok)`); here it is part of the separator.
_JSON_SPACE_ESCAPE = (
    r"\\(?:[tnrf]|u(?:000[bB]|001[c-fC-F]|0085|00[aA]0|1680|200[0-9aA]"
    r"|202[89fF]|205[fF]|3000))"
)


def _secret_key_alternation() -> str:
    return "|".join(
        [
            *sorted(re.escape(key) for key in ADDITIVE_SECRET_KEYS),
            r"api[_-]?key",
            r"private[_-]?key",
        ]
    )


#: `<identifier><sep><value>` where the identifier's LAST segment is a secret
#: key. Last, not any: `token_type=Bearer`, `token_endpoint=` and `secret_arn=`
#: name a type, an endpoint and an ARN, and the pre-#234 containing match
#: (`unicode`, `encoded`, `tokenizer`) is how prose got mangled. Segments are
#: `_`/`-` joined or camelCase (`accessToken`). The separator is `:` or `=`
#: with optional quotes around key and value so JSON (`"password": "x"`) is
#: covered -- a quoted value runs to its CLOSING quote, past any escaped one
#: (`"a\\"hunter2"`), or the tail after the escape survives, and never past
#: a newline (a JSON string cannot hold one). It needs its closing quote:
#: the redactor sees whole values because every surface redacts BEFORE it
#: cuts (`sanitize_auth_diagnostic`, and `PolicyManager.process_output` over a
#: bounded window), so an unterminated value is the server's own text, not
#: ours to guess at -- except an UNTERMINATED opening quote followed by a
#: bare run to whitespace, a list separator or the end (`password="hunter2`,
#: `api_key='abc`): main's policy defaults took the run after the quote, so
#: this does too (N5). Bare whitespace is NOT a separator here (see
#: `_KEYWORD_WS_RE`). A key starts at a non-identifier character, at a single
#: `:` (`Database:Password=`, .NET configuration; not `::`, a path, and not
#: inside an `arn:`/`urn:` resource name, see `_RESOURCE_NAME_RE`), after a
#: backslash (`DOMAIN\\password=`), or right after a JSON escape
#: (`_JSON_ESCAPE_BOUNDARY`) -- `main`'s containing match covered all of
#: these, and the bar is never worse than `main`. The separator is `:` or
#: `=`, Ruby's `=>`, httpie's `:=`, a run of up to four `:`/`=` (`===`,
#: `=:`), or `==` when nothing but the value follows it (`password==hunter2`
#: is httpie's query syntax); a separator holding `==` or `::` (`if token ==
#: expected`, `token::Type`) is a comparison or a path unless the value is
#: credential-shaped. The value
#: may sit on the NEXT line when that line is indented (YAML block style,
#: pretty-printed JSON) or starts with a quote, or -- unindented -- when the
#: value is credential-shaped (`password:\r\nhunter2`, as main redacted it);
#: `token:\nthe bearer of` and `token:\n  - a bullet` are prose. The next
#: line never opens on a `--` flag or a lone `-`/`*`/`#`/`>` marker followed
#: by whitespace; a marker glued to the value is part of it
#: (`password:\n  -hunter22`, as main redacted it). Horizontal whitespace is
#: every `str.isspace()` character but `\r`/`\n`; a line break is any run of
#: `\r`/`\n` with whitespace between (blank lines, a bare CR, HTTP header
#: folding, Windows dumps), before or after the operator -- rev 9 took
#: exactly `\r?\n` after it and regressed against main's `[\s:=]+` (F4 of
#: rev 9's board). A bare value ends at whitespace, a quote or a list
#: separator (`,`, `;`, or `&` -- a query string's) and at nothing else,
#: except that it never STARTS on `[` or `{` (`"password": [\n  "x"\n]` is a
#: list -- `_keyword_list_spans` redacts its quoted elements instead; the
#: one `[` allowed is the marker's own, so `token=[REDACTED]abc123def456`
#: is still one value) and
#: never ENDS on a closing bracket or a backslash (the `\\`
#: before a quote in a JSON-serialised string escapes that quote; eating it
#: breaks the document): `password=(Xk9mQ2vL)` is one value, punctuation and all,
#: while the `}` of `{"password": [REDACTED]}` stays with the object.
#: The opening quote of what looks like a quoted value, when the content
#: then starts with a JSON structural character: `…token: ", "next": …` is a
#: key at the END of a JSON string, and this quote closes that string. Only
#: consulted after an UNQUOTED key -- after `"password": "` the quote always
#: opens a value, whatever it holds (`", secret"` is a valid password).
_STRADDLE_RE = re.compile(r"[^\S\r\n]*[,:\]}]")

#: Every bare scalar `json.dumps` emits (`allow_nan=True` is its default):
#: after a quoted key it is a JSON literal, and it is left alone, as main left
#: it -- redacting it would make the document invalid (`NaN`, `Infinity`) or
#: change the leaf's type (`{"max_tokens": 1024}`). Numeric secrets under a
#: quoted key are Consiliency/pmcp#290's scope.
_JSON_SCALAR_RE = re.compile(
    r"null|true|false|NaN|-?Infinity"
    r"|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
)

#: A line break inside a separator: any run of `\r`/`\n`, with any whitespace
#: around it, that ends before a visible character.
_BREAK = r"[^\S\r\n]*[\r\n]\s*"

_KEYWORD_KEY_SEP = (
    r"(?P<key>(?P<qualifier>(?:(?<![A-Za-z0-9])(?<!::)|"
    + _JSON_ESCAPE_BOUNDARY
    + r")(?:"
    + _NOT_ON_AN_ESCAPE_TAIL
    + r"(?:[A-Za-z0-9]+[_-]){1,8})?"
    r"(?:(?-i:[A-Za-z][a-z]*(?=[A-Z])))?)"
    r"(?P<glued>(?:" + _NOT_ON_AN_ESCAPE_TAIL + r"[A-Za-z0-9]{1,24}?)?)"
    rf"(?P<name>{_secret_key_alternation()})(?:[_-]?(?:id|key)|s)?"
    r"(?P<extra>(?:[_-]*[A-Za-z0-9]){0,24}[_-]*))"
    r"(?P<sep>[\"']?\s*(?:=>|:=(?![:=])|[:=]{2,4}(?![:=])|[:=](?!=))"
    r"(?:" + _BREAK + r"(?=\S)(?!--|[-*#>](?:\s|$))|[^\S\r\n]*))"
)
#: The run a bare value is made of.
_BARE_RUN = r"[^\s\"',;&]*[^\s\"',;&)\]}\\]"
_KEYWORD_SEP_RE = re.compile(
    _KEYWORD_KEY_SEP
    + r"(?P<value>\"[^\"\\\n]*(?:\\.[^\"\\\n]*)*\"(?![A-Za-z0-9_])|'[^'\\\n]*(?:\\.[^'\\\n]*)*'(?![A-Za-z0-9_])"
    # an unterminated opening quote, then a bare run to whitespace, a list
    # separator, the end, or a double quote (the end of the JSON string a
    # single-quoted value sits in)
    r"|[\"'](?=" + _BARE_RUN + r"(?:[\s,;&\"]|$))" + _BARE_RUN + r"(?!')"
    r"|(?!\{)(?!\[(?!REDACTED\]))" + _BARE_RUN + r")",
    re.IGNORECASE,
)
#: An AWS ARN or a URN: a key inside one names a resource
#: (`arn:aws:secretsmanager:…:secret:Name`,
#: `urn:ietf:params:oauth:token-type:access_token`), it is not one.
_RESOURCE_NAME_RE = re.compile(r"\b[au]rn:[^\s\"'<>]*", re.IGNORECASE)

#: The same keyword and separator followed by a flat list (`"password":
#: ["hunter2"]`, pretty-printed or not): each quoted element is a value of the
#: key. No nested brackets -- a list of objects carries its own keys.
#: A key that is itself declared (`secret_access_key` is one key, not
#: `secret` + a suffix): the suffixed-key gate does not apply to it.
_DECLARED_KEY_RE = re.compile(
    rf"(?:{_secret_key_alternation()})(?:[_-]?(?:id|key)|s)?", re.IGNORECASE
)
#: A literal array: quoted strings or JSON scalars separated by commas --
#: nothing bare. `[x", "b": "]` after `token: ` inside a string leaf is not an
#: array (the scan would run past the string's closing quote), while
#: `["first]", "hunter2"]` is one (a `]` inside a quoted element is text).
_LIST_ELEMENT = r"(?:\"[^\"\\\n]*(?:\\.[^\"\\\n]*)*\"|'[^'\\\n]*(?:\\.[^'\\\n]*)*'|-?[0-9][0-9.eE+-]*|null|true|false)"
#: Unambiguous: each run of whitespace has exactly one place to go (a
#: missing `]` backtracks over it once, not over every way of splitting it
#: between three `\s*`, which was cubic -- rev 15's board).
_LIST_BODY = (
    r"(?P<list>\[\s*(?:"
    + _LIST_ELEMENT
    + r"\s*(?:,\s*"
    + _LIST_ELEMENT
    + r"\s*)*(?:,\s*)?)?\])"
)
_KEYWORD_LIST_RE = re.compile(
    _KEYWORD_KEY_SEP + _LIST_BODY,
    re.IGNORECASE,
)
_QUOTED_RE = re.compile(
    r"\"[^\"\\\n]*(?:\\.[^\"\\\n]*)*\"|'[^'\\\n]*(?:\\.[^'\\\n]*)*'"
)

#: A bare keyword (or `--keyword` flag) followed by whitespace and a value that
#: could be a credential (`_value_could_be_a_credential`). This is what keeps
#: `--token abc123def456` redacted without redacting the second word of
#: `token bucket`, `secret ingredient` or `session expired`. A `param=value`
#: after the keyword (`token expires_in=3600`) is not its value either. `code`
#: never fires here: `exit code 137`, `status code 401`, `zip code 94105`.
#: The whitespace may include a newline into an indented line (a folded
#: header: `x-api-key\n  abc123def456`), gated by the same value test. A
#: value is never a flag or a bullet: not `--…` (`secret --bucket` is a flag
#: after a word) and not a lone `-`, `*`, `#` or `>` followed by whitespace or
#: the end (`token:\n  - item` is a bullet). A single marker glued to the
#: value is part of it: `token -abc123def`, `password\n  -hunter22` (a
#: base64url secret can start with `-`) are redacted, as on main. The flag
#: may be `--`, a single `-`, `_` or any run of them (`java -jar x.jar
#: -password hunter22x`; N9 of the rev-10 audit), and the qualifier may have
#: any number of joined segments, as main's `[A-Za-z0-9_-]*` did: the match
#: can only start where an identifier starts (the lookbehind), so an
#: unbounded qualifier stays linear here, unlike the keyed rule's, which may
#: restart after every joiner and is bounded instead.
_KEYWORD_WS_RE = re.compile(
    r"(?P<key>(?:(?<![A-Za-z0-9_-])|"
    + _JSON_ESCAPE_BOUNDARY
    + r")[_-]*(?:"
    + _NOT_ON_AN_ESCAPE_TAIL
    + r"(?:[A-Za-z0-9]+[_-]+)+)?"
    r"(?:(?-i:[A-Za-z][a-z]*(?=[A-Z])))?"
    r"(?P<glued>(?:" + _NOT_ON_AN_ESCAPE_TAIL + r"[A-Za-z0-9]{1,24}?)?)"
    rf"(?P<name>{_secret_key_alternation()})(?:[_-]?(?:id|key)|s)?"
    r"(?:[_-]*[A-Za-z0-9]){0,24}[_-]*)"
    r"(?P<sep>[^\S\r\n]+|" + _BREAK + r")"
    r"(?![A-Za-z_-]+=[^=])(?!--|[-*#>](?:\s|$))(?P<value>[^\s\"',;()\[\]{}]*[^\s\"',;()\[\]{}\\])",
    re.IGNORECASE,
)

#: `Bearer <token>` -- the HTTP scheme, so anything after it that is not a word
#: is a token, wherever it stands: `X-Auth: Bearer x`, `session=Bearer x`
#: (rev 9 excluded a preceding `:`/`=` and leaked those; F2 of its board).
#: Bearer as a VALUE is already excluded by the rest: `token_type=Bearer
#: expires_in=3600` (the lookahead: a `param=value` is not a token),
#: `token_type: Bearer` and `{"token_type": "Bearer"}` (nothing follows but
#: a quote, a comma or the end). Not `Bearer realm="x"` (a challenge's own
#: parameters, the lookahead), not `Missing bearer token` or `the bearer of
#: bad news` (plain words, the callback). `(?<![A-Za-z0-9_-])` rather than
#: `\b`: on main `\bbearer` fired inside `secret-bearer failed` and
#: redacted `failed`; a JSON escape before it is a boundary too
#: (`\u00a0Bearer x` in a serialised leaf). A token may be wrapped in a quote
#: or bracket that closes right after it (`Bearer "x"`, `Bearer (x)`, N7 of
#: the rev-10 audit): the inside is redacted and the wrapping kept. Otherwise
#: the value stops at a quote or bracket: `{"password": "hunter2 Bearer x"}`
#: must keep its closing quote for the keyword pass, not lose it to this one.
#: It never ends on a backslash either: in a serialised leaf the token reads
#: `Bearer hunter2tok\"`, and eating the `\` un-escapes the quote.
_BEARER_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_-])|" + _JSON_ESCAPE_BOUNDARY + r")"
    r"(?P<key>bearer(?:(?:[^\S\r\n]|" + _JSON_SPACE_ESCAPE + r")+|" + _BREAK + r"))"
    r"(?![A-Za-z_-]+=[^=])"
    r"(?:[\"'(\[{<](?=[^\s,;\"'()\[\]{}<>\\]+[\"')\]}>]))?"
    # a value never starts on a whitespace escape: the separator's own `+`
    # would give one back and read it as the value (`Bearer\u3000[...]`).
    # One character of lookahead; asking whether a run of escapes is
    # followed by a value instead rescanned the run at every split of the
    # separator -- quadratic on `bearer` + many `\n` escapes, which the
    # quantifier sweep caught. So `Bearer\r\na-b=x` inside a JSON string
    # (a pair after the scheme, escapes between) is left to the base pass.
    r"(?!" + _JSON_SPACE_ESCAPE + r")"
    r"(?P<value>[^\s,;\"'()\[\]{}<>]*[^\s,;\"'()\[\]{}<>\\])",
    re.IGNORECASE,
)


#: `Authorization: Bearer x`, `Authorization=x`, and JSON `"authorization":
#: "Bearer x"` (the key may be quoted). A quoted value is redacted WHOLE
#: between its quotes -- a header value can hold spaces (`Basic dXNl cg==`
#: is malformed but leaks the same) and punctuation -- and a bare value is
#: an optional HTTP auth scheme word (`Basic dXNl…` goes whole, as on main)
#: then a run to whitespace, a quote or a list separator -- unless it is a plain word
#: or number (`authorization: none`, `Authorization: required`), which is
#: prose (`Set the Authorization:\nheader first` is a sentence). A value
#: wrapped in a bracket or quote after the scheme (`Authorization: [x]`,
#: `Authorization: Bearer "x"`, N6 of the rev-10 audit) has its inside
#: redacted -- except after a quoted key, where `"Authorization": [1.5]` is
#: JSON structure. The separator may hold line breaks on either side of the
#: operator, as main's `\s*[:=]\s*` did.
_AUTHORIZATION_RE = re.compile(
    r"authorization[\"']?(?:\s|" + _JSON_SPACE_ESCAPE + r")*[:=]"
    r"(?:" + _BREAK + r"(?=\S)(?!--|[-*#>](?:\s|$))"
    r"|(?:[^\S\r\n]|" + _JSON_SPACE_ESCAPE + r")*)"
    r"(?:(?P<quoted>\"[^\"\\\n]*(?:\\.[^\"\\\n]*)*\"(?![A-Za-z0-9_])|'[^'\\\n]*(?:\\.[^'\\\n]*)*'(?![A-Za-z0-9_]))"
    r"|(?:(?:bearer|basic|digest|negotiate|ntlm|token)"
    r"(?:[^\S\r\n]|" + _JSON_SPACE_ESCAPE + r")+)?"
    r"[\"'(\[{<](?P<inner>[^\s,;\"'()\[\]{}<>\\]+)[\"')\]}>]"
    r"|(?P<bare>(?![\[{])(?:(?:bearer|basic|digest|negotiate|ntlm|token)[^\S\r\n]+)?"
    r"[^\s,;\"']*[^\s,;\"')\]}\\]))",
    re.IGNORECASE,
)

#: A URL in free text; trailing sentence punctuation is handed back.
URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)


#: A separator whose (last) line break is followed by no indentation:
#: `unindented_break`, one reverse search (a regex
#: anchored at the end restarts at every break).


def _in_resource_name(text: str) -> Callable[[int], bool]:
    """Is a position inside an `arn:`/`urn:` resource name? The names are
    disjoint and ascending (one `finditer`), so each question is one binary
    search: asking every range for every keyword match was quadratic (B-4 of
    rev 12's board)."""
    ranges = [(m.start(), m.end()) for m in _RESOURCE_NAME_RE.finditer(text)]
    starts = [a for a, _ in ranges]
    work(len(text))

    def inside(position: int) -> bool:
        work(1)
        i = bisect.bisect_right(starts, position) - 1
        return i >= 0 and position < ranges[i][1]

    return inside


def _keyword_sep_spans(text: str) -> list[Span]:
    work(len(text))  # the pass's scan
    spans: list[Span] = []
    in_resource_name = _in_resource_name(text)
    for match in _counted(_KEYWORD_SEP_RE.finditer(text)):
        if in_resource_name(match.start()):
            continue  # `arn:…:secret:Name` names a secret, it is not one
        name = match.group("name").lower()
        if name in WEAK_SECRET_KEYS and _is_plain_word_or_number(match.group("value")):
            continue
        if unindented_break(match.group("sep")) and not (
            match.group("value")[0] in "\"'"
            or _value_could_be_a_credential(match.group("value"))
        ):
            continue  # `token:\nthe bearer of`: a sentence, not a value
        if name == "code":
            qualifier = (
                (match.group("qualifier") + match.group("glued")).rstrip("_-").lower()
            )
            if qualifier not in _CODE_QUALIFIERS and (
                _last_segment(qualifier) in _STATUS_CODE_QUALIFIERS
                or not _value_could_be_a_credential(match.group("value"))
            ):
                continue  # `status_code=401`; `otp_code=abc123def456` is redacted
        start, end = match.start("value"), match.end("value")
        value = match.group("value")
        sep = match.group("sep")
        if ("==" in sep or "::" in sep) and not _value_could_be_a_credential(
            value.strip("\"'")
        ):
            # `if token == expected:` compares, `token::Type` is a path;
            # `password == hunter2` assigns
            continue
        if match.group("glued") or (
            match.group("extra")
            and not _DECLARED_KEY_RE.fullmatch(
                text, match.start("name"), match.end("extra")
            )
        ):
            # `CLIENTSECRET=`, `dbpassword=` (a prefix glued on with no case
            # or separator boundary) and suffixed keys: a secret only when
            # the value looks like one
            # `password_confirmation=`, `passwordHash=`, `secret_value=`: a
            # suffixed key is only a secret when its value looks like one
            # (`token_type=bearer`, `password_length=12` are not)
            inner = value[1:-1] if value[0] in "\"'" else value
            if (
                "://" in inner
                or inner.lower().startswith("arn:")
                or not _value_could_be_a_credential(inner)
            ):
                continue  # `token_endpoint=https://…`, `secret_arn=arn:…` name things
        if (
            match.group("sep")[:1] in "\"'"
            and value[0] not in "\"'"
            and _JSON_SCALAR_RE.fullmatch(value)
        ):
            # A quoted key -- JSON (or a Python/JS literal): a bare scalar is
            # a JSON literal, left as main left it (`_JSON_SCALAR_RE`)
            continue
        if (
            value[0] in "\"'"
            and match.group("sep")[:1] not in "\"'"
            and (
                _STRADDLE_RE.match(value, 1)
                # the OTHER quote, unescaped, inside: the value runs across a
                # JSON string boundary (`…password='x"], "k": "y'`)
                or ('"' if value[0] == "'" else "'") in value[1:-1].replace("\\\\", "")
            )
        ):
            continue  # the quote closes the string this key sits in
        if value[0] in "\"'" and (len(value) == 1 or value[-1] != value[0]):
            # An unterminated opening quote: the run after it. Ended by a
            # double quote, it may be the end of the JSON string a
            # single-quoted value sits in (`{"a": "password='x", …}`): only
            # a credential-shaped run is a value there.
            if text[end : end + 1] == '"' and not _value_could_be_a_credential(
                value[1:]
            ):
                continue
            spans.append((start + 1, end, REDACTED))
            continue
        if value[0] in "\"'":
            # Redact INSIDE the quotes: `{"password": "[REDACTED]"}` is still
            # JSON, so a structured result round-trips as a dict (main's did).
            start, end = start + 1, end - 1
        spans.append((start, end, REDACTED))
    return spans


def _keyword_list_spans(text: str) -> list[Span]:
    work(len(text))  # the pass's scan
    spans: list[Span] = []
    in_resource_name = _in_resource_name(text)
    for match in _counted(_KEYWORD_LIST_RE.finditer(text)):
        if in_resource_name(match.start()):
            continue
        name = match.group("name").lower()
        if (
            name == "code"
            and _last_segment(match.group("qualifier")) in _STATUS_CODE_QUALIFIERS
        ):
            continue  # `error_codes: [...]` are diagnostics, as in the scalar pass
        base = match.start("list")
        for element in _QUOTED_RE.finditer(match.group("list")):
            inner = element.group()[1:-1]
            # An empty element needs no case: a zero-length span is a no-op.
            if name in WEAK_SECRET_KEYS and _is_plain_word_or_number(inner):
                continue
            spans.append(
                (base + element.start() + 1, base + element.end() - 1, REDACTED)
            )
    return spans


def _is_single_case(word: str) -> bool:
    """`CLIENTSECRET`, `clientsecret`, `Clientsecret` -- one word, case-folded.
    Not `Ed25519PrivateKey` (`str.istitle` would accept that)."""
    return (
        word.isupper() or word.islower() or (word[:1].isupper() and word[1:].islower())
    )


#: An acronym glued to a Titlecase word: `PGPassword`, `DBPassword`,
#: `APIToken` (N4b of the rev-10 audit). Not `Ed25519PrivateKey`.
_ACRONYM_TITLE_RE = re.compile(r"[A-Z0-9]{1,8}[A-Z][a-z]+")


def _keyword_ws_spans(text: str) -> list[Span]:
    work(len(text))  # the pass's scan
    return [
        (match.start("value"), match.end("value"), REDACTED)
        for match in _counted(_KEYWORD_WS_RE.finditer(text))
        if match.group("name").lower() != "code"
        and _value_could_be_a_credential(match.group("value"))
        # a glued prefix (`CLIENTSECRET abc…`) only on a single-case key or
        # an acronym + Titlecase one (`PGPassword abc…`): any other
        # mixed-case identifier (`Ed25519PrivateKey X509Cert`) is prose
        and (
            not match.group("glued")
            or _is_single_case(match.group("key").lstrip("-_"))
            or _ACRONYM_TITLE_RE.fullmatch(match.group("key").lstrip("-_")) is not None
        )
        and "://" not in match.group("value")
        and not match.group("value").lower().startswith("arn:")
    ]


def _bearer_spans(text: str) -> list[Span]:
    work(len(text))  # the pass's scan
    return [
        (match.start("value"), match.end("value"), REDACTED)
        for match in _counted(_BEARER_RE.finditer(text))
        if not _is_plain_word_or_number(match.group("value"))
        and not (
            unindented_break(match.group("key"))
            and (
                # a flag or a lone bullet on the next line (the value holds no
                # whitespace, so a one-character marker is the bullet case)
                match.group("value").startswith("--")
                or (
                    match.group("value")[0] in "-*#>" and len(match.group("value")) == 1
                )
                or not _value_could_be_a_credential(match.group("value"))
            )
        )
    ]


def _authorization_spans(text: str) -> list[Span]:
    work(len(text))  # the pass's scan
    spans: list[Span] = []
    for match in _counted(_AUTHORIZATION_RE.finditer(text)):
        key_end = match.start() + len("authorization")
        quoted_key = text[key_end : key_end + 1] in ('"', "'")
        quoted = match.group("quoted")
        if quoted is not None:
            if not quoted_key and _STRADDLE_RE.match(quoted, 1):
                continue  # the quote closes the string this key sits in
            spans.append((match.start("quoted") + 1, match.end("quoted") - 1, REDACTED))
            continue
        if match.group("inner") is not None:
            if not quoted_key:  # `"Authorization": [1.5]` is JSON structure
                spans.append((match.start("inner"), match.end("inner"), REDACTED))
            continue
        bare = match.group("bare")
        if quoted_key and _JSON_SCALAR_RE.fullmatch(bare):
            continue  # a JSON literal after a quoted key: same rule as above
        if not _is_plain_word_or_number(bare):
            spans.append((match.start("bare"), match.end("bare"), REDACTED))
    return spans


#: Percent-decoding a query value and asking the engine about it can meet
#: another encoded URL inside; three levels is more than any real URL nests
#: (a redirect inside a redirect), and past that the value is treated as
#: covered -- redacted -- rather than decoded again. Downstream-controlled
#: text must not be able to recurse the diagnostic path to death.
_MAX_DECODE_DEPTH = 3

Covers = Callable[[str], bool]


#: An index in a query name (`token[0]`, `token[]`): dropped.
_QUERY_NAME_INDEX_RE = re.compile(r"\[[0-9]*\]")
#: What else joins the words of a query name (`api.key`, `api+key`, `api:key`,
#: `user[password]`): any run of anything but letters and digits, read as `_`.
_QUERY_NAME_JOINER_RE = re.compile(r"[\W_]+")
#: The families read across those joiners (Consiliency/pmcp#422): only names
#: that always mean a credential, as whole words. `key` alone is not one, so
#: `sort-key` and `x-key` stay visible, and neither are `code`, `session` or
#: `ticket`: `code[]=SKU-12345` and `ticket[0]=OPS-12345` are ordinary data.
#: The first group also counts with a suffix (`token.x`); the second only as
#: the last word, because `private.key.path` and `jwt.issuer` name other things.
_STRONG_QUERY_FAMILY_RE = re.compile(
    _NAME_WORD_START
    + r"(?:(?:token|api_?key|password|passwd|secret(?:_?key)?)s?(?:_|$)"
    r"|(?:pwd|jwt|private_?key)s?$)",
    re.IGNORECASE,
)
#: Names that hold a credential or something harmless (`access_key=readonly`,
#: `session[id]=12`, `credentials[]=include`): they count only as the last word
#: and over a value that looks like a credential. No rule read `access_key`
#: before, in any spelling, so it is read here in its own (`accessKey`) too.
_SHAPED_QUERY_FAMILY_RE = re.compile(
    _NAME_WORD_START + r"(?:access_?key|session_?id|credential)s?$", re.IGNORECASE
)


#: Names the base pass withholds in any URL and no rule here reads.
_BASE_ONLY_NAMES = frozenset({"code", "session", "sid"})
#: Where the query of a URL inside a name or a value starts.
_INNER_QUERY_RE = re.compile(r"[?#]")


def _decoded_name(key: str) -> str:
    """``key`` percent-decoded until nothing changes, at most
    `_MAX_DECODE_DEPTH` times: a URL that was encoded twice on its way into a
    log spells `token.x` as `token%252Ex`."""
    for _ in range(_MAX_DECODE_DEPTH):
        work(len(key))
        decoded = unquote(key)
        if decoded == key:
            break
        key = decoded
    return key


def _joined_name(name: str) -> str:
    """A decoded query name with one `_` for each run of joiners:
    `user[api.key]` is `user_api_key`. The caller has dropped its index."""
    return _QUERY_NAME_JOINER_RE.sub("_", name).strip("_")


def _names_a_secret(key: str, value: str, *, nested: bool = False) -> bool:
    """Does the raw query pair ``key=value`` hold a secret by its name, where
    `QUERY_SECRET_KEYS` and the keyword passes do not see it: a signed URL's
    signature, or a credential family spelled with other joiners?

    The joined name is read with `_` for its joiners. `api.key` is then
    `api_key`, whose value is withheld whatever it is. A name with a suffix
    (`token.x`) counts only when its value looks like a credential:
    `token.x=quokka` and `token.type=bearer` are kept, although the base pass
    withholds `token_x=quokka`. A leading `amp;` is an HTML-escaped `&`. When a
    URL is itself the query of another one (`?https://h.test/f?sig=x`), the
    name is what stands after the last `?` or `#`: the signature names are read
    there too. The other names count at the end of a longer one in any case.

    ``nested``: the pair stood encoded in the value of another query, where the
    base pass does not read it. So a plain `token=` counts here as well, but not
    over a number (`max_tokens=512`). So do `session=`, `sid=` and `code=`, the
    last over three characters or more, as in a plain URL."""
    decoded = _decoded_name(key).removeprefix("amp;")
    if nested:
        plain = _INNER_QUERY_RE.split(decoded)[-1].lower()
        if plain in _BASE_ONLY_NAMES and (plain != "code" or len(value) >= 3):
            return True
    decoded = _QUERY_NAME_INDEX_RE.sub("", decoded)  # for every rule below
    name = _joined_name(decoded)
    for alone in {decoded, _INNER_QUERY_RE.split(decoded)[-1].removeprefix("amp;")}:
        if (
            _SIGNED_URL_NAME_RE.fullmatch(_joined_name(alone)) is not None
            or alone.lower() == _AKAMAI_GDA_NAME
        ):
            return True
    work(len(value))
    shown = unquote(value)
    if _DIGEST_NAME_RE.search(name) and _HEX_DIGEST_RE.search(shown):
        return True
    if (
        _SHAPED_QUERY_FAMILY_RE.search(name)
        and "://" not in shown
        and _value_could_be_a_credential(shown)
    ):
        return True
    if _STRONG_QUERY_FAMILY_RE.search(name) is None:
        return False
    if name == unquote(key) and not (nested and _NUMBER_RE.fullmatch(shown) is None):
        return False  # an undecorated name is the base pass's to read
    return name.lower() in QUERY_SECRET_KEYS or bool(
        _keyword_sep_spans(f"{name}={shown}")
    )


def _url_component_spans(
    base: int, raw_url: str, depth: int, covers: Covers | None
) -> list[Span]:
    """The parts of one URL `redact_auth_url` would strip or redact, as spans
    over the text the URL sits in: the userinfo (dropped), each value under an
    `QUERY_SECRET_KEYS` key (`[REDACTED]`), and the fragment (dropped). The
    names `_names_a_secret` recognises are not read here: in the base pass's
    output an escaped line break after a URL is part of its last value
    (`sig=1%5CnERROR`), so `_query_value_spans` reads them in the raw text.

    Spans, not a rewrite: a rewritten URL would be one span containing the
    query, and every keyed or shape span inside that query (`?pwd=hunter2`,
    `?access=ghp_…`, a JWT under a harmless key) would be dropped as
    "contained" -- rev 5's regression against main. The path is left to the
    shape pass, which sees it like any other text.
    """
    work(len(raw_url))
    spans: list[Span] = []
    scheme_end = raw_url.find("://")
    netloc_start = scheme_end + 3 if scheme_end >= 0 else 0
    netloc_end = len(raw_url)
    for stop in "/?#":
        index = raw_url.find(stop, netloc_start)
        if index >= 0:
            netloc_end = min(netloc_end, index)
    at = raw_url.rfind("@", netloc_start, netloc_end)
    if at >= 0:
        # the userinfo, as a marker: the additive rules only ever write one
        spans.append((base + netloc_start, base + at, REDACTED))
    fragment = raw_url.find("#")
    if fragment >= 0:
        spans.append((base + fragment + 1, base + len(raw_url), REDACTED))
    query_start = raw_url.find("?")
    if query_start >= 0:
        query_end = fragment if fragment > query_start else len(raw_url)
        position = query_start + 1
        for pair in raw_url[query_start + 1 : query_end].split("&"):
            key, equals, value = pair.partition("=")
            value_start = position + len(key) + 1
            if equals and value and unquote(key).lower() in QUERY_SECRET_KEYS:
                spans.append(
                    (base + value_start, base + value_start + len(value), REDACTED)
                )
            elif (
                equals
                and value
                and "%" in key
                and _covers_anything(f"{unquote(key)}={unquote(value)}", depth, covers)
            ):
                # `?api%2Dkey=hunter2`: the encoded key hides it from the
                # keyword passes, which read the raw text
                spans.append(
                    (base + value_start, base + value_start + len(value), REDACTED)
                )
            elif (
                equals
                and "%" in value
                and _covers_anything(unquote(value), depth, covers)
            ):
                # A percent-encoded value hides its shape from every other
                # pass (`%67%68%70%5F…` is `ghp_…`): decode it, ask the whole
                # engine, and redact the encoded value whole if anything in
                # the decoded text would be.
                spans.append(
                    (base + value_start, base + value_start + len(value), REDACTED)
                )
            position += len(pair) + 1
    return spans


def _covers_anything(text: str, depth: int, covers: Covers | None) -> bool:
    """Would the engine (or the policy surface's patterns, via ``covers``)
    redact anything in the decoded ``text``? Past the decode depth: yes."""
    if depth >= _MAX_DECODE_DEPTH:
        return True
    if any(
        replacement in (REDACTED, "")
        for _, _, replacement in collect_redaction_spans(
            text, _depth=depth + 1, covers=covers
        )
    ):
        return True
    return covers is not None and covers(text)


def _url_spans(text: str, depth: int, covers: Covers | None) -> list[Span]:
    spans: list[Span] = []
    for match in _counted(URL_RE.finditer(text)):
        raw_url = match.group(0)
        # Trailing sentence punctuation is handed back, and so is a trailing
        # backslash: in a serialised leaf it escapes the closing quote
        # (`…?sid=x\\"`), and a query-value span that ate it broke the JSON.
        raw_url = raw_url.rstrip(").,;\\")  # in one pass, as main does
        spans.extend(_url_component_spans(match.start(), raw_url, depth, covers))
    return spans


def collect_redaction_spans(
    text: str, *, _depth: int = 0, covers: Covers | None = None
) -> list[Span]:
    """Every redaction the additive rules would make to ``text``, as spans
    over it. Each rule reads the same, unmodified ``text``; the order of the
    list does not matter (`apply_redaction_spans` merges overlaps).
    ``covers`` lets the policy surface add its own patterns to the question
    asked of a percent-decoded query value."""
    return _additive_spans(text, _depth, covers)


#: Any key word, as the keyword patterns read it: the same alternation under
#: the same flag (`re.IGNORECASE`), so every case fold the patterns apply is
#: applied here too -- it is their `name` group on its own.
_ANY_KEY_RE = re.compile(rf"(?:{_secret_key_alternation()})", re.IGNORECASE)


def _may_hold_a_key(text: str) -> bool:
    """A necessary condition for a keyword match: the patterns' own key
    alternation occurs somewhere (one search)."""
    work(len(text))
    return _ANY_KEY_RE.search(text) is not None


def _additive_spans(text: str, depth: int, covers: Covers | None) -> list[Span]:
    """The additive rules, each over the same text. The three keyword
    passes need a key word in the text; when there is none they are skipped
    (their patterns try a qualifier at every position, which costs a scan
    of the whole text for nothing)."""
    keyed = _may_hold_a_key(text)
    spans = [
        *_url_spans(text, depth, covers),
        *(_keyword_sep_spans(text) if keyed else ()),
        *(_keyword_list_spans(text) if keyed else ()),
        *_authorization_spans(text),
        *_bearer_spans(text),
        *(_keyword_ws_spans(text) if keyed else ()),
        *_shape_spans(text),
    ]
    return widen_over_escapes(text, spans)


def widen_over_escapes(text: str, spans: list[Span]) -> list[Span]:
    """Start no span in the middle of a backslash escape.

    A serialised result reaches the redactor as JSON text, where
    `json.dumps` spells non-ASCII whitespace as `\\u2003`: a span that starts
    at the `u` would leave a lone `\\` -- invalid JSON, so a dict result
    silently became a string. A span preceded by an escaping backslash (an
    odd run of them) takes the backslash too, so the whole escape goes.
    """
    # the length of the backslash run ending just before each position, in
    # one pass: scanning back from every span start was quadratic in a long
    # run of backslashes with spans inside it
    work(len(text) + len(spans))
    runs = [0] * (len(text) + 1)
    for i, char in enumerate(text):
        runs[i + 1] = runs[i] + 1 if char == "\\" else 0
    widened: list[Span] = []
    for start, end, replacement in spans:
        if runs[start] % 2 == 1 and start < end:
            start -= 1
        widened.append((start, end, replacement))
    return widened


#: The redaction marker as the text may already hold it.
_MARKERS = (REDACTED, "%5BREDACTED%5D")
_MARKER_RE = re.compile(r"\[REDACTED\]|%5BREDACTED%5D")
#: Replacements that cover whatever they contain.
_COVERING = frozenset({*_MARKERS, ""})


#: What ends the run glued to a marker's end: whitespace, a query or
#: fragment delimiter, a quote, a backslash (an escape in a JSON string).
_GLUED_STOPS = frozenset("&#\"'\\,;([{<")


def _glued_run_end(text: str, start: int, end: int) -> int:
    """Where the run glued to a marker's end (at ``start``) stops: at
    whitespace, `&`, `#`, a quote, a backslash, the next marker or ``end``."""
    position = start
    while (
        position < end
        and not text[position].isspace()
        and text[position] not in _GLUED_STOPS
        and _MARKER_RE.match(text, position) is None
    ):
        position += 1
    work(position - start + 1)
    return position


def _is_a_tail(run: str) -> bool:
    """A glued run is the rest of a value only if it holds a letter or a
    digit. Punctuation alone (`token=[REDACTED]!` after a word the redactor
    took, `[REDACTED]:` before the next key) is left as written."""
    work(len(run) + 1)
    return any(c.isalnum() for c in run)


#: An ARN's partition right after the marker the redactor wrote over its
#: literal `arn`, under a key that names one (`secret_arn=[REDACTED]:aws:
#: secretsmanager:...`, `"SecretArn": "[REDACTED]:aws:..."`): the rest is the
#: resource name, not the rest of a secret.
_ARN_TAIL_RE = re.compile(r":aws(?:-[a-z]+)*:", re.IGNORECASE)
_ARN_KEY_BEFORE_RE = re.compile(
    r"arn\\?[\"']?[ \t]*[:=][ \t]*\\?[\"']?\Z", re.IGNORECASE
)
_ARN_KEY_REACH = 16


#: An ARN's body after the marker the redactor wrote over its literal
#: `arn`, under any key (`SECRET_ID=[REDACTED]:aws:secretsmanager:…`), also
#: percent-encoded in a query (`%3Aaws%3A…`): the partition, a service and
#: a colon, then either nothing more (the redactor's next marker follows)
#: or a region, a 12-digit account or none, and the resource. A tail with
#: no service field (`[REDACTED]:aws:tailtail`) is not one.
_ARN_COLON = r"(?::|%3A)"
_ARN_BODY_RE = re.compile(
    _ARN_COLON
    + r"aws(?:-[a-z]+)*"
    + _ARN_COLON
    + r"[a-z][a-z0-9-]*"
    + _ARN_COLON
    + r"(?:[a-z0-9-]*"
    + _ARN_COLON
    + r"(?:[0-9]{12})?"
    + _ARN_COLON
    + r".*)?",
    re.IGNORECASE | re.DOTALL,
)


def _is_resource_name_tail(text: str, marker: tuple[int, int], glued: int) -> bool:
    """The run glued to ``marker`` (ending at ``glued``) is an ARN's body,
    not the rest of a secret: an AWS partition under an `…arn` key, or a
    whole ARN body under any key."""
    work(glued - marker[1] + _ARN_KEY_REACH)
    if _ARN_BODY_RE.fullmatch(text, marker[1], glued) is not None:
        return True
    before = text[max(0, marker[0] - _ARN_KEY_REACH) : marker[0]]
    return (
        _ARN_TAIL_RE.match(text, marker[1]) is not None
        and _ARN_KEY_BEFORE_RE.search(before) is not None
    )


def _key_before_the_next_marker(text: str, glued: int) -> bool:
    """The run ends in a key's `=`, glued to the next marker."""
    return text[glued - 1] == "="


def _runs_on_into(markers: list[tuple[int, int]], i: int, glued: int, end: int) -> bool:
    """The glued run after marker ``i`` ends AT the next marker, inside the
    span: the value goes on after that marker."""
    return glued < end and i + 1 < len(markers) and markers[i + 1][0] == glued


def merge_redaction_spans(text: str, spans: list[Span]) -> list[Span]:
    """The disjoint spans `apply_redaction_spans` applies, ascending.

    Every marker already in the text -- `[REDACTED]`, and the URL rule's
    `%5BREDACTED%5D` -- is left exactly as it is:

    * a span that starts ON a marker keeps the marker and replaces only the
      run glued to its end, up to whitespace, `&`, `#`, a quote, a
      backslash, `,`, `;`, `(`, `[`, `{`, `<` or the next marker, and on
      across a marker it ends at, up to the span's end -- except after an
      ARN body, which it goes past only when the body ends in a key's `=`
      (so a key inside an ARN's resource after the redactor's marker in the
      ARN keeps its tail; disclosed): the redactor's keyword rule stops at the
      first character outside its value class, so `token=qVwYS81V!7Hb1DX8pP`
      reached this pass as `token=[REDACTED]!7Hb1DX8pP` (rev 17 left the
      tail). The run is replaced only if it holds a letter or a digit:
      punctuation alone after a marker (`token=[REDACTED]!`) stays. The rest of a query (`&page=2`), the next
      field or argument (`f(token=[REDACTED],page=2)`) and an ARN's body
      after the redacted `arn` (`:aws:secretsmanager:…`) are not glued;
    * a span that starts BEFORE a marker keeps its reach: each stretch of it
      outside the markers it overlaps is replaced, and each marker stays as
      written (`{"password": "Secret [REDACTED] 2024!"}` -- the redactor's
      keyword rule wrote a marker inside a strong key's value -- becomes
      `{"password": "[REDACTED][REDACTED][REDACTED]"}`; rev 16 dropped the
      whole span and left `Secret` and `2024!`). A stretch of only
      whitespace between markers is left.

    So a marker is never split, swallowed or re-spelled; run again over its
    own output, the pass keeps every marker and only adds. The rest merge: overlapping or nested spans
    become one `[REDACTED]`, except that a span inside one whose replacement
    covers it (the marker, or the empty string) is dropped.
    """
    work(len(text) + len(spans) * max(1, len(spans).bit_length()))  # scan, sort
    markers = [m.span() for m in _MARKER_RE.finditer(text)]
    marker_starts = [start for start, _ in markers]
    pieces: list[Span] = []
    for start, end, replacement in spans:
        i = bisect.bisect_right(marker_starts, start) - 1
        if i >= 0 and markers[i][1] > start:
            # starts on a marker: keep it, and replace only the run glued to
            # its end -- the rest of a value the redactor cut short at a
            # character outside its value class (`token=[REDACTED]!7Hb1DX8pP`)
            # When the run ends AT the next marker (the redactor wrote two
            # markers into one value: `password=KtJ0R$secret=KOmx@Zq9JTe`),
            # the run glued to that marker is the same value: follow it, up
            # to the span's end. One step per adjacent marker. An ARN body
            # stops it unless the body ends in a key's `=` (below).
            while True:
                glued = _glued_run_end(text, markers[i][1], end)
                if glued > markers[i][1] and _is_resource_name_tail(
                    text, markers[i], glued
                ):
                    # an ARN's body is kept. The chain goes on past it only
                    # when a key's `=` is glued to the next marker
                    # (`token=[REDACTED]:aws:s3:::x/token=[REDACTED]!TAIL`):
                    # that marker starts another value. Otherwise (the
                    # redactor's marker inside the ARN, `…:secretsmanager:`
                    # then the region) the rest is the ARN's own.
                    if _key_before_the_next_marker(text, glued) and _runs_on_into(
                        markers, i, glued, end
                    ):
                        i += 1
                        continue
                    break
                if glued > markers[i][1] and _is_a_tail(text[markers[i][1] : glued]):
                    pieces.append((markers[i][1], glued, replacement))
                if _runs_on_into(markers, i, glued, end):
                    i += 1
                    continue
                break
            continue
        position = start
        i += 1
        while i < len(markers) and markers[i][0] < end:
            work(1)
            if markers[i][0] > position:
                pieces.append((position, markers[i][0], replacement))
            position = max(position, markers[i][1])
            i += 1
        if position < end:
            pieces.append((position, end, replacement))
    return _merge_unmarked(text, pieces)


def _merge_unmarked(text: str, pieces: list[Span]) -> list[Span]:
    """Merge spans that overlap no marker (see `merge_redaction_spans`)."""
    ordered = sorted(
        (
            piece
            for piece in pieces
            if piece[0] < piece[1] and not text[piece[0] : piece[1]].isspace()
        ),
        key=lambda span: (span[0], -span[1], span[2] != REDACTED),
    )
    merged: list[Span] = []
    for start, end, replacement in ordered:
        if merged and start < merged[-1][1]:
            previous_start, previous_end, previous_replacement = merged[-1]
            if end <= previous_end and previous_replacement in _COVERING:
                continue
            merged[-1] = (previous_start, max(end, previous_end), REDACTED)
            continue
        merged.append((start, end, replacement))
    return merged


def apply_redaction_spans(text: str, spans: list[Span]) -> str:
    """Apply ``spans`` to ``text`` in one pass.

    Overlaps are resolved conservatively. A span inside another is dropped
    only when the outer replacement *covers* it -- `[REDACTED]` or the empty
    string (a URL inside a quoted password becomes `[REDACTED]` with the
    password); under any other replacement the two are merged and their union
    becomes `[REDACTED]`, as are two spans that partially overlap. For
    identical ranges `[REDACTED]` beats any other replacement.

    Every `[REDACTED]` already in the text is itself a span. An existing
    marker therefore merges with whatever touches it -- `password=hunter2
    [REDACTED]` becomes `password=[REDACTED]` rather than surviving because a
    downstream server wrote the marker -- and a marker nothing touches is
    replaced by itself, which is what keeps every surface idempotent
    (`password=[REDACTED]` is a fixed point on both surfaces; on the policy
    surface `password= [REDACTED]` becomes `password=[REDACTED]` once, then
    stays).
    """
    merged = merge_redaction_spans(text, spans)
    work(len(text) + len(merged))
    pieces: list[str] = []
    position = 0
    for start, end, replacement in merged:
        pieces.append(text[position:start])
        pieces.append(replacement)
        position = end
    pieces.append(text[position:])
    return "".join(pieces)


# --------------------------------------------------------------- JSON text

#: A JSON string token, the loop unrolled: a run of plain characters is one
#: step, not one per character (the per-character alternation kept engine
#: state for every character of a long string).
_JSON_STRING_RE = re.compile(r"\"[^\"\\]*(?:\\.[^\"\\]*)*\"")
_JSON_ESCAPE_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\.", re.DOTALL)


def _is_object_key(text: str, end: int) -> bool:
    """Is the string token ending at ``end`` an object key (the next
    non-whitespace character is `:`)?"""
    rest = end
    while rest < len(text) and text[rest] in " \t\r\n":
        rest += 1
    return rest < len(text) and text[rest] == ":"


def _clip_to_json_strings(
    text: str, spans: list[Span], *, keys: bool = False
) -> list[Span]:
    """When ``text`` is a JSON document, confine every span to the contents
    of string VALUES, whole escapes at a time: a replacement then never
    touches a delimiting quote, a bracket, a separator, a bare scalar or an
    object key, and never splits an escape. So the document stays a
    document, and no two keys of an object can collide into one (rev 15's
    board: random-looking keys redacted to the same marker collapsed a map
    to its last entry). Anything a span covered outside a string value is
    left as it is. With ``keys``, object keys count as values: for the policy
    patterns, which read keys too (`PolicyManager.process_output` numbers keys
    that become equal)."""
    head = text.lstrip()[:1]
    if head not in ("{", "[", '"') or not spans:
        return spans
    try:
        load_json(text, source="redaction candidate")
    except (ValueError, RecursionError):
        return spans
    work(3 * len(text))
    values: list[tuple[int, int]] = []
    for match in _JSON_STRING_RE.finditer(text):
        start, end = match.span()
        if not keys and _is_object_key(text, end):
            continue
        values.append((start, end))
    starts = [start for start, _ in values]
    # a position inside a string is a boundary unless it is inside an escape
    # (backslashes only occur in strings in a valid document)
    boundary = bytearray(b"\x01") * (len(text) + 1)
    for escape in _JSON_ESCAPE_RE.finditer(text):
        boundary[escape.start() + 1 : escape.end()] = bytes(
            escape.end() - escape.start() - 1
        )
    clipped: list[Span] = []
    for a, b, replacement in spans:
        i = max(0, bisect.bisect_right(starts, a) - 1)
        while i < len(values) and values[i][0] < b:
            start, end = values[i]
            low, high = max(a, start + 1), min(b, end - 1)
            work(1)
            if low < high:
                while not boundary[low]:
                    low -= 1
                while not boundary[high]:
                    high += 1
                clipped.append((low, high, replacement))
            i += 1
    return clipped


def redact_additive(
    text: str, *, covers: Covers | None = None, extra: list[Span] | None = None
) -> str:
    """Apply the additive rules (and ``extra`` spans) to ``text``: the
    output of the redactor that ran before them."""
    return apply_redaction_spans(text, additive_spans(text, covers, extra or []))


def additive_spans(text: str, covers: Covers | None, extra: list[Span]) -> list[Span]:
    """The disjoint spans `redact_additive` applies, ascending."""
    spans = collect_redaction_spans(text, covers=covers) + extra
    return merge_redaction_spans(text, _clip_to_json_strings(text, spans))


# ===================================================== Consiliency/pmcp#478 ==== #
# The redactor's own pass rewrites text before these rules read it: its
# Authorization rule replaces only the scheme word of `Authorization: Basic
# <credential>`, and its URL rule re-encodes or drops what follows a URL. So
# the rules below read the RAW input of the public entry point, and their
# spans are carried to the final text through the edits each earlier pass
# recorded (`make_edit`, `transport_spans`). Every carried span is applied by
# `redact_additive`, after the URL pass's snapshot, so a carried redaction
# cancels the #401 restore and can never re-expose anything.

# ---------------------------------------------- the Authorization credential -- #

#: An RFC 9110 token character (no quote, no separator): a letter, a digit
#: or one of these. `_TCHAR` (a regex class) and `_TCHARS` (a set) are both
#: built from it, so they cannot drift apart.
_TCHAR_PUNCTUATION = "!#$%&*+.^_`|~-"
_TCHAR = "[" + re.escape(_TCHAR_PUNCTUATION) + "0-9A-Za-z]"
_TCHARS = frozenset(_TCHAR_PUNCTUATION + string.ascii_letters + string.digits)
#: `Authorization: <scheme> ` -- the key (optionally quoted), the operator,
#: an optional opening quote, the scheme (or a marker a previous pass wrote
#: in its place) and the space after it, which may be an obs-fold (a line
#: break followed by indentation).
_AUTH_CRED_ANCHOR_RE = re.compile(
    r"authorization[\"']?\s*[:=]\s*[\"']?"
    r"(?P<scheme>\[REDACTED\]|" + _TCHAR + r"+)"
    r"(?:[^\S\r\n]*\r?\n)?[^\S\r\n]+",
    re.IGNORECASE,
)
#: An auth-param value: a quoted string (an unterminated one runs to the end
#: of its line -- a cut-off Digest header still holds its secret), or a bare
#: run that stops at whitespace, a comma, a quote or a backslash. A `;` does
#: not stop it: AWS4's `SignedHeaders=host;x-amz-date` is one value, and the
#: `Signature` after it is still in the list. Single quotes are not RFC 9110,
#: but hand-written logs and some clients use them (Consiliency/pmcp#494): a
#: closed `'...'` with no double quote inside, or, unclosed, the bare run
#: after the quote.
_AUTH_PARAM_VALUE = (
    r"(?:\"[^\"\\\r\n]*(?:\\.[^\"\\\r\n]*)*(?:\"|(?=[\r\n])|$)"
    r"|'[^'\"\r\n]*'|'?[^\s,\"'\\]*)"
)
#: An optional obs-fold: a line break followed by indentation (RFC 9112,
#: section 5.2).
_FOLD = r"(?:\r?\n[^\S\r\n]+)?"
#: The separator between two auth-params: a comma, with spaces and at most
#: one fold on either side of it (`username="u",\n    realm="r"` as RFC 7616
#: lays it out, or `username="u"\n    , realm="r"`). Each whitespace run is
#: followed by a character it cannot match (a line break, the comma, or a
#: token character), so a failed separator is given up in one step per
#: character it scanned.
_AUTH_PARAM_SEP = r"[^\S\r\n]*" + _FOLD + r",[^\S\r\n]*" + _FOLD
_AUTH_PARAMS_RE = re.compile(
    r"(?P<name>" + _TCHAR + r"+)=(?P<value>" + _AUTH_PARAM_VALUE + r")"
    r"(?P<more>(?:" + _AUTH_PARAM_SEP + _TCHAR + r"+=" + _AUTH_PARAM_VALUE + r")*)"
)
#: One param of a run `_AUTH_PARAMS_RE` matched.
_AUTH_PARAM_RE = re.compile(
    r"(?P<name>" + _TCHAR + r"+)=(?P<value>" + _AUTH_PARAM_VALUE + r")"
)
#: One JSON string escape (RFC 8259, section 7). Other dialects (`\'`,
#: `\xNN`, `\U0001F600`, `\u{...}`) are not decoded.
_JSON_DECODABLE_ESCAPE_RE = re.compile(r'\\(?:u[0-9a-fA-F]{4}|["\\/bfnrt])')
#: The auth-param names a single quoted param must have to count as a
#: credential (owner decision on Consiliency/pmcp#478): Digest (RFC 7616),
#: AWS Signature Version 4, HTTP Signatures, and `oauth_*` (RFC 5849). Any
#: other `name="value"` after a scheme word is a logfmt field
#: (`authorization=none reason="no header"`), which main keeps.
_KNOWN_AUTH_PARAMS = frozenset(
    {
        "username",
        "username*",
        "realm",
        "nonce",
        "uri",
        "response",
        "cnonce",
        "opaque",
        "qop",
        "nc",
        "algorithm",
        "userhash",
        "credential",
        "signature",
        "signedheaders",
        "keyid",
        "headers",
    }
)
#: The auth-param names whose value is the credential itself: Digest's
#: `response`, AWS4's `Credential` and `Signature`, HTTP Signatures'
#: `signature`, and OAuth 1's `oauth_signature` and `oauth_token`. One BARE
#: param counts as a credential only under one of these names, and only
#: when `_bare_value_shaped` accepts its value (Consiliency/pmcp#485): a
#: truncated header can keep just `response=ab12cd34ef`.
_CREDENTIAL_AUTH_PARAMS = frozenset(
    {"response", "credential", "signature", "oauth_signature", "oauth_token"}
)
#: The start of a space-joined auth-param: whitespace on the same line, a
#: name and `=`. Only the name is read before the name is checked, so a
#: param that is not taken costs its name, never its value.
_SPACE_JOINED_NAME_RE = re.compile(r"[^\S\r\n]+(?P<name>" + _TCHAR + r"+)=")
#: A token68 credential, optionally wrapped in a quote or bracket, and
#: optionally `id:secret` (`Token keyid:secret`, `SharedKey account:sig=`).
_TOKEN68 = r"[A-Za-z0-9._~+/-]+=*"
_TOKEN68_RE = re.compile(
    r"(?P<open>[\"'(\[{<])?(?P<cred>" + _TOKEN68 + r"(?::" + _TOKEN68 + r")?)"
)
_TOKEN68_CLOSE = frozenset("\"')]}>")
#: A field name (`reason`, `user_id`, `request-id`): with `="…"` after it,
#: a logfmt field rather than a credential's padding.
_FIELD_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z_-]*")
#: A number, a version, a date or a time (`403`, `3.5`, `2026-11-07`, `10:30`).
_NUMBERISH_RE = re.compile(r"[+-]?[0-9]+(?:[.:/-][0-9]+)*")
_NEXT_WORD_RE = re.compile(r"[^\S\r\n]+[A-Za-z]")
#: Owner decision (Consiliency/pmcp#478, narrow prose guard): a single-case
#: or Titlecase all-letter word after the scheme is prose when it has at
#: most this many letters, or when another word follows on its line.
_PROSE_MAX = 7


def _credential_shaped(text: str, cred: str, after: int) -> bool:
    """Is the token68 run ``cred`` (ending at ``after`` in ``text``) a
    credential? Not a run without a letter or digit (`--`, `...`), not a
    number (`403`, `3.5`, `10:30`), not a URL, and not a single-case or
    Titlecase all-letter word that has 7 letters or fewer or is followed by
    another word on its line (`required for admin`, `auth is not supported`).

    Deliberately not `_is_plain_word_or_number` or
    `_value_could_be_a_credential`: a mixed-case all-letter run is base64
    (`dXNlcjpwYXNz`), and an all-letter run of 8+ letters at the end of a
    line is a credential here. A "consistency" refactor onto those helpers
    would leak both."""
    if not any(c.isalnum() for c in cred):
        return False
    core = cred.rstrip("=")
    if _NUMBER_RE.fullmatch(core) or _NUMBERISH_RE.fullmatch(core):
        return False
    if "://" in cred:
        return False
    if cred.isalpha() and _is_single_case(cred):
        if len(cred) <= _PROSE_MAX or _NEXT_WORD_RE.match(text, after):
            return False
    return True


def _is_known_auth_param(name: str) -> bool:
    """``name`` (lowercased) is a Digest, AWS4, HTTP Signatures or OAuth 1
    auth-param name."""
    return name in _KNOWN_AUTH_PARAMS or name.startswith("oauth_")


def _bare_value_shaped(text: str, value: str, after: int) -> bool:
    """Is the bare value of a `_CREDENTIAL_AUTH_PARAMS` param a credential?
    What `_credential_shaped` accepts, less any single-case or Titlecase
    all-letter word: a log's `signature=mismatch` or `response=rejected` is
    a status, while a Digest response, a signature or an access key id holds
    a digit or mixed case."""
    if value.isalpha() and _is_single_case(value):
        return False
    return _credential_shaped(text, value, after)


def _param_counts(text: str, params: re.Match[str]) -> bool:
    """Does one auth-param on its own make the run it is in a credential:
    a double-quoted value under a known name, or a bare or single-quoted
    value under a credential name that `_bare_value_shaped` accepts? A
    single-quoted value with a space in it is a log's text
    (`response='not found'`)."""
    name = params.group("name").lower()
    value = params.group("value")
    if value.startswith('"'):
        return _is_known_auth_param(name)
    if value.startswith("'"):
        value = value.strip("'")
        if any(c.isspace() for c in value):
            return False
    return name in _CREDENTIAL_AUTH_PARAMS and _bare_value_shaped(
        text, value, params.end("value")
    )


def _run_counts(text: str, params: re.Match[str]) -> bool:
    """Is the comma-joined run ``params`` a credential: two or more params,
    or one that counts on its own? A run that opens on a single-quoted value
    is one only if a param in it counts on its own, so that
    `authorization=none user='bob', retry='2'` stays a log line."""
    if not params.group("value").startswith("'"):
        return bool(params.group("more")) or _param_counts(text, params)
    work(params.end() - params.start())
    return any(
        _param_counts(text, param)
        for param in _AUTH_PARAM_RE.finditer(text, params.start(), params.end())
    )


def _authorization_credential_spans(text: str) -> list[Span]:
    """The credential after `Authorization: <scheme>`, for any scheme: an
    auth-param list, or a token68 run (bare, wrapped in a quote or bracket,
    or `id:secret`) that `_credential_shaped` accepts. Spans cover the
    credential only, never the key or the scheme.

    An auth-param list is two or more comma-joined params; or a run of
    known-name params, joined by commas or (not RFC 7616, but hand-written
    logs and some clients do it) by spaces on the same line, in which one
    param counts on its own (`_param_counts`: a quoted known-name param,
    or a bare or single-quoted `response=`, `Signature=`, ... value that is
    credential-shaped; Consiliency/pmcp#485, #494). Single-quoted params are
    not a list by their number alone (`_run_counts`). A run stops at the
    first space-joined param with another name (`realm="r" status=200`).

    Every attempt starts on a literal `authorization`; the params scan is
    bounded by its line and the token68 scan by its run, and a span moves
    the next search past itself. A space-joined param's value is read only
    after its name is known."""
    work(len(text))  # the anchor search
    spans: list[Span] = []
    position = 0
    while True:
        anchor = _AUTH_CRED_ANCHOR_RE.search(text, position)
        if anchor is None:
            break
        work(anchor.end() - anchor.start())
        position = start = anchor.end()
        params = _AUTH_PARAMS_RE.match(text, start)
        if params is not None:
            work(params.end() - start)
            end = params.end()
            counts = _run_counts(text, params)
            if _is_known_auth_param(params.group("name").lower()):
                # the known-name params space-joined after it, on its line
                while (joined := _SPACE_JOINED_NAME_RE.match(text, end)) is not None:
                    work(joined.end() - end)
                    if not _is_known_auth_param(joined.group("name").lower()):
                        break
                    more = _AUTH_PARAMS_RE.match(text, joined.start("name"))
                    if more is None:  # pragma: no cover - the name and `=` matched
                        break
                    work(more.end() - joined.end())
                    counts = counts or _run_counts(text, more)
                    end = more.end()
            if counts:
                spans.append((start, end, REDACTED))
                position = end
                continue
        if text.startswith(REDACTED, start):
            continue  # a previous pass's marker (idempotence)
        token = _TOKEN68_RE.match(text, start)
        if token is None:
            continue
        work(token.end() - start)
        cred = token.group("cred")
        after = token.end()
        following = text[after : after + 1]
        if token.group("open"):
            if following not in _TOKEN68_CLOSE:
                continue
            after += 1
        elif (
            # a JSON escape: the decoded views read it. Any other backslash
            # (`\x0d`, `\'`, `\0`, a lone one at the end) is never decoded,
            # so nothing else would read the credential before it
            _JSON_DECODABLE_ESCAPE_RE.match(text, after) is not None
            or following.isalnum()  # a word the run does not cover
            # `name=value` / `name="value"`: a field, not padding
            or (
                cred.endswith("=")
                and (
                    following in _TCHARS
                    or (
                        following in "\"'"
                        and _FIELD_NAME_RE.fullmatch(cred.rstrip("=")) is not None
                    )
                )
            )
        ):
            continue
        if not _credential_shaped(text, cred, after):
            continue
        spans.append((token.start("cred"), token.end("cred"), REDACTED))
        position = token.end()
    return spans


_AUTH_WORD_RE = re.compile(r"authorization", re.IGNORECASE)


# ------------------------------------------------------ escape views -------- #

#: What each one-character escape of `_JSON_DECODABLE_ESCAPE_RE` decodes to.
_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
#: Escape depth, counted from the raw input of a public entry point: text
#: depth 2 through `process_output`'s structured twin (which serializes one
#: level deeper), plus one escape layer inside the text itself (owner
#: decision, Consiliency/pmcp#478).
_MAX_ESCAPE_VIEWS = 4


class _EscapeLayer:
    """Where one decoded layer's escapes were: ``positions`` are the view
    offsets holding a decoded escape, ``deltas`` the cumulative
    ``len(escape) - 1`` up to and including each (8 bytes per escape)."""

    __slots__ = ("positions", "deltas")

    def __init__(self, positions: array[int], deltas: array[int]) -> None:
        self.positions = positions
        self.deltas = deltas

    def to_outer(self, position: int) -> int:
        """A view offset in the layer it was decoded from. A start on a
        decoded character maps to its escape's backslash; an end after it
        maps past the whole escape."""
        i = bisect.bisect_left(self.positions, position)
        return position + (self.deltas[i - 1] if i else 0)

    def first_decoded(self, view: str, char: str) -> int:
        """Where ``view`` first holds a ``char`` that this layer decoded, or
        its length. A quote decoded here opens a string of the document the
        view holds; one that was already bare belongs to an outer layer."""
        work(len(self.positions))
        return next((p for p in self.positions if view[p] == char), len(view))


def _unescape_layer(text: str) -> tuple[str, _EscapeLayer] | None:
    """``text`` with one layer of JSON string escapes decoded, left to right
    over the whole text (string boundaries are not tracked: over-decoding
    can only add redaction, which the benign guards bound). A `\\uXXXX`
    escape becomes one code point; a lone surrogate is kept as is. None when
    there is no escape to decode."""
    work(len(text))
    parts: list[str] = []
    positions: array[int] = array("q")
    deltas: array[int] = array("q")
    cursor = view_length = total = 0
    for match in _JSON_DECODABLE_ESCAPE_RE.finditer(text):
        plain = text[cursor : match.start()]
        parts.append(plain)
        view_length += len(plain)
        escape = match.group()
        parts.append(
            chr(int(escape[2:], 16)) if escape[1] == "u" else _SIMPLE_ESCAPES[escape[1]]
        )
        positions.append(view_length)
        total += len(escape) - 1
        deltas.append(total)
        view_length += 1
        cursor = match.end()
    if not positions:
        return None
    parts.append(text[cursor:])
    return "".join(parts), _EscapeLayer(positions, deltas)


def _escape_views(raw: str) -> Iterator[tuple[str, list[_EscapeLayer]]]:
    """Each decoded view of ``raw``, up to `_MAX_ESCAPE_VIEWS`, and the layers
    that lead back to it (the same list, one longer each time)."""
    layers: list[_EscapeLayer] = []
    view = raw
    for _ in range(_MAX_ESCAPE_VIEWS):
        decoded = _unescape_layer(view) if "\\" in view else None
        if decoded is None:
            return
        view, layer = decoded
        layers.append(layer)
        yield view, layers


_VIEW_WORD_RE = re.compile(r"authorization|bearer|://", re.IGNORECASE)
#: A scheme word `_AUTHORIZATION_RE` names, between the key and a bracket.
_SCHEME_WORD_RE = re.compile(r"bearer|basic|digest|negotiate|ntlm|token", re.IGNORECASE)


def _view_may_match(view: str) -> bool:
    """A necessary condition for a context rule to match in a decoded view:
    a key word, `authorization`, `bearer` or `://` occurs in the view itself
    (so an escaped spelling is found at the layer where it decodes)."""
    work(2 * len(view))
    return (
        _ANY_KEY_RE.search(view) is not None or _VIEW_WORD_RE.search(view) is not None
    )


def _authorization_view_spans(text: str) -> list[Span]:
    """`_authorization_spans` in a decoded view, less what it takes after an
    UNQUOTED key that the base pass has already rewritten at depth 0: the
    base pass reads the raw text at every depth and replaces the first word
    (the scheme), and the credential rule takes the one after it.

    * its bare value: reading the scheme again here took prose (`Basic auth
      is not supported`) that depth 0 keeps;
    * its bracketed value after a scheme word (`Basic (none)`): at depth 0
      the additive pass reads `[REDACTED] (none)`, where it cannot fire, so
      reading it here changed benign text at depth 2 only (review of
      f706ab5, A-N2). The credential rule still reads the word inside.

    After a quoted key the base pass does not fire, so both stay."""
    work(len(text))
    spans: list[Span] = []
    for match in _counted(_AUTHORIZATION_RE.finditer(text)):
        key_end = match.start() + len("authorization")
        quoted_key = text[key_end : key_end + 1] in ('"', "'")
        if not quoted_key and (
            match.group("bare") is not None
            or (
                match.group("inner") is not None
                and _SCHEME_WORD_RE.search(text, key_end, match.start("inner"))
                is not None
            )
        ):
            continue
        base = match.start()
        spans.extend(
            (base + start, base + end, replacement)
            for start, end, replacement in _authorization_spans(match.group())
        )
    return spans


def _context_spans(text: str, covers: Covers | None, view: bool = False) -> list[Span]:
    """The additive rules that need context (a key, a scheme or a URL), not
    the context-free shapes (`_shape_spans` reads the base output in
    `redact_additive`)."""
    keyed = _may_hold_a_key(text)
    return [
        *(_keyword_sep_spans(text) if keyed else ()),
        *(_keyword_list_spans(text) if keyed else ()),
        *(_authorization_view_spans(text) if view else _authorization_spans(text)),
        *_bearer_spans(text),
        *(_keyword_ws_spans(text) if keyed else ()),
        *_url_spans(text, 0, covers),
    ]


#: The base pass's own Authorization and Bearer rules (`pmcp.auth.
#: _sanitize_base`; a test pins them equal), with the value as a group that
#: stops at a quote or backslash.
_BASE_AUTHORIZATION_RE = re.compile(
    r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?(?P<value>[^\s,;\"'\\]+)"
)
_BASE_BEARER_RE = re.compile(r"(?i)(\bbearer\s+)(?P<value>[^\s,;\"'\\]+)")


def _swallowed_key_spans(
    view: str, layers: list[_EscapeLayer], url_edits: list[tuple[int, int]]
) -> list[Span]:
    """In a decoded view, what the base pass's Authorization and Bearer
    rules would have taken, for a key whose raw offset lies inside a URL
    match the URL pass rewrote: it ran into the key (`?q=1\\nAuthorization:`
    is one URL in escaped text) and re-encoded or dropped its separator, so
    the base pass could not fire there, though it does at depth 0
    (re-check S3)."""
    work(len(view))
    starts = [start for start, _ in url_edits]
    spans: list[Span] = []
    for pattern in (_BASE_AUTHORIZATION_RE, _BASE_BEARER_RE):
        for match in _counted(pattern.finditer(view)):
            position = match.start()
            for layer in reversed(layers):
                position = layer.to_outer(position)
            work(len(layers))
            i = bisect.bisect_right(starts, position) - 1
            if i >= 0 and position < url_edits[i][1]:
                spans.append((match.start("value"), match.end("value"), REDACTED))
    return spans


# ---------------------------- query values carried exactly (#421, #422) ---- #
# The base pass reads a query as a form: a literal `+` becomes a space and is
# printed as `%20`, so `state=BNVOQ9Al+x7Kp2QzR=` reaches the shape rules as
# two pieces too short to judge. The value is judged in the raw input instead,
# and withheld whole. The values `_names_a_secret` finds are read there too:
# the base pass prints the escape after a URL as part of its last value.

_NAME_PART_RE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+|[0-9]+")


def _reads_as_search_word(piece: str) -> bool:
    """`shoes`, `15`, `iPhone`, `256GB`, `RTX4090Ti`: at most one number and
    two cased parts. A piece of four characters or fewer (`4K60`) says
    nothing either way; the other pieces of its run decide."""
    if len(piece) <= 4:
        return True
    parts = _NAME_PART_RE.findall(piece)
    numbers = sum(1 for part in parts if part[0].isdigit())
    return numbers <= 1 and len(parts) - numbers <= 2


def _is_plus_joined_secret(value: str) -> bool:
    """Does ``value`` (percent-decoded, `+` kept) hold a run with a `+` in it
    that the shape rule redacts and that is not a search query? The shape
    rule alone takes `iPhone+15+Pro+Max+256GB`, whose words together mix
    cases and digits as a random string does."""
    work(len(value))
    for match in _OPAQUE_RUN_RE.finditer(value):
        run = match.group()
        if "+" not in run or not _run_spans(0, run):
            continue
        pieces = _SEGMENT_SPLIT_RE.split(run.rstrip("="))
        if not all(_reads_as_search_word(piece) for piece in pieces):
            return True
    return False


#: What the split rule reads: base64, and so ASCII, which `quote` can always
#: encode. A decoded view can hold lone surrogates (an emoji is two JSON
#: escapes), and `quote` raises on those.
_BASE64_TEXT_RE = re.compile(r"[A-Za-z0-9+/_-]+={0,2}")
#: A word of a search (`red`, `Shoes`) or a commit id (`g3f9ab12c`, as `git
#: describe` writes it), not a piece of a random string.
_SEARCH_WORD_RE = re.compile(r"[A-Za-z]?[a-z]{3,}|g?[0-9a-f]{7,}")


def _is_split_by_the_url_pass(value: str) -> bool:
    """Does the base pass's `%20` for each `+` of the base64 ``value`` make the
    shape rule take one piece and leave the rest? Only for a URL that pass
    rewrites: anywhere else the `+` is printed as it was. In `tI+OIyy9DwcB`, printed as
    `tI%20OIyy9DwcB`, the rule reads `20OIyy9DwcB` as one opaque run, and `tI`
    stays visible. Then the value goes whole, unless a piece of it reads as a
    word (`order+A1b2C3d4`) or every piece reads as a search word."""
    if "+" not in value or _BASE64_TEXT_RE.fullmatch(value) is None:
        return False
    printed = quote(value.replace("+", " "))
    work(len(printed))
    if not any(
        _run_spans(0, match.group()) for match in _OPAQUE_RUN_RE.finditer(printed)
    ):
        return False
    pieces = _SEGMENT_SPLIT_RE.split(value.rstrip("="))
    return not (
        any(_SEARCH_WORD_RE.fullmatch(piece) for piece in pieces)
        or all(_reads_as_search_word(piece) for piece in pieces)
    )


#: A run of text a URL without `http://` can be: what `URL_RE` reads after a
#: scheme.
_URL_TEXT_RE = re.compile(r"[^\s\"'<>]+")
_RELATIVE_QUERY_END_RE = re.compile(r"[#`]")
#: Where the base pass starts to rewrite a URL: it reads lower-case schemes.
_REWRITTEN_URL_RE = re.compile(r"https?://")


#: The name of a pair and its `=`.
_PAIR_NAME = r"[\w.%\[\]~-]{1,64}=(?!=)"
_ONE_PAIR_RE = re.compile(_PAIR_NAME)
_TWO_PAIRS_RE = re.compile(rf"{_PAIR_NAME}[^&?#]*&(?:amp;)?{_PAIR_NAME}")
#: A pair without a `:`, which `a.ok?x=1:0` in code has.
_PAIR_WITHOUT_COLON_RE = re.compile(rf"{_PAIR_NAME}[^&?#:]*(?:[&?#]|\Z)")
#: A pair whose value is none of a pattern's or a template's own characters.
_LITERAL_PAIR_RE = re.compile(rf"{_PAIR_NAME}[^(\[\\{{$.]")
#: The end of a file or host name (`index.php`, `h.test:8080`).
_FILE_OR_HOST_END_RE = re.compile(r"[\w-]\.[A-Za-z][A-Za-z0-9]{1,5}(?::[0-9]{2,5})?\Z")
#: What a regular expression has and a path has not.
_PATTERN_SYNTAX_RE = re.compile(r"[\\^|*+]|\(\?")
_OPENING = {")": "(", "]": "[", "}": "{"}


def _follows_an_address(head: str) -> bool:
    """Is ``head``, the text before a `?`, nothing, a path or a URL?"""
    head = head.lstrip("`")
    return (
        not head
        or ("/" in head and head[-1] not in "()[]{}*+|\\")
        or URL_RE.search(head) is not None
    )


def _pairs_follow(run: str, start: int, mark: int, *, whole: bool = False) -> bool:
    """Does the text around the `?` or `#` at ``mark`` show that it opens a
    query, where ``run[start:mark]``, the text before it, does not alone? See
    `_queries`. ``whole``: ``run`` is all of a query value, so a word before the
    mark is a relative link and no prose."""
    head = run[start:mark]
    if not head:
        return False
    if head[-1] in _OPENING:
        return (
            "/" in head
            and _OPENING[head[-1]] in head
            and _LITERAL_PAIR_RE.match(run, mark + 1) is not None
            and _PATTERN_SYNTAX_RE.search(head) is None
        )
    if not (head[-1].isalnum() or head[-1] in "_-"):
        return False
    return (
        (whole and _ONE_PAIR_RE.match(run, mark + 1) is not None)
        or "mailto:" in head.lower()
        or _TWO_PAIRS_RE.match(run, mark + 1) is not None
        or (
            _FILE_OR_HOST_END_RE.search(head[-16:]) is not None
            and _PAIR_WITHOUT_COLON_RE.match(run, mark + 1) is not None
        )
    )


def _opens_a_query(run: str, mark: int, *, whole: bool = False) -> bool:
    """Does the first `?` or `#` of ``run``, at ``mark``, open a query?"""
    return _follows_an_address(run[:mark]) or _pairs_follow(run, 0, mark, whole=whole)


#: A fragment that can hold a pair.
_FRAGMENT_PAIR_RE = re.compile(r"#[^\s\"'<>#=]{1,256}=")


def _may_hold_a_query(text: str) -> bool:
    return "?" in text or ("#" in text and _FRAGMENT_PAIR_RE.search(text) is not None)


#: A `;` that starts another pair, as `&` does.
_SEMICOLON_PAIR_RE = re.compile(rf";(?={_PAIR_NAME})")


def _after_semicolons(pair: str) -> Iterator[tuple[int, str]]:
    """The pairs in ``pair``, a part of a query between two `&`, that follow a
    `;`, with their offsets in it. A `;` that no name follows belongs to the
    value before it."""
    if ";" not in pair:
        return
    work(len(pair))
    marks = [match.start() for match in _SEMICOLON_PAIR_RE.finditer(pair)]
    for mark, end in zip(marks, [*marks[1:], len(pair)]):
        yield mark + 1, pair[mark + 1 : end]


#: A URL that is percent-encoded as a whole, however often, or `mailto:`.
_ENCODED_URL_RE = re.compile(
    r"(?<![A-Za-z0-9%])(?:(?:[a-z][a-z0-9+.-]{1,15}%(?:25)*3A)?%(?:25)*2F"
    r"|[a-z][a-z0-9+.-]{1,15}%(?:25)*3A//|mailto%(?:25)*3A)[^\s\"'<>&`\\|,;]*",
    re.IGNORECASE,
)


def _queries(text: str) -> Iterator[tuple[int, str, int | None]]:
    """Each URL query in ``text``, with its offset, and without the
    punctuation after the URL; and the offset from which the base pass
    rewrites it (the length of ``text`` if it does not), or None for a URL
    without `http(s)://`: one with another scheme (`wss://h/a?...`) or none
    (`/a?...`, `//h/a?...`), or a query on its own (`?...`). Prose and regular
    expressions have a `?` too, so without `http(s)://` a `?` opens a query only
    after a `/`, at the start of its run, after `mailto:` or a file or host name,
    or before two pairs (not in `ready?sig=1`). It opens none after a quantifier
    or a backslash, and after a bracket only where a path ends in one (not in
    `/v1/(?:token)=`). There a backtick ends the query, as in Markdown.

    The fragment of such a URL is read as a query too. That of an `http(s)://`
    one is not: the URL rules drop it."""
    if not _may_hold_a_query(text):
        return
    for match in _counted(URL_RE.finditer(text)):
        url = match.group().rstrip(").,;\\").partition("#")[0]
        head, _, query = url.partition("?")
        rewritten = _REWRITTEN_URL_RE.search(url)
        yield (
            match.start() + len(head) + 1,
            query,
            len(text) if rewritten is None else match.start() + rewritten.start(),
        )
    for match in _counted(_URL_TEXT_RE.finditer(text)):
        run = match.group()
        if "?" not in run and "#" not in run:
            continue
        absolute = URL_RE.search(run)
        if absolute is not None:
            run = run[: absolute.start()]  # the rest was read above
        mark, fragment = run.find("?"), run.find("#")
        opened = mark >= 0 and _opens_a_query(run, mark)
        if opened:
            query = _RELATIVE_QUERY_END_RE.split(run[mark + 1 :], maxsplit=1)[0]
            yield match.start() + mark + 1, query.rstrip(").,;\\"), None
        if fragment > 0 and (
            (opened and mark < fragment) or _opens_a_query(run, fragment)
        ):
            query = run[fragment + 1 :].partition("`")[0].rstrip(").,;\\")
            yield match.start() + fragment + 1, query, None


def _up_to_an_escape(text: str) -> str:
    """``text`` before its first JSON escape."""
    escape = _JSON_DECODABLE_ESCAPE_RE.search(text)
    return text[: escape.start()] if escape else text


#: A quoted word behind the `=` of a name. Not `">text<` or `", "next": "`,
#: where the quote closes the string that the URL stands in.
_QUOTED_VALUE_RE = re.compile(
    r"(?<==)(?P<quote>[\"'])(?P<value>[A-Za-z0-9][A-Za-z0-9._~+/=%-]{2,})(?P=quote)"
)


def _query_value_spans(
    text: str, covers: Covers | None, string_start: int
) -> list[tuple[int, int]]:
    """The secrets in the URL queries of ``text`` (the raw text or a decoded
    view) that only this pass sees: the values `_names_a_secret` recognises,
    also in a URL held in the value (`to=https%3A%2F%2F...`), and the values
    and names with a `+` and a secret, by shape or by a policy pattern
    (``covers``). A `+` is read in `http(s)` URLs only: the base pass leaves
    any other as it is, so the shape rule sees it whole. A name can be the
    secret: `?BNVOQ9Al+x7Kp2QzR=` is one
    base64 token, whose padding reads as the `=` of a pair.

    A named value ends where its URL does, or at a JSON escape (`\\n`, `\\"`,
    `\\\\`): the next view reads on from there, so `sig=1\\nERROR` gives up
    `1` alone. But an escape means something only inside a JSON string, so it
    ends a value only after ``string_start``, where this layer's first string
    opens. Anywhere else, and before a character no JSON escape has, a
    backslash is part of the value (`sig=ab\\cd`). A `+` value ends at any
    backslash."""
    work(2 * len(text))
    spans: list[tuple[int, int]] = []
    read: list[tuple[int, int]] = []
    for position, query, rewritten_from in _queries(text):
        in_a_string = position > string_start
        read.append((position, position + len(query)))
        base_reads = rewritten_from is None or position <= rewritten_from
        for pair in query.split("&"):
            key, _, value = pair.partition("=")
            start = position + len(key) + 1
            if not value and "%" in key:
                # an encoded URL can be the query itself (`?https%3A%2F%2F...`)
                url = _up_to_an_escape(key) if in_a_string else key
                if _holds_a_named_secret(url):
                    spans.append((position, position + len(url)))
            named = _up_to_an_escape(value) if in_a_string else value
            if named and (
                _names_a_secret(key, named)
                or _holds_a_named_secret(named, base_reads=base_reads)
            ):
                spans.append((start, start + len(named)))
            else:
                for offset, inner in _after_semicolons(pair):
                    name, _, held = inner.partition("=")
                    held = _up_to_an_escape(held) if in_a_string else held
                    if held and (
                        _names_a_secret(name, held)
                        or (
                            rewritten_from is not None
                            and unquote(name).lower() in QUERY_SECRET_KEYS
                        )
                    ):
                        at = position + offset + len(name) + 1
                        spans.append((at, at + len(held)))
            if rewritten_from is not None:
                rewritten = position > rewritten_from
                plus = value.partition("\\")[0]
                if "+" in plus and _plus_text_is_secret(
                    unquote(plus), covers, rewritten
                ):
                    spans.append((start, start + len(plus)))
                # a `%2B` in a name splits it as a `+` does: the shape rule
                # does not decode names
                name = key.partition("\\")[0]
                shown = unquote(name)
                if "+" in shown and _plus_text_is_secret(shown, covers, rewritten):
                    spans.append((position, position + len(name)))
            position += len(pair) + 1
        # `?token="x"`: a quote ends the URL, and the value stands behind it
        quoted = (
            _QUOTED_VALUE_RE.match(text, position - 1) if key and not value else None
        )
        if quoted is not None and (
            unquote(key).lower() in QUERY_SECRET_KEYS
            or _names_a_secret(key, quoted["value"], nested=True)
        ):
            spans.append(quoted.span("value"))
    if "%" in text:
        read.sort()
        for match in _counted(_ENCODED_URL_RE.finditer(text)):
            i = bisect.bisect_right(read, (match.start(), len(text))) - 1
            if i >= 0 and match.start() < read[i][1]:
                continue  # judged with its query
            url = match.group().rstrip(").")
            if _holds_a_named_secret(url):
                spans.append((match.start(), match.start() + len(url)))
    return spans


def _base_pass_finds(text: str) -> Iterator[tuple[str, str]]:
    """What the base pass withholds in the `http(s)://` URLs of ``text`` by its
    own two rules: a login in the address, and the value of a name in
    `QUERY_SECRET_KEYS`. Not the fragment, which it drops whatever it holds."""
    if "://" not in text:
        return
    for match in _counted(URL_RE.finditer(text)):
        address, mark, query = match.group().partition("#")[0].partition("?")
        login, at, _ = address.partition("://")[2].partition("/")[0].rpartition("@")
        if login:
            yield at, login
        for pair in query.split("&") if mark else ():
            key, _, value = pair.partition("=")
            if value and unquote(key).lower() in QUERY_SECRET_KEYS:
                yield key, value


def _holds_a_named_secret(value: str, *, base_reads: bool = True) -> bool:
    """Does the query value ``value`` hold a URL with a value that
    `_names_a_secret` recognises, or with one that the base pass withholds in a
    URL on its own (`_base_pass_finds`)? A URL is encoded again each time it is put
    into another one, so the value is percent-decoded until it stops changing,
    and read each time. After `_MAX_DECODE_DEPTH` times, what would still change
    is taken to hold one.

    What stands in ``value`` unencoded is the base pass's to withhold, unless it
    reads ``value`` as part of a longer URL (not ``base_reads``)."""
    read = value
    plain: set[tuple[str, str]] | None = None  # the pairs the base pass reads
    if not base_reads:
        plain = set()
    for number in range(_MAX_DECODE_DEPTH):
        work(len(read))
        decoded = unquote(read)
        if decoded == read and number:
            return False  # read already
        for pair in _nested_pairs(decoded):
            if _names_a_secret(*pair, nested=True):
                if plain is None:
                    plain = set(_nested_pairs(value, sure="%" in value))
                if pair not in plain or _names_a_secret(*pair):
                    return True
        if decoded != value and "://" in decoded:
            finds = set(_base_pass_finds(decoded))
            if finds and finds - set(_base_pass_finds(value)):
                return True
        if decoded == read:
            return False
        read = decoded
    work(len(read))
    return unquote(read) != read


#: Where a value may end before its pair does.
_VALUE_END_RE = re.compile(r"[?#]|https?://", re.IGNORECASE)
_ADDRESS_RE = re.compile(r"https?://", re.IGNORECASE)


def _nested_pairs(text: str, *, sure: bool = False) -> Iterator[tuple[str, str]]:
    """The query pairs with a value of the URLs in ``text``, a decoded query
    value. A query opens as in `_queries`, and a fragment as a query does. In it
    each `&` starts a pair, a `;` before a name too, and so does each `?` or `#`
    in the value of one: a URL there brings its own.

    A value can hold a `?`, a `#` or an address, or end before it, and the rules
    for a name can tell the two apart. So a value is given up to the next of them,
    up to the next address and up to the next `&`; the last two for the first
    `_MAX_DECODE_DEPTH` pairs inside another one only, so that many of them take
    no longer.

    ``sure``: only the queries after a path or a URL (`_follows_an_address`), and
    only `&` between pairs."""
    if "?" not in text and "#" not in text:
        return
    for match in _counted(_URL_TEXT_RE.finditer(text)):
        run = match.group()
        whole = len(run) == len(text)
        pairs: list[str] = []
        first = -1  # the first mark that opens a query
        start, mark = 0, run.find("?")
        while mark >= 0:
            known = _follows_an_address(run[start:mark])
            if known or (
                not sure and first < 0 and _pairs_follow(run, start, mark, whole=whole)
            ):
                first = mark if first < 0 else first
                pairs += run[mark + 1 :].split("&")
            if known:
                break
            start, mark = mark + 1, run.find("?", mark + 1)
        end = first if first >= 0 else len(run)
        fragment = -1 if sure else run.find("#", 0, end)
        if fragment >= 0 and _opens_a_query(run, fragment, whole=whole):
            pairs += run[fragment + 1 : end].split("&")
        for pair in pairs:
            for _, piece in () if sure else _after_semicolons(pair):
                key, _, inner = piece.partition("=")
                alone = _VALUE_END_RE.split(inner, maxsplit=1)[0]
                if inner:
                    yield key, inner
                if alone and alone != inner:
                    yield key, alone
            key, _, inner = pair.partition("=")
            if not inner:
                continue
            ends = [end.start() for end in _INNER_QUERY_RE.finditer(inner)]
            yield key, inner
            alone = _VALUE_END_RE.split(inner, maxsplit=1)[0]
            if alone and alone != inner:
                yield key, alone
            before = _ADDRESS_RE.split(inner, maxsplit=1)[0]
            if before and before not in (alone, inner):
                yield key, before
            for i, (at, end) in enumerate(zip(ends, [*ends[1:], len(inner)])):
                key, equals, held = inner[at + 1 : end].partition("=")
                if held or (equals and end < len(inner)):
                    yield key, held or "?"  # `sig=?x`: the value opens with it
                alone = _VALUE_END_RE.split(held, maxsplit=1)[0]
                if alone and alone != held:
                    yield key, alone
                if equals and end < len(inner) and i < _MAX_DECODE_DEPTH:
                    rest = inner[at + 2 + len(key) :]
                    yield key, rest
                    before = _ADDRESS_RE.split(rest, maxsplit=1)[0]
                    if before and before not in (alone, rest):
                        yield key, before


def _plus_text_is_secret(decoded: str, covers: Covers | None, rewritten: bool) -> bool:
    """Is a query value or name with a `+` a secret, by shape, by what the
    base pass makes of it (when it is ``rewritten``), or by a policy
    pattern?"""
    return (
        _is_plus_joined_secret(decoded)
        or (rewritten and _is_split_by_the_url_pass(decoded))
        or (covers is not None and covers(decoded))
    )


#: The length of the base pass's marker once it is quoted into a query.
_QUOTED_MARKER_LEN = len(quote(REDACTED))


def _requoted_offsets(query: str, positions: list[int]) -> tuple[dict[int, int], int]:
    """Where the base pass (`pmcp.auth.redact_auth_url`: `parse_qsl`, then
    `quote`) prints each of ``positions`` (ascending offsets into the raw
    ``query``), and the length of the query it prints. Re-quoting works one
    character, or one run of `%XX`, at a time, so the lengths of the pieces
    between positions add up."""
    offsets: dict[int, int] = {}
    printed = done = 0

    def requote(start: int, end: int) -> None:
        """Print ``query[start:end]``, noting each position on the way."""
        nonlocal printed, done
        while done < len(positions) and positions[done] <= end:
            cut = max(start, positions[done])
            printed += len(quote(unquote(query[start:cut].replace("+", " "))))
            offsets[positions[done]] = printed
            start = cut
            done += 1
        printed += len(quote(unquote(query[start:end].replace("+", " "))))

    work(len(query) + len(positions))
    start = 0
    for pair in query.split("&"):
        end = start + len(pair)
        if pair:  # an empty pair is dropped
            printed += 1 if printed else 0  # the `&`
            key = pair.partition("=")[0]
            key_end = start + len(key)
            requote(start, key_end)
            printed += 1  # the `=`, written even when the pair has none
            if unquote(key.replace("+", " ")).lower() in QUERY_SECRET_KEYS:
                printed += _QUOTED_MARKER_LEN  # also over an empty value
                while done < len(positions) and positions[done] <= end:
                    offsets[positions[done]] = printed
                    done += 1
            elif key_end < end:
                requote(key_end + 1, end)
        start = end + 1
    for position in positions[done:]:  # after the last pair printed
        offsets[position] = printed
    return offsets, printed


def _through_the_url_pass(
    raw: str, spans: list[tuple[int, int]], edits: list[Edit]
) -> list[Span]:
    """Carry query-value ``spans`` of ``raw`` into the URL pass's output.
    `_transport_one` sees one edit per URL and would widen a span over the
    name and the benign parameters around it; the base pass's re-quoting is
    known, so each end maps exactly. A span that is not inside the query of
    one rewritten URL goes through `_transport_one`, which is exact outside
    an edit and never too narrow in one."""
    work(len(edits) + len(spans) * max(1, len(spans).bit_length()))
    ordered = sorted(set(spans))
    carried: list[Span] = []
    others: list[Span] = []
    shift = i = 0
    for edit in edits:
        while i < len(ordered) and ordered[i][0] < edit.start:
            others.append((*ordered[i], REDACTED))
            i += 1
        first = i
        while i < len(ordered) and ordered[i][0] < edit.end:
            i += 1
        if first < i:
            whole = raw[edit.start : edit.end]
            url = whole.rstrip(").,;")
            new_end = edit.start + shift + edit.new_len - (len(whole) - len(url))
            exact, rest = _requoted_spans(url, edit.start, new_end, ordered[first:i])
            carried += exact
            others += rest
        shift += edit.new_len - (edit.end - edit.start)
    others += [(*span, REDACTED) for span in ordered[i:]]
    return carried + _transport_one(others, edits)


def _query_range(url: str, start: int) -> tuple[str, int, int]:
    """The query of ``url``, a URL at ``start``, and where it begins and ends.
    An empty range if the base pass prints the URL as it was."""
    work(len(url))
    head, _, query = url.partition("#")[0].partition("?")
    query_start = start + len(head) + 1
    query_end = query_start + len(query)
    try:
        urlparse(url).port  # the base pass's own test
    except ValueError:
        query_end = query_start  # nothing is re-quoted
    return query, query_start, query_end


def _requoted_spans(
    url: str, start: int, new_end: int, spans: list[tuple[int, int]]
) -> tuple[list[Span], list[Span]]:
    """`_through_the_url_pass` for one URL, at ``start`` in the raw text and
    printed up to ``new_end``: its query is the last thing printed. The
    second list holds the spans that are not inside that query."""
    query, query_start, query_end = _query_range(url, start)
    inside = [
        # a span may open before this query: `HTTPS://a/?u=https://b/?s=...`,
        # where the base pass rewrites only the inner URL
        (max(a, query_start) - query_start, min(b, query_end) - query_start)
        for a, b in spans
        if query_start < b and a < query_end
    ]
    others = [
        (a, b, REDACTED) for a, b in spans if not (query_start < b and a < query_end)
    ]
    if not inside:
        return [], others  # nothing to map, so the query need not be encodable
    offsets, length = _requoted_offsets(
        query, sorted({position for span in inside for position in span})
    )
    new_start = new_end - length
    exact = [
        (new_start + offsets[a], new_start + offsets[b], REDACTED) for a, b in inside
    ]
    return exact, others


def escape_view_spans(
    raw: str,
    covers: Covers | None = None,
    url_edits: list[tuple[int, int]] | None = None,
    query_values: list[tuple[int, int]] | None = None,
) -> list[Span]:
    """Spans over ``raw``, the public entry point's input.

    Layer 0 is ``raw`` itself, read only by the Authorization-credential
    rule (the other rules read the base output in `redact_additive`).
    Layers 1 to `_MAX_ESCAPE_VIEWS` each decode one more layer of JSON
    string escapes; when a view may match (`_view_may_match`), the context
    rules, the credential rule and `_swallowed_key_spans` read it, and each
    span maps back to ``raw`` over whole escapes. ``url_edits`` are the
    ``(start, end)`` of the URL matches the URL pass changed, in ``raw``.
    ``query_values`` collects the `_query_value_spans` of ``raw`` and of every
    view, in ``raw`` coordinates: they are carried on their own
    (`_through_the_url_pass`)."""
    work(len(raw))
    out: list[Span] = []
    if query_values is not None:
        string_start = raw.find('"')
        query_values.extend(
            _query_value_spans(
                raw, covers, string_start if string_start >= 0 else len(raw)
            )
        )
    if _AUTH_WORD_RE.search(raw) is not None:
        out.extend(_authorization_credential_spans(raw))
    for current, layers in _escape_views(raw):
        if _view_may_match(current):
            found = _context_spans(current, covers, view=True)
            if _AUTH_WORD_RE.search(current) is not None:
                found.extend(_authorization_credential_spans(current))
            if url_edits:
                found.extend(_swallowed_key_spans(current, layers, url_edits))
            for start, end, replacement in widen_over_escapes(current, found):
                work(len(layers))
                for outer in reversed(layers):
                    start, end = outer.to_outer(start), outer.to_outer(end)
                out.append((start, end, replacement))
        if query_values is not None and ("%" in current or _may_hold_a_query(current)):
            string_start = layers[-1].first_decoded(current, '"')
            for start, end in _query_value_spans(current, covers, string_start):
                work(len(layers))
                for outer in reversed(layers):
                    start, end = outer.to_outer(start), outer.to_outer(end)
                query_values.append((start, end))
    return widen_over_escapes(raw, out)


# ------------------------- patterns and fixed shapes in the views (#482) --- #
# The rules above need context. The policy's patterns and the tokens with a
# fixed form do not, and an escape hides them too: in `\\nAKIA…` the letter of
# the escape stands where the token must begin. They are read in every view,
# and what they find is applied last (`withhold_spans`), over the text that is
# otherwise ready to be returned.

_SURROGATE_PAIR_RE = re.compile(r"[\ud800-\udbff][\udc00-\udfff]")


def _join_surrogates(view: str) -> tuple[str, _EscapeLayer] | None:
    """``view`` with each character that was escaped as a surrogate pair as one
    character, as a pattern spells it. None when there is none."""
    work(len(view))
    parts: list[str] = []
    positions: array[int] = array("q")
    deltas: array[int] = array("q")
    cursor = 0
    for match in _SURROGATE_PAIR_RE.finditer(view):
        parts.append(view[cursor : match.start()])
        parts.append(match.group().encode("utf-16", "surrogatepass").decode("utf-16"))
        positions.append(match.start() - len(positions))
        deltas.append(len(positions))
        cursor = match.end()
    if not positions:
        return None
    parts.append(view[cursor:])
    return "".join(parts), _EscapeLayer(positions, deltas)


def may_hold_escaped_text(raw: str) -> bool:
    """Can a decoded view of ``raw`` differ from it, or is it perhaps JSON?"""
    return "\\" in raw or raw.lstrip().startswith(("{", "[", '"'))


#: A keyword of the default patterns, white space and a word: what the base
#: pass's keyword and Bearer rules take in plain text (`password`, a tab, `x`).
#: In JSON text the tab is an escape, so it is read in a decoded view. Narrower
#: than the base pass, which also takes the word after a key that only contains
#: a keyword (`passwords`, `secretary`), after `code` or `session`, and a word
#: without a letter or digit (`---`).
_KEYWORD_THEN_WORD_RE = re.compile(
    r"(?:api[_-]?key|password|secret(?:[_-]?key)?|token|bearer)\s+"
    r"(?P<value>(?=[._~+/=-]*[A-Za-z0-9])[A-Za-z0-9._~+/=-]{3,})",
    re.IGNORECASE,
)
_KEY_CHAR_RE = re.compile(r"[A-Za-z0-9_-]")


def _keyword_word_spans(view: str, layer: _EscapeLayer) -> list[Span]:
    """The word after a keyword and white space in ``view``, a decoded view
    whose last layer is ``layer``.

    Two keywords do not count, because what follows them is no value:

    * one that ends the path of a URL (`https://h.test/reset-password`, a line
      break, the next line);
    * one right after a backslash that is no escape (`C:\\app\\secret\\temp`):
      this text is not JSON at this layer, so its `\\t` is no tab."""
    work(len(view))
    spans: list[Span] = []
    paths: list[tuple[int, int]] | None = None
    position = 0
    while match := _KEYWORD_THEN_WORD_RE.search(view, position):
        work(match.end() - match.start())
        start, position = match.start(), match.start("value")
        while start and _KEY_CHAR_RE.match(view, start - 1):
            start -= 1
        if (
            start
            and view[start - 1] == "\\"
            and layer.to_outer(start) - layer.to_outer(start - 1) == 1
        ):
            continue
        if paths is None:
            work(len(view))
            paths = [url.span() for url in URL_RE.finditer(view)]
        i = bisect.bisect_right(paths, (start, len(view))) - 1
        if i >= 0 and start < paths[i][1] and "?" not in view[paths[i][0] : start]:
            continue
        position = match.end()
        spans.append((match.start("value"), position, REDACTED))
    return spans


def escaped_spans(
    raw: str, rules: list[Callable[[str], list[Span]]], *, after_keywords: bool = True
) -> list[list[tuple[int, int]]]:
    """For each of ``rules``, what it finds in the decoded views of ``raw``, in
    ``raw`` offsets and over whole escapes, ascending. The last list is what
    `_keyword_word_spans` finds there; empty without ``after_keywords``."""
    out: list[list[tuple[int, int]]] = [[] for _ in range(len(rules) + 1)]

    def keep(
        found: list[tuple[int, int]],
        view: str,
        layers: list[_EscapeLayer],
        spans: list[Span],
    ) -> None:
        if not spans:
            return
        work(len(spans) * len(layers))
        for start, end, _ in widen_over_escapes(view, spans):
            for outer in reversed(layers):
                start, end = outer.to_outer(start), outer.to_outer(end)
            found.append((start, end))

    for view, layers in _escape_views(raw):
        if after_keywords:
            keep(out[-1], view, layers, _keyword_word_spans(view, layers[-1]))
        joined = _join_surrogates(view)
        if joined is not None:
            view, layers = joined[0], [*layers, joined[1]]
        for rule, found in zip(rules, out[:-1], strict=True):
            keep(found, view, layers, rule(view))
    return [sorted(set(found)) for found in out]


_PERCENT_RUN_RE = re.compile(r"(?:%[0-9a-fA-F]{2})+")


def _cut_at_queries(
    raw: str, spans: list[tuple[int, int]], url_edits: list[Edit]
) -> list[tuple[int, int]]:
    """``spans`` (ascending) cut where a URL that the URL pass rewrote, or its
    query, begins or ends, so that `_through_the_url_pass` maps each piece in a
    query exactly. In a query a piece holds whole runs of `%XX`. What lies in a
    fragment is left out: the pass drops it."""
    starts = [edit.start for edit in url_edits]
    ranges: dict[int, tuple[int, int, int, int, list[tuple[int, int]]]] = {}
    pieces: list[tuple[int, int]] = []
    for start, end in spans:
        i = max(0, bisect.bisect_right(starts, start) - 1)
        while start < end and i < len(url_edits) and starts[i] < end:
            work(1)
            if url_edits[i].end <= start:
                i += 1
                continue
            if i not in ranges:
                url = raw[starts[i] : url_edits[i].end].rstrip(").,;")
                query, query_start, query_end = _query_range(url, starts[i])
                ranges[i] = (
                    query_start,
                    query_end,
                    starts[i] + len(url.partition("#")[0]),
                    starts[i] + len(url),
                    [m.span() for m in _PERCENT_RUN_RE.finditer(query)],
                )
            query_start, query_end, fragment, url_end, runs = ranges[i]
            if start < query_start:
                pieces.append((start, min(end, query_start)))
            low, high = max(start, query_start), min(end, query_end)
            if low < high:
                j = bisect.bisect_right(runs, (low - query_start, len(raw))) - 1
                if j >= 0 and low - query_start < runs[j][1]:
                    low = query_start + runs[j][0]
                j = bisect.bisect_left(runs, (high - query_start, 0)) - 1
                if j >= 0 and high - query_start < runs[j][1]:
                    high = query_start + runs[j][1]
                pieces.append((low, high))
            pieces.append((max(start, query_end), min(end, fragment)))
            start = max(start, url_end)
            i += 1
        pieces.append((start, end))
    return [(a, b) for a, b in pieces if a < b]


def carry_escaped_spans(
    raw: str,
    found: list[tuple[int, int]],
    edits: list[list[Edit]],
    final: str,
    *,
    keys: bool = False,
) -> list[Span]:
    """What `escaped_spans` ``found`` in ``raw``, as spans of ``final``:
    through the ``edits`` of each pass, the URL pass first. In a JSON document
    they are confined to string contents, with ``keys`` those of keys too: in
    ``raw``, and again in ``final``, as a pass can widen a span or break the
    document."""
    if not found:
        return []
    spans = [(start, end, REDACTED) for start, end in found]
    spans = _clip_to_json_strings(raw, spans, keys=keys)
    ordered = sorted({(start, end) for start, end, _ in spans})
    pieces = _cut_at_queries(raw, ordered, edits[0])
    carried = _through_the_url_pass(raw, pieces, edits[0])
    carried = transport_spans(carried, edits[1:], final, drop_nested=False)
    return _clip_to_json_strings(final, carried, keys=keys)


#: An escaped control character, at any depth: no part of a value. Tried once
#: for each run of backslashes, not once for each backslash in it.
_CONTROL_ESCAPE_RE = re.compile(r"(?<!\\)\\+[bfnrt]")


def _holds_a_value(stretch: str) -> bool:
    """Is there a letter or a digit in ``stretch``, which stands beside a
    marker? Not counted: the letters of an escape, or of what the URL pass
    printed for one (`%5Cn`)."""
    work(len(stretch))
    return any(map(str.isalnum, _CONTROL_ESCAPE_RE.sub("", unquote(stretch))))


def withhold_spans(text: str, spans: list[Span]) -> str:
    """``text`` with every stretch of ``spans`` outside a marker replaced.

    Unlike `apply_redaction_spans`, a span that starts on a marker keeps its
    reach: a pattern wants all of its match, not a value the redactor cut
    short. Spans that touch are one. Beside a marker, a stretch without a
    letter or digit is left, as `merge_redaction_spans` leaves it."""
    if not spans:
        return text
    work(len(text) + len(spans) * max(1, len(spans).bit_length()))
    joined: list[tuple[int, int]] = []
    for start, end, _ in sorted(spans):
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(end, joined[-1][1]))
        else:
            joined.append((start, end))
    markers = [marker.span() for marker in _MARKER_RE.finditer(text)]
    parts: list[str] = []
    cursor = i = 0
    for start, end in joined:
        while i < len(markers) and markers[i][1] < start:
            i += 1
        # the markers this span overlaps or touches; the last can touch the next
        j = i
        stretches: list[tuple[int, int]] = []
        at = start
        while j < len(markers) and markers[j][0] <= end:
            stretches.append((at, markers[j][0]))
            at = max(at, markers[j][1])
            j += 1
        stretches.append((at, end))
        for low, high in stretches:
            stretch = text[low:high]
            if low >= high or stretch.isspace():
                continue
            if j > i and not _holds_a_value(stretch):
                continue
            parts += (text[cursor:low], REDACTED)
            cursor = high
        i = max(i, j - 1)
    parts.append(text[cursor:])
    return "".join(parts)


# ----------------------------------------------------- recorded edits ------- #


class Edit(NamedTuple):
    """One replacement a pass made, in that pass's INPUT offsets.
    ``kept_prefix`` and ``kept_suffix`` are the bytes the replacement kept
    from the start and the end of what it replaced (never ending inside a
    marker it wrote); ``lead`` is the length of the whitespace and markers
    that open the changed middle."""

    start: int
    end: int
    new_len: int
    kept_prefix: int
    kept_suffix: int
    lead: int


_LEAD_RE = re.compile(r"(?:\s|\[REDACTED\]|%5BREDACTED%5D)*")


def make_edit(start: int, end: int, old: str, new: str) -> Edit:
    """The edit replacing ``old`` (at ``start:end``) with ``new``."""
    work(len(old) + len(new) + 1)
    limit = min(len(old), len(new))
    kept_prefix = 0
    while kept_prefix < limit and old[kept_prefix] == new[kept_prefix]:
        kept_prefix += 1
    kept_suffix = 0
    while (
        kept_suffix < limit - kept_prefix
        and old[-1 - kept_suffix] == new[-1 - kept_suffix]
    ):
        kept_suffix += 1
    # a kept prefix or suffix never ends inside a marker of the replacement
    for marker in _MARKER_RE.finditer(new):
        if marker.start() < kept_prefix < marker.end():
            kept_prefix = marker.start()
        if marker.start() < len(new) - kept_suffix < marker.end():
            kept_suffix = len(new) - marker.end()
    middle_end = len(new) - kept_suffix
    lead_match = _LEAD_RE.match(new, kept_prefix, middle_end)
    assert lead_match is not None  # a starred pattern always matches
    lead = lead_match.end() - kept_prefix
    return Edit(start, end, len(new), kept_prefix, kept_suffix, lead)


def _transport_one(spans: list[Span], edits: list[Edit]) -> list[Span]:
    """Map ``spans`` from one pass's input to its output.

    A boundary before an edit, after it, or in the bytes the edit kept maps
    one to one. A start in the replaced stretch goes past the markers and
    whitespace the replacement begins with, and an end goes to the end of
    the replaced stretch: a carried span never covers a key or separator a
    pass kept, and never starts on a marker the pass wrote. A span that
    becomes empty is dropped (what it covered is already replaced)."""
    if not edits or not spans:
        return spans
    work(len(edits))
    starts = [edit[0] for edit in edits]
    cumulative: list[int] = []
    delta = 0
    for start, end, new_len, *_ in edits:
        delta += new_len - (end - start)
        cumulative.append(delta)

    def mapped(position: int, is_end: bool) -> int:
        i = bisect.bisect_right(starts, position) - 1
        if i < 0:
            return position
        start, end, new_len, kept_prefix, kept_suffix, lead = edits[i]
        if position >= end:
            return position + cumulative[i]
        new_start = start + (cumulative[i - 1] if i else 0)
        if position < start + kept_prefix or (
            is_end and position == start + kept_prefix
        ):
            return new_start + (position - start)
        if position >= end - kept_suffix:
            return new_start + new_len - (end - position)
        if is_end:
            return new_start + new_len - kept_suffix
        return new_start + kept_prefix + lead

    work(len(spans) * max(1, len(edits).bit_length()))
    carried: list[Span] = []
    for start, end, replacement in spans:
        new_start, new_end = mapped(start, False), mapped(end, True)
        if new_start < new_end:
            carried.append((new_start, new_end, replacement))
    return carried


def transport_spans(
    spans: list[Span],
    edit_lists: list[list[Edit]],
    final: str,
    *,
    drop_nested: bool = True,
) -> list[Span]:
    """Carry ``spans`` through each pass's edits in order; ``final`` is the
    last pass's output. With ``drop_nested``, spans the others make
    redundant in ``final`` are dropped (`_drop_nested`): only for the text
    `redact_additive` is about to read, never for one that later passes
    still rewrite."""
    if not spans:
        return []
    for edits in edit_lists:
        # identical spans give identical pieces: one is enough
        spans = list(dict.fromkeys(_transport_one(spans, edits)))
    if not spans:
        return []
    spans = widen_over_escapes(final, spans)
    return _drop_nested(final, spans) if drop_nested else spans


def _drop_nested(text: str, spans: list[Span]) -> list[Span]:
    """Drop each span nested in another one that does not start on a marker:
    `merge_redaction_spans` already replaces every stretch of the outer span
    outside its markers, so the nested span adds nothing. Needed for linear
    cost: many spans found inside one stretch a pass replaced (every query
    value of a long URL in escaped text) are carried onto one and the same
    span, and the merge walks the markers inside each span it is given. An
    outer span that starts ON a marker replaces only the run glued to it,
    so spans nested in it are kept.

    ``text`` must be the text `redact_additive` applies the spans to: when
    it is a JSON document, `_clip_to_json_strings` first cuts every span at
    the string boundaries, and an outer span cut at an opening quote may
    then start ON a marker (`{"a": "[REDACTED] secret"}`) and stop covering
    what the nested span did. So in text that may be JSON, a span is only
    dropped when no unescaped double quote lies between the outer span's
    start and its own end: both then fall in the same string, and the cut
    leaves the outer span's start where it was. The result applies exactly
    as ``spans`` would (`test_drop_nested_applies_as_the_spans_do`)."""
    work(len(text) + len(spans) * max(1, len(spans).bit_length()))
    markers = [m.span() for m in _MARKER_RE.finditer(text)]
    marker_starts = [start for start, _ in markers]

    def on_a_marker(position: int) -> bool:
        i = bisect.bisect_right(marker_starts, position) - 1
        return i >= 0 and markers[i][1] > position

    # Where `_clip_to_json_strings` may cut, a holder keeps the position of
    # the first unescaped double quote (a JSON string delimiter) at or after
    # its start. Holders are taken in ascending start order, so one forward
    # cursor finds them all, reading each quote and its backslash run once.
    may_be_json = text.lstrip()[:1] in ("{", "[", '"')
    if may_be_json:
        work(len(text))
    cursor = [-1, -1]  # [searched from, the first unescaped quote at or after]

    def next_quote(position: int) -> int:
        if cursor[0] <= position <= cursor[1]:
            return cursor[1]
        found = text.find('"', position)
        while found >= 0:
            run = found
            while run and text[run - 1] == "\\":
                run -= 1
            if (found - run) % 2 == 0:
                break
            found = text.find('"', found + 1)
        cursor[:] = [position, len(text) if found < 0 else found]
        return cursor[1]

    def holder(start: int, end: int) -> tuple[int, int]:
        """The end a span must not pass to be held by this one."""
        return start, (min(end, next_quote(start)) if may_be_json else end)

    kept: list[Span] = []
    # the kept span that does not start on a marker and holds furthest, and
    # the last such span kept (a later start: maybe past a string boundary)
    widest = last = (-1, -1)
    for start, end, replacement in sorted(spans, key=lambda s: (s[0], -s[1])):
        if end <= widest[1] or end <= last[1]:
            continue
        kept.append((start, end, replacement))
        if not on_a_marker(start):
            last = holder(start, end)
            if last[1] > widest[1]:
                widest = last
    return kept


def carried_view_spans(
    raw: str,
    base: str,
    base_edits: list[list[Edit]] | None,
    covers: Covers | None = None,
    *,
    drop_nested: bool = True,
) -> list[Span]:
    """`escape_view_spans` of ``raw`` in ``base`` coordinates, carried
    through the base pass's recorded edits. Without a usable record, the
    spans of ``base`` itself (fail safe: the rules then read the base pass's
    output, as every other additive rule does). ``drop_nested`` as in
    `transport_spans`: False when a later pass still rewrites ``base``."""
    query_values: list[tuple[int, int]] = []
    if base_edits is None:
        spans = escape_view_spans(base, covers, None, query_values)
        return spans + [(start, end, REDACTED) for start, end in query_values]
    url_edits = [(edit.start, edit.end) for edit in base_edits[0]]
    carried = transport_spans(
        escape_view_spans(raw, covers, url_edits, query_values),
        base_edits,
        base,
        drop_nested=drop_nested,
    )
    if query_values:
        carried += transport_spans(
            _through_the_url_pass(raw, query_values, base_edits[0]),
            base_edits[1:],
            base,
            drop_nested=drop_nested,
        )
    return carried
