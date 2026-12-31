"""Authorization metadata, elicitation, and redaction helpers."""

from __future__ import annotations

import json
import re
import string
import time
import asyncio
import bisect
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network
from itertools import product
from typing import Any, Literal, NamedTuple
from urllib.error import HTTPError
from urllib.parse import (
    ParseResult,
    parse_qsl,
    quote,
    urlparse,
    unquote,
    unquote_to_bytes,
    urlsplit,
    urlunparse,
    urlunsplit,
)
from urllib.request import HTTPRedirectHandler, Request, build_opener

import aiohttp
import jwt
from jwt import PyJWKSet

from pmcp.secret_registry import redact_registered
from pmcp.argument_errors import exception_text, safe_exc_info
from pmcp.keyword_matcher import key_start_pattern, redact_keyword_values
from pmcp.parsing import encodable, load_json
from pmcp.redaction_additive import (
    Edit,
    Span,
    additive_spans,
    apply_redaction_spans,
    carried_view_spans,
    carry_escaped_spans,
    escaped_spans,
    fixed_shape_spans,
    make_edit,
    redact_additive,
    withhold_spans,
    work,
)
from pmcp.types import AuthChallengeInfo, AuthMetadataInfo, UrlElicitationInfo


class AuthText(str):
    """One fixed operator-facing auth/HTTP message. Instances exist only as
    `AuthMessage` attributes (Consiliency/pmcp#326): the auth error classes
    and the HTTP 401/403/503 response helper refuse anything else, so a
    message cannot be written inline in a shape a review cannot see."""

    __slots__ = ()


_PYJWT_MINT = object()  # held only by `pyjwt_text`


class PyJwtText(str):
    """pyjwt's own text for an error class pmcp keeps verbatim
    (`_FIXED_TEXT_CLAIM_ERRORS`). Minted only by `pyjwt_text`: the
    constructor wants a private token, and `render_auth_message` refuses an
    instance that does not carry it (so `str.__new__(PyJwtText, ...)` does
    not get through either)."""

    _minted: object
    #: The text says that a signed token has expired.
    expired: bool = False

    def __new__(cls, text: str, *, _mint: object = None) -> "PyJwtText":
        if _mint is not _PYJWT_MINT:
            raise TypeError("PyJwtText is minted only by pyjwt_text()")
        obj = super().__new__(cls, text)
        obj._minted = _PYJWT_MINT
        return obj


#: The canonical host forms (Consiliency/pmcp#341 rev 3), one clause each.
#: The single source of the rule: `AuthMessage.PUBLIC_URL_HOST_NOT_CANONICAL`
#: is built from these clauses, and tests require the README rule and the
#: `sanitize_public_auth_url` docstring to carry each one verbatim.
CANONICAL_HOST_FORMS = (
    "a DNS name of dot-separated labels of 1 to 63 ASCII letters, digits and "
    "hyphens, each starting and ending with a letter or digit, the last "
    "starting with a letter, so never a number (an IDN in its xn-- form)",
    "a dotted-quad IPv4 address with no leading zeros",
    "a bracketed IPv6 address with no zone id",
)


class AuthMessage:
    """The registry of every fixed operator-facing message that `pmcp.auth`
    and `pmcp.transport.http` raise or send as an auth rejection -- the auth
    error descriptions, the 401/403/503 bodies, the startup refusals and the
    redirect `HTTPError` (Consiliency/pmcp#326). Out of scope, as the plan's
    non-goals say: the metadata diagnostics lists, `UNVERIFIED_URL_CAVEAT`,
    `fetch_json_metadata`'s strings, the plain 413/429/504 bodies and the log
    templates.

    Each one comes through `sanitize_auth_diagnostic` -- the redactor's own
    rules and the additive rules (#234) -- unchanged; the test module checks
    every member. `{url}` and `{scopes}` are filled from configuration by the
    constructor that takes them (`ResourceServerAuthError(..., url=...)`).
    Add a message here, never inline: the auth error classes and
    `_auth_response` raise `TypeError` for anything that is not a member, and
    a static check in the test module requires every raise and `_reject`
    site to name one.
    """

    # -- token validation (401 `invalid_token` / 403 `insufficient_scope`) --
    # Four texts were reworded because the sanitiser rewrote them (#326):
    # "Missing bearer token." -> "Missing bearer [REDACTED]" (Bearer rule);
    # "Unsupported token algorithm." -> "Unsupported token [REDACTED]";
    # "Token could not be verified with the published key." -> "Token
    # [REDACTED] not be verified..." (keyword rule, `token <word>`); and
    # "shared-secret auth mode requires auth_token." -> "shared-secret
    # [REDACTED] mode..." (keyword rule, `secret <word>`).
    EMPTY_TOKEN = AuthText("Empty token.")
    TOKEN_ALGORITHM_UNSUPPORTED = AuthText("The token's algorithm is not supported.")
    JWKS_URL_REQUIRED = AuthText("JWKS URL is required.")
    KEY_CANNOT_VERIFY_TOKEN = AuthText("The published key cannot verify this token.")
    NO_MATCHING_JWK = AuthText("No matching JWK found.")
    INVALID_AUDIENCE = AuthText("Invalid audience.")
    INVALID_TOKEN = AuthText("Invalid token.")
    MISSING_SCOPES = AuthText("Missing required scope(s): {scopes}")
    RS_JWKS_NOT_CONFIGURED = AuthText("Resource Server JWKS is not configured.")
    # -- principal binding (v14 C5, 401 `invalid_token`): the selected claim
    # of a verified token cannot name a session owner. Value-free: the claim's
    # value never appears, and its name is the operator's configuration.
    PRINCIPAL_CLAIM_MISSING = AuthText("The token's principal claim is missing.")
    PRINCIPAL_CLAIM_NOT_STRING = AuthText(
        "The token's principal claim is not a string."
    )
    PRINCIPAL_CLAIM_BLANK = AuthText(
        "The token's principal claim is empty or only whitespace."
    )
    # -- JWKS availability (503 `temporarily_unavailable`) --
    JWKS_BACKING_OFF = AuthText("JWKS refresh recently failed for {url}; backing off.")
    JWKS_FETCH_FAILED = AuthText("JWKS fetch failed for {url}.")
    JWKS_REDIRECT_REFUSED = AuthText(
        "JWKS endpoint returned a redirect for {url}; refusing to follow."
    )
    JWKS_TOO_LARGE = AuthText("JWKS response too large for {url}.")
    JWKS_INVALID_JSON = AuthText("Invalid JWKS JSON from {url}.")
    JWKS_INVALID_OBJECT = AuthText("Invalid JWKS object from {url}.")
    JWKS_NO_USABLE_KEYS = AuthText("JWKS contains no usable signing keys.")
    # -- public auth URL validation --
    REDIRECTS_NOT_ALLOWED = AuthText("Redirects are not allowed.")
    PUBLIC_URL_INVALID = AuthText("Invalid public auth URL.")
    PUBLIC_URL_NOT_ABSOLUTE = AuthText(
        "Public auth URL must be an absolute HTTP(S) URL."
    )
    # Consiliency/pmcp#341: was PUBLIC_URL_HTTP_LOOPBACK_ONLY, "Public auth
    # URL only allows http:// URLs for loopback hosts." -- false for every
    # caller that does not allow loopback http (the JWKS URL, the metadata
    # URL, the CLI), where `http://127.0.0.1` reaches it too. It is raised
    # for exactly the plain-http URLs the caller refuses, and says only that.
    PUBLIC_URL_PLAIN_HTTP_REFUSED = AuthText(
        "Plain http:// is not accepted for this public auth URL."
    )
    PUBLIC_URL_NOT_PUBLIC = AuthText(
        "Public auth URL host is a non-public IP literal or loopback name."
    )
    # Consiliency/pmcp#341 rev 2: a host is classified only in the one form
    # every fetcher reads the same way. yarl/aiohttp NFKC- and IDNA-map
    # `１２７.0.0.1` and `127。0。0。1` to 127.0.0.1, and a WHATWG parser
    # decodes `127%2E0%2E0%2E1`; pmcp saw names there. Anything else is
    # refused, not rewritten. Rev 3: the text states the whole rule, from
    # `CANONICAL_HOST_FORMS`, so it is true of every host it refuses.
    PUBLIC_URL_CONTROL_CHARACTER = AuthText(
        "Public auth URL contains a non-printable character."
    )
    # Rev 3: WHATWG ends the authority at `\`; urlsplit and older yarl do
    # not, while current yarl rejects it. Thus the URL below is 127.0.0.1
    # to a browser; pmcp refuses the backslash before any fetcher sees it.
    # `https://127.0.0.1\@auth.example.com/`
    PUBLIC_URL_BACKSLASH = AuthText("Public auth URL contains a backslash.")
    PUBLIC_URL_HOST_NOT_CANONICAL = AuthText(
        "Public auth URL host must be "
        + CANONICAL_HOST_FORMS[0]
        + "; "
        + CANONICAL_HOST_FORMS[1]
        + "; or "
        + CANONICAL_HOST_FORMS[2]
        + "."
    )
    ELICITATION_URL_INVALID = AuthText("Invalid URL-mode elicitation URL.")
    # -- HTTP transport startup refusals --
    UNSUPPORTED_AUTH_MODE = AuthText("Unsupported auth mode.")
    SHARED_SECRET_NEEDS_TOKEN = AuthText(
        "auth_token is required when auth_mode is shared-secret."
    )
    RESOURCE_SERVER_NEEDS_CONFIG = AuthText(
        "resource-server auth mode requires issuer, JWKS URL, and audience."
    )
    RESOURCE_SERVER_ISSUER_NOT_STRING = AuthText(
        "resource-server auth mode requires the issuer to be a single string."
    )
    JWKS_URL_NOT_USABLE = AuthText(
        "The JWKS URL must be an absolute http(s) URL without whitespace."
    )
    METADATA_URL_NOT_USABLE = AuthText(
        "The protected-resource metadata URL must be an absolute http(s) URL "
        "without whitespace."
    )
    REQUIRED_SCOPE_INVALID = AuthText(
        "Each required scope must be a single RFC 6749 scope (printable ASCII, "
        "no space, quote or backslash)."
    )
    METADATA_NEEDS_RESOURCE = AuthText(
        "Protected-resource metadata needs a canonical resource: set "
        "resource_server_audience (--oauth-audience) or an absolute "
        "protected_resource_metadata_url."
    )
    # -- authorization discovery (v14 C4) --
    METADATA_URL_REQUIRED = AuthText(
        "resource-server auth mode with an audience that is not an absolute "
        "http(s) URL requires an explicit protected_resource_metadata_url "
        "(--protected-resource-metadata-url)."
    )
    METADATA_URL_NOT_SERVABLE = AuthText(
        "The protected-resource metadata URL must be printable ASCII with no "
        "quote, backslash or whitespace, and its path must be non-empty, "
        "without a percent sign or dot segment, and not a gateway route "
        "(/mcp, /health, /metrics)."
    )
    METADATA_STRIP_PREFIX_INVALID = AuthText(
        "protected_resource_metadata_strip_prefix must be the leading whole "
        "path segments of the protected-resource metadata URL, such as /pmcp, "
        "with no trailing slash, and must leave a path that is not / or a "
        "gateway route (/mcp, /health, /metrics)."
    )
    AUTHORIZATION_SERVER_ISSUER_INVALID = AuthText(
        "Each authorization server issuer must be an absolute http(s) URL with "
        "no whitespace, user information, query or fragment."
    )
    AUTHORIZATION_SERVER_ISSUERS_MISMATCH = AuthText(
        "In resource-server auth mode the advertised authorization server "
        "issuers must equal the validating issuer exactly."
    )
    PRINCIPAL_CLAIM_INVALID = AuthText(
        "The principal claim must be one nonblank top-level claim name, with no "
        "non-printable characters or surrounding whitespace."
    )
    PRINCIPAL_CLAIM_RESERVED = AuthText(
        "The principal claim cannot name a claim that is the same for every "
        "user of a deployment (iss, aud, azp, client_id, scope, scp, iat, nbf, "
        "exp, jti or typ)."
    )
    # -- HTTP 401/403/503 response bodies (`_auth_response`) --
    UNAUTHORIZED = AuthText("Unauthorized")
    FORBIDDEN = AuthText("Forbidden")
    # The 403 body of an HTTP gateway without a login, for a request addressed
    # to anything but this computer or a listed host. Fixed text: it never
    # repeats the Host the caller sent.
    HOST_NEEDS_LOGIN = AuthText(
        "Forbidden: this gateway has no login, so it accepts only requests "
        "addressed to this computer (localhost, 127.x.x.x or [::1]); to use "
        "another address, set PMCP_AUTH_TOKEN on the gateway, or list the address "
        "with --allowed-origin http://host."
    )
    SERVICE_UNAVAILABLE = AuthText("Service Unavailable")


def auth_messages() -> dict[str, AuthText]:
    """Every registry member, by name."""
    return {
        name: value
        for name, value in vars(AuthMessage).items()
        if isinstance(value, AuthText)
    }


# Membership is identity, not type: an `AuthText` minted anywhere else --
# `AuthText("...")` or `str.__new__(AuthText, ...)` -- is not a member.
_MEMBER_IDS = frozenset(id(value) for value in auth_messages().values())
# Each member's placeholder names, which its fields must match exactly.
_MEMBER_FIELDS = {
    id(value): frozenset(f for _, f, _, _ in string.Formatter().parse(value) if f)
    for value in auth_messages().values()
}
# Note: `_MEMBER_IDS` holds the identities of THIS import's members. A test
# that `importlib.reload`s `pmcp.auth` must reload `pmcp.transport.http` too,
# or http.py keeps passing the old registry's members and every auth
# response is refused.

# RFC 6749 section 3.3: scope = scope-token *( SP scope-token ),
# scope-token = 1*NQCHAR, NQCHAR = %x21 / %x23-5B / %x5D-7E.
_SCOPE_LIST = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+(?: [\x21\x23-\x5B\x5D-\x7E]+)*")


def _is_absolute_http(parsed: ParseResult) -> bool:
    """The absolute-HTTP(S) rule `sanitize_public_auth_url` applies to every
    configured auth URL: an http(s) scheme, a netloc and a hostname."""
    return (
        parsed.scheme in {"https", "http"}
        and bool(parsed.netloc)
        and bool(parsed.hostname)
    )


def _url_field(value: object) -> bool:
    """A `{url}` field: an absolute http(s) URL with no whitespace -- what a
    configured JWKS URL is. Prose ("Token expired.") is not."""
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        parsed = urlparse(value)
        _ = parsed.port
    except ValueError:
        return False
    return _is_absolute_http(parsed)


def _scopes_field(value: object) -> bool:
    """A `{scopes}` field: an RFC 6749 scope list (space-separated
    scope-tokens), what `required_scopes` minus the token's scopes is."""
    return isinstance(value, str) and _SCOPE_LIST.fullmatch(value) is not None


# Every placeholder the registry uses, and the shape its value must have.
# Code-introduced prose in a field fails here at construction, wherever the
# value came from (a literal, a variable, a constant).
_FIELD_VALIDATORS: dict[str, Callable[[object], bool]] = {
    "url": _url_field,
    "scopes": _scopes_field,
}


def _stored_url_ok(url: str) -> bool:
    """True if `url`, sanitised the way every caller stores it, has the
    renderer's `{url}` shape. A value `sanitize_public_auth_url` refuses
    raises ITS registry message (non-public IP literal, plain http, not
    absolute ...), which is more specific than ours (round 9, claude N1)."""
    return _url_field(sanitize_public_auth_url(url))


def check_auth_config(
    *,
    jwks_url: str | None = None,
    metadata_url: str | None = None,
    required_scopes: Iterable[str] | None = None,
) -> None:
    """Refuse at startup any configuration value that a rejection would later
    have to carry in a registry field, if it lacks that field's shape -- with
    the SAME validators the renderer applies (Consiliency/pmcp#326). Without
    this, a JWKS URL with a raw space or a required scope such as `a"b`
    passed startup and made every rejection that names it fail to build (a
    500 instead of the 503/403). One validator, two callers: here, and
    `render_auth_message`.

    A URL is checked as it will be *stored*: `sanitize_public_auth_url`
    first (as `AsyncJWKS` and `normalize_auth_metadata` do), so a value they
    would clean -- a trailing newline from a file-backed secret, a leading
    space -- starts as it does on main, and a value they would refuse or
    silently drop (relative, non-http(s), a non-public IP literal) is
    refused here instead (round 8)."""
    if jwks_url is not None and not _stored_url_ok(jwks_url):
        raise ValueError(render_auth_message(AuthMessage.JWKS_URL_NOT_USABLE))
    if metadata_url is not None and not _stored_url_ok(metadata_url):
        raise ValueError(render_auth_message(AuthMessage.METADATA_URL_NOT_USABLE))
    for scope in required_scopes or ():
        if not _scopes_field(scope) or " " in scope:
            raise ValueError(render_auth_message(AuthMessage.REQUIRED_SCOPE_INVALID))


#: RFC 9728 section 3: the well-known suffix of protected-resource metadata.
PROTECTED_RESOURCE_WELL_KNOWN = "/.well-known/oauth-protected-resource"

#: Never advertised in a challenge `scope` or in `scopes_supported` (v14 C4):
#: a refresh-token grant is the client's business, not this resource's.
UNADVERTISED_SCOPES = frozenset({"offline_access"})


def advertised_scopes(scopes: Iterable[str] | None) -> list[str]:
    """`scopes` in order, without duplicates or `UNADVERTISED_SCOPES`."""
    return [
        scope
        for scope in dict.fromkeys(scopes or ())
        if scope not in UNADVERTISED_SCOPES
    ]


def _is_url_audience(audience: object) -> bool:
    """An audience PMCP can derive metadata from: an http(s) scheme and an
    authority. Anything else (``api://x``, ``urn:...``, a bare name) is opaque."""
    if not isinstance(audience, str):
        return False
    try:
        parts = urlsplit(audience)
    except ValueError:
        return False
    return parts.scheme in {"http", "https"} and bool(parts.netloc)


def _has_control_or_space(value: str) -> bool:
    """True if `value` has a whitespace or other non-printable character."""
    return any(not char.isprintable() or char.isspace() for char in value)


def _is_url_audience_with_control_or_space(audience: str) -> bool:
    """A URL audience once its whitespace and other non-printable characters
    are removed, that had one: it names no one URL (v14 C4 r2)."""
    visible = "".join(
        char for char in audience if char.isprintable() and not char.isspace()
    )
    return _has_control_or_space(audience) and _is_url_audience(visible)


def derive_protected_resource_metadata_url(audience: str) -> str | None:
    """RFC 9728 section 3.1, from the operator's audience only.

    ``scheme://authority/.well-known/oauth-protected-resource<path>``: the
    path as configured (an empty or ``/`` path gives the root well-known URL),
    query and fragment dropped. ``None`` for an opaque audience. The result is
    a candidate, not a validated URL: the caller checks it with
    `check_auth_config` before it is advertised or routed. Nothing of a
    request (Host, Forwarded, the URL it came to) is an input.

    An audience with a whitespace or other non-printable character (a tab,
    CR, LF, NUL, DEL, C1...) gives ``None`` too, checked before `urlsplit`,
    which drops a tab, CR or LF anywhere and strips a leading C0 control or
    space: what it would derive from is not the audience tokens are checked
    against (v14 C4 r2)."""
    if _has_control_or_space(audience) or not _is_url_audience(audience):
        return None
    parts = urlsplit(audience)
    path = "" if parts.path in {"", "/"} else parts.path
    return urlunsplit(
        (parts.scheme, parts.netloc, PROTECTED_RESOURCE_WELL_KNOWN + path, "", "")
    )


#: The gateway's own fixed routes (`pmcp.transport.http.create_http_app`): a
#: metadata URL whose path is one of them would be shadowed by, or shadow,
#: that route, so it is refused (v14 C4 r1).
GATEWAY_ROUTE_PATHS = ("/mcp", "/health", "/metrics")

#: What a challenge's quoted `resource_metadata="..."` and an HTTP header can
#: carry as is: printable ASCII except the quote and backslash (RFC 9110
#: quoted-string), and no space.
_SERVABLE_URL_CHARACTERS = re.compile(r"[!#-\[\]-~]+")


#: Separators a client or proxy may map or decode before it resolves dot
#: segments: a backslash and an encoded slash or backslash split segments, an
#: encoded semicolon starts ``;params`` (v14 C4 r2).
_DISGUISED_SEPARATORS = re.compile(r"\\|%2f|%5c|(%3b)", re.IGNORECASE)


def has_dot_segment(path: str) -> bool:
    """True if a segment of `path` is ``.`` or ``..``, percent-encoded
    (``%2e``, any case) or not, ignoring a ``;params`` suffix (``..;x``):
    a client or proxy may resolve it to another path (RFC 3986 section
    5.2.4), so the URL it is in does not name one route. Before the split, a
    backslash, ``%2f`` or ``%5c`` (any case) counts as ``/`` and ``%3b`` as
    ``;`` (`_DISGUISED_SEPARATORS`)."""
    path = _DISGUISED_SEPARATORS.sub(lambda match: ";" if match.group(1) else "/", path)
    for segment in path.split("/"):
        bare = segment.split(";", 1)[0].lower().replace("%2e", ".")
        if bare in {".", ".."}:
            return True
    return False


def metadata_url_servable(url: str) -> bool:
    """True if `url` -- as stored, after `sanitize_public_auth_url` -- can be
    advertised in a challenge and served at its path, literally (v14 C4 r1).

    Every character printable ASCII, no quote, backslash or whitespace (a
    challenge carries it quoted; a header cannot carry non-ASCII). Its path
    (`urlsplit`, so a ``;params`` suffix is part of it, exactly the path the
    route serves) non-empty, without ``%`` -- the route matches the decoded
    request path, so an encoded configured path would never be reached, and
    is never decoded either -- a dot segment or an empty segment (``//``: a
    client or proxy that collapses it reaches another path, ``//mcp`` is
    ``/mcp``), and not one of `GATEWAY_ROUTE_PATHS`, with or without a
    trailing slash."""
    if not _SERVABLE_URL_CHARACTERS.fullmatch(url):
        return False
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    return (
        bool(path)
        and "%" not in path
        and not has_dot_segment(path)
        and "//" not in path
        and path not in GATEWAY_ROUTE_PATHS
        and path.rstrip("/") not in GATEWAY_ROUTE_PATHS
    )


@dataclass(frozen=True)
class ProtectedResourceMetadataURL:
    """What `resolve_protected_resource_metadata_url` decided."""

    #: The URL to advertise and route, or None for no metadata.
    url: str | None
    #: True when a derived URL was refused by the public-URL rule: the caller
    #: warns once and keeps today's startup without metadata.
    derived_rejected: bool = False


def resolve_protected_resource_metadata_url(
    explicit: str | None,
    *,
    resource_server: bool,
    audience: str | None,
) -> ProtectedResourceMetadataURL:
    """The protected-resource metadata URL from operator configuration.

    An explicit URL (an empty string included) is checked by
    `check_auth_config` (the public-URL rule) and `metadata_url_servable`,
    and refuses to start when invalid, in every auth mode. Unset in
    resource-server mode, a URL audience derives one
    (`derive_protected_resource_metadata_url`); a derived URL either check
    refuses is reported as ``derived_rejected`` -- no metadata, startup unchanged --
    and the rule is not relaxed for loopback or private audiences. An opaque
    audience refuses to start without an explicit URL. Outside resource-server
    mode nothing is derived. The URL returned is the one checked: as stored,
    after `sanitize_public_auth_url` (v14 C4 r2)."""
    if explicit is not None:
        # Set but empty is a value, refused like whitespace (v14 C4 r1).
        check_auth_config(metadata_url=explicit)
        stored = sanitize_public_auth_url(explicit)
        if not metadata_url_servable(stored):
            raise ValueError(render_auth_message(AuthMessage.METADATA_URL_NOT_SERVABLE))
        return ProtectedResourceMetadataURL(stored)
    if not resource_server or not audience:
        return ProtectedResourceMetadataURL(None)
    if _is_url_audience_with_control_or_space(audience):
        # A URL audience, not an opaque one, that names no one URL: warned
        # and skipped like any derived URL that is refused (v14 C4 r2).
        return ProtectedResourceMetadataURL(None, derived_rejected=True)
    derived = derive_protected_resource_metadata_url(audience)
    if derived is None:
        raise ValueError(render_auth_message(AuthMessage.METADATA_URL_REQUIRED))
    try:
        check_auth_config(metadata_url=derived)
        stored = sanitize_public_auth_url(derived)
    except ValueError:
        return ProtectedResourceMetadataURL(None, derived_rejected=True)
    if not metadata_url_servable(stored):
        return ProtectedResourceMetadataURL(None, derived_rejected=True)
    return ProtectedResourceMetadataURL(stored)


def _is_issuer_identity(value: object) -> bool:
    """URL syntax of an issuer identifier (RFC 8414 section 2): an absolute
    http(s) URL with a host and no whitespace or other non-printable
    character, backslash, user information, query or fragment. Syntax only:
    the string is never rewritten, and no host rule beyond syntax applies --
    the issuer is the one the operator validates tokens against."""
    if not isinstance(value, str) or not value.isprintable() or " " in value:
        return False
    if "\\" in value:
        return False
    try:
        parts = urlsplit(value)
        hostname = parts.hostname
        _ = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in {"http", "https"}
        and bool(hostname)
        and "@" not in parts.netloc
        and not parts.query
        and not parts.fragment
        and "?" not in value
        and "#" not in value
    )


def resolve_authorization_server_issuers(
    explicit: Iterable[str] | None,
    *,
    resource_server: bool,
    validating_issuer: str | None,
    metadata_published: bool,
) -> list[str]:
    """The issuer identities advertised in `authorization_servers` (v14 C4).

    Only when protected-resource metadata is published: without it nothing
    is advertised, nothing here is checked and startup is as before the
    setting existed (v14 C4 r1).

    Explicit issuers, else -- in resource-server mode only -- the validating
    issuer; outside that mode an unset list advertises nothing. Every
    advertised string must have issuer URL syntax and is kept exactly as
    configured (a trailing slash included), duplicates dropped. In
    resource-server mode the advertised set must equal the validating issuer
    set exactly -- today one issuer -- or startup is refused; the number of
    entries is not the test. There is no multi-issuer validator: each
    advertised issuer must be one PMCP validates."""
    if not metadata_published:
        return []
    if explicit is None:
        listed: list[object] = [validating_issuer] if resource_server else []
    else:
        listed = list(explicit)
    checked = [*listed, validating_issuer] if resource_server else listed
    # A bare string would iterate as characters: a list is required.
    if isinstance(explicit, str) or not all(
        _is_issuer_identity(issuer) for issuer in checked
    ):
        raise ValueError(
            render_auth_message(AuthMessage.AUTHORIZATION_SERVER_ISSUER_INVALID)
        )
    advertised = [str(issuer) for issuer in dict.fromkeys(listed)]
    if resource_server and set(advertised) != {validating_issuer}:
        raise ValueError(
            render_auth_message(AuthMessage.AUTHORIZATION_SERVER_ISSUERS_MISMATCH)
        )
    return advertised


def _check_registry_fields() -> None:
    """Fail at import if a registry member uses a placeholder that has no
    validator: every field's shape must be checked."""
    unvalidated = set().union(*_MEMBER_FIELDS.values()) - set(_FIELD_VALIDATORS)
    if unvalidated:  # pragma: no cover - a registry edit without a validator
        raise TypeError(f"AuthMessage placeholders without a validator: {unvalidated}")


_check_registry_fields()


def pyjwt_text(exc: BaseException) -> PyJwtText:
    """The one narrow pass-through: pyjwt's text for a class in
    `_FIXED_TEXT_CLAIM_ERRORS`, whose texts are fixed (the test module
    generates and checks every one). Anything else is a `TypeError`."""
    if not isinstance(exc, _FIXED_TEXT_CLAIM_ERRORS):
        raise TypeError(
            f"pyjwt_text() takes a fixed-text pyjwt error, not {type(exc).__name__}"
        )
    if safe_exc_info(exc) is None:
        # Its chain holds a registered value-bearing error: never read
        # (Consiliency/pmcp#297 rev 20).
        raise TypeError(
            "pyjwt_text() takes a pyjwt error that chains no rejected value"
        )
    text = PyJwtText(str(exc), _mint=_PYJWT_MINT)
    text.expired = isinstance(exc, jwt.ExpiredSignatureError)
    return text


def render_auth_message(message: AuthText | PyJwtText, **fields: str) -> str:
    """The text of a registry member with its configuration fields filled,
    or a pyjwt pass-through. `TypeError` for anything else: a non-member
    (checked by identity), an unminted `PyJwtText`, or fields that are not
    exactly the member's placeholders -- a missing field would publish a
    literal `{url}`, a misnamed one would raise `KeyError` deep in a fetch."""
    if isinstance(message, PyJwtText):
        if getattr(message, "_minted", None) is not _PYJWT_MINT or fields:
            raise TypeError("PyJwtText must come from pyjwt_text(), with no fields")
        return str(message)
    if id(message) not in _MEMBER_IDS:
        raise TypeError(
            f"auth messages must be an AuthMessage member, not {type(message).__name__}"
        )
    expected = _MEMBER_FIELDS[id(message)]
    if set(fields) != expected:
        raise TypeError(
            f"AuthMessage fields must be exactly {sorted(expected)}, "
            f"got {sorted(fields)}"
        )
    bad = sorted(k for k, v in fields.items() if not _FIELD_VALIDATORS[k](v))
    if bad:
        raise TypeError(f"AuthMessage field(s) {bad} do not have the expected shape")
    return message.format(**fields)


class _NoRedirectHandler(HTTPRedirectHandler):
    """Refuse HTTP redirects so a public URL cannot 3xx to an internal host."""

    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Request | None:
        raise HTTPError(
            newurl,
            code,
            render_auth_message(AuthMessage.REDIRECTS_NOT_ALLOWED),
            headers,
            fp,
        )


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler)
# Metadata fetches go through a no-redirect opener; tests patch this name.
urlopen = _NO_REDIRECT_OPENER.open

AUTH_SECRET_QUERY_KEYS = {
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

AUTH_DIAGNOSTIC_SECRET_KEYS = {
    "access_token",
    "api_key",
    "apikey",
    "assertion",
    "client_secret",
    "code",
    "cookie",
    "id_token",
    "jwt",
    "password",
    "refresh_token",
    "saml",
    "secret",
    "session",
    "set-cookie",
    "sid",
    "tenant-id",
    "tenant_id",
    "token",
}

#: Where a secret key starts, for the keyword rule in `sanitize_auth_diagnostic`.
_KEYWORD_KEY_START = key_start_pattern(AUTH_DIAGNOSTIC_SECRET_KEYS)

_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])"
    r"[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"
    r"(?![A-Za-z0-9_-])"
)


def redact_auth_url(url: str) -> str:
    """Strip URL userinfo and redact auth-bearing query values."""
    url = encodable(url)  # `quote` raises on a lone surrogate
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return str(url).split("#", 1)[0][:400]
    netloc = parsed.hostname or ""
    if ":" in netloc and not netloc.startswith("["):
        netloc = f"[{netloc}]"
    if port:
        netloc = f"{netloc}:{port}"
    query_parts = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() in AUTH_SECRET_QUERY_KEYS:
            query_parts.append((key, "[REDACTED]"))
        else:
            query_parts.append((key, value))
    query = "&".join(f"{quote(k)}={quote(v)}" for k, v in query_parts)
    return urlunparse((parsed.scheme, netloc, parsed.path, parsed.params, query, ""))


def _is_loopback_host(hostname: str) -> bool:
    """`localhost`, an IPv4 address in 127.0.0.0/8, `::1`, or an IPv4-mapped
    form of 127.0.0.0/8 (`::ffff:127.0.0.1`). The mapped form is unwrapped
    here so the answer does not depend on the running Python's
    `IPv6Address.is_loopback`. A zone id never gets this far: the host has
    already passed `_is_canonical_host` (Consiliency/pmcp#341)."""
    if hostname.lower() == "localhost":
        return True
    try:
        address = ip_address(hostname)
    except ValueError:
        return False
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


# Consiliency/pmcp#341 rev 2: the one host form every fetcher reads alike.
# What is stripped before a URL is checked: leading C0 controls and spaces
# (as `urlsplit` and a WHATWG parser strip them) and a trailing tab, CR or
# LF (a file-backed secret's newline, which `urlsplit` deletes anyway). Any
# other C0 control or DEL is refused: `urlsplit` silently deletes tab, CR
# and LF *inside* a URL (`key\tset.json` -> `keyset.json`) and passes NUL.
# A trailing space is kept, as before, and refused at startup (#326).
_C0_OR_SPACE = "".join(chr(code) for code in range(0x21))
_TRAILING_NEWLINE = "\t\r\n"
# `CANONICAL_HOST_FORMS[0]`: 1-63 letters, digits, hyphens; a letter or
# digit at each end. The last label must also start with a letter: a WHATWG
# parser reads a host whose last label is a number (`example.123`,
# `0x7f.1`) as an IPv4 address or rejects it, and `getaddrinfo` reads
# `2130706433` as 127.0.0.1, so a host whose last label starts with a digit
# is accepted only as a dotted quad (rev 3: "starts with a letter" replaces
# rev 2's WHATWG-number test; it is stricter and states in one phrase).
_LDH_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def _raw_host(netloc: str) -> str:
    """The host exactly as written in `netloc`: no userinfo, no port, brackets
    kept, case kept. `ParseResult.hostname` lowercases and unbrackets it,
    which hides `[v1.fe]` and would let a check pass on a rewritten form."""
    hostinfo = netloc.rpartition("@")[2]
    if hostinfo.startswith("["):
        end = hostinfo.find("]")
        return hostinfo if end < 0 else hostinfo[: end + 1]
    return hostinfo.partition(":")[0]


def _is_canonical_host(raw: str) -> bool:
    """True only for a host in one of `CANONICAL_HOST_FORMS` -- the forms
    yarl/aiohttp, `getaddrinfo` and a WHATWG parser all read as the same name
    or address that `ipaddress` does. Refused rather than rewritten: Unicode
    (NFKC/IDNA mapping turns `１２７.0.0.1` into 127.0.0.1), `%` escapes,
    underscores, empty labels (a trailing dot), legacy numeric and octal
    forms, and a bracketed host that is not IPv6 (`[v1.fe]`)."""
    if not raw.isascii():
        return False
    if raw.startswith("["):
        inner = raw[1:-1]
        if not raw.endswith("]") or "%" in inner:
            return False
        try:
            IPv6Address(inner)
        except ValueError:
            return False
        return True
    labels = raw.split(".")
    if labels[-1][:1].isdigit():
        try:
            return str(IPv4Address(raw)) == raw
        except ValueError:
            return False
    return labels[-1][:1].isalpha() and all(
        _LDH_LABEL.fullmatch(label) for label in labels
    )


# Every IPv6 format that carries an IPv4 address in its low 32 bits, where
# the IPv4 address is what a translator reaches. The set is closed and
# RFC-specified, so enumerating it is defensible -- but the list must not live
# only here. The matrix in tests/test_auth.py names each format with its RFC
# so that a new format is a visible gap rather than a silent one.
_V4_EMBEDDING_NETWORKS = (
    ip_network("::ffff:0:0/96"),  # RFC 4291 IPv4-mapped (IANA special-purpose)
    ip_network("::ffff:0:0:0/96"),  # RFC 2765/6145 IPv4-translated (SIIT); #341 rev 3
    ip_network("::/96"),  # RFC 4291 IPv4-compatible (deprecated)
    ip_network("64:ff9b::/96"),  # RFC 6052 NAT64 well-known prefix (IANA)
)
# RFC 8215 local-use NAT64 (IANA special-purpose 64:ff9b:1::/48): the IPv4
# address sits where the operator's prefix length puts it (RFC 6052 2.2, /32
# to /96), so pmcp cannot locate it. Refused whole, whatever the running
# Python's `is_global` says (#341 rev 3).
_V4_EMBEDDING_UNLOCATABLE = (ip_network("64:ff9b:1::/48"),)
# RFC 5214 §6.1: an ISATAP interface identifier is the full 32 bits
# `00-00-5E-FE` -- or `02-00-5E-FE` with the u/g bit set -- immediately followed
# by the IPv4 address in the low 32 bits. Matching only the `5efe` hextet is not
# enough to identify ISATAP: `2606:4700::1234:5efe:a00:5` is an ordinary global
# address that merely happens to carry `5efe` there, and unwrapping it would
# reject a genuinely public host.
# RFC 3056 6to4 (2002::/16) and RFC 4380 Teredo (2001::/32) embed IPv4
# addresses outside the low 32 bits (`IPv6Address.sixtofour`, `.teredo`,
# whose client address is de-obfuscated). Both prefixes are non-global today,
# but since #341 rev 3 their embedded addresses are classified as well, so
# the answer does not rest on the running Python's special-purpose table.
_ISATAP_INTERFACE_IDS = (0x00005EFE, 0x02005EFE)

# inet_aton part grammar. A part is hex, octal, or decimal; a leading zero is
# read as octal by glibc but as decimal by stricter resolvers, so both readings
# are produced and the host is rejected if either one is non-public.
_HEX_PART = re.compile(r"0[xX][0-9a-fA-F]+")
_OCTAL_PART = re.compile(r"0[0-7]*")
_DECIMAL_PART = re.compile(r"[0-9]+")


def _is_translated_v4(address: IPv6Address) -> bool:
    """A low-32-bit embedding: one of `_V4_EMBEDDING_NETWORKS`, or ISATAP."""
    return any(address in network for network in _V4_EMBEDDING_NETWORKS) or (
        ((int(address) >> 32) & 0xFFFFFFFF) in _ISATAP_INTERFACE_IDS
    )


def _embedded_v4_addresses(address: IPv6Address) -> list[IPv4Address]:
    """Every IPv4 address an IPv6 literal embeds, by every format it matches."""
    found: list[IPv4Address] = []
    if _is_translated_v4(address):
        found.append(IPv4Address(int(address) & 0xFFFFFFFF))
    if address.sixtofour is not None:
        found.append(address.sixtofour)
    if address.teredo is not None:
        found.extend(address.teredo)
    return found


def _is_public_single(address: IPv4Address | IPv6Address) -> bool:
    return bool(
        address.is_global
        and not getattr(address, "is_site_local", False)
        and not address.is_multicast
    )


def _is_public_ip(address: IPv4Address | IPv6Address) -> bool:
    """Classify an address positively, and an IPv6 address on every IPv4
    address it embeds as well (Consiliency/pmcp#341 rev 3).

    Classifying positively (what *is* public) rather than subtracting a list of
    bad properties is deliberate: the subtractive form missed RFC 6598 CGNAT and
    RFC 3879 site-local. `is_global` alone is not enough -- it is True for
    ``fec0::1`` and, on Python 3.10, for multicast. An IPv6 address is public
    only if it is public itself AND every IPv4 address it embeds is public --
    never on an embedded form alone (#341 rev 4: an ISATAP interface id under
    `fe80::/10`, `fd00::/8` or `ff00::/8` carrying 8.8.8.8 is still a
    link-local, unique-local or multicast address, and aiohttp dials it).
    RFC 8215 local-use NAT64 is refused.
    """
    if isinstance(address, IPv6Address):
        if any(address in network for network in _V4_EMBEDDING_UNLOCATABLE):
            return False
        embedded = _embedded_v4_addresses(address)
        if not all(_is_public_single(v4) for v4 in embedded):
            return False
    return _is_public_single(address)


def _numeric_part_values(part: str) -> set[int]:
    """Every integer a resolver could plausibly read one inet_aton part as."""
    if _HEX_PART.fullmatch(part):
        return {int(part, 16)}
    values: set[int] = set()
    if _DECIMAL_PART.fullmatch(part):
        values.add(int(part, 10))
    if _OCTAL_PART.fullmatch(part):
        values.add(int(part, 8))
    return values


def _legacy_numeric_addresses(hostname: str) -> set[IPv4Address]:
    """Read a host as a legacy numeric IPv4 literal, without resolving anything.

    ``ip_address()`` rejects the inet_aton forms that every stock resolver still
    accepts, so ``2852039166``, ``0xA9FEA9FE`` and ``0177.0.0.1`` reach
    169.254.169.254 and 127.0.0.1 with no DNS lookup involved. Treating "did not
    parse" as "must be a DNS name" therefore hands a literal the benefit of the
    doubt owed only to a name.

    Returns every reading; an empty set means the host is genuinely not numeric
    and belongs on the name path.
    """
    parts = hostname.split(".")
    if not 1 <= len(parts) <= 4:
        return set()
    readings: list[list[int]] = []
    for part in parts:
        values = _numeric_part_values(part)
        if not values:
            return set()
        readings.append(sorted(values))

    addresses: set[IPv4Address] = set()
    for combination in product(*readings):
        # inet_aton: every leading part is one byte and the final part fills the
        # remaining low bytes, so `169.254.43518` and `5` are addresses too.
        *head, tail = combination
        if any(value > 0xFF for value in head):
            continue
        if tail >= 1 << (8 * (4 - len(head))):
            continue
        packed = tail
        for index, value in enumerate(head):
            packed |= value << (8 * (3 - index))
        addresses.add(IPv4Address(packed))
    return addresses


#: Names that hosts files and resolvers send to loopback, besides `localhost`.
_LOOPBACK_NAMES = frozenset({"localhost", "localhost6", "ip6-localhost"})


def _is_loopback_name(hostname: str) -> bool:
    """`localhost`, a name under it (RFC 6761), `localhost6` or
    `ip6-localhost`: names no public auth URL may have (Consiliency/pmcp#350).

    Only a reason to refuse. `_is_loopback_host`, which allows an operator's
    plain ``http://`` URL, does not accept these names."""
    name = hostname.lower()
    return name in _LOOPBACK_NAMES or name.endswith(".localhost")


def _is_public_auth_host(hostname: str) -> bool:
    """Report whether an auth URL's host is a public IP literal or a DNS name.

    Only IP literals are actually classified. **A DNS name is accepted without
    being resolved**, so this function cannot tell that ``metadata.example.com``
    points at 169.254.169.254. That limitation is real and tracked by #211; it is
    stated here rather than implied because the caller's error message used to
    claim more than this check performs.

    Legacy numeric forms are *not* names: anything readable as a number is
    canonicalised and classified as the literal it is.
    """
    if _is_loopback_name(hostname):
        return False
    # Only the parse is guarded: a ValueError escaping the classifier would
    # otherwise be misread as "not a literal" and fail open.
    address: IPv4Address | IPv6Address | None
    try:
        address = ip_address(hostname)
    except ValueError:
        address = None
    if address is not None:
        return _is_public_ip(address)
    numeric = _legacy_numeric_addresses(hostname)
    if numeric:
        return all(_is_public_ip(address) for address in numeric)
    return True


def _is_verified_public_auth_host(hostname: str) -> bool:
    """Report whether PMCP itself classified this host as a public literal.

    This is the honest half of :func:`_is_public_auth_host`. That function
    returns True for a DNS name, because rejecting unresolvable names would
    refuse every legitimate ``auth.vendor.com``. But "not rejected" is not
    "checked", and presenting the two identically is the vouch #211 reports.

    A name therefore returns **False** here: PMCP does not resolve names -- a
    deliberate non-goal, since a lookup is TOCTOU-vulnerable and is not SSRF
    defence without connection-time IP pinning -- so it does not know where one
    points and must not imply that it does.
    """
    if _is_loopback_name(hostname):
        return False
    address: IPv4Address | IPv6Address | None
    try:
        address = ip_address(hostname)
    except ValueError:
        address = None
    if address is not None:
        return _is_public_ip(address)
    numeric = _legacy_numeric_addresses(hostname)
    if numeric:
        return all(_is_public_ip(candidate) for candidate in numeric)
    return False


def is_verified_public_auth_url(url: str) -> bool:
    """Report whether PMCP verified where an auth URL points.

    True only for an absolute ``https://`` URL whose host PMCP classified as a
    public IP literal. False for every DNS name, every non-public literal, and
    every ``http://`` URL -- a cleartext hop's destination is not authenticated
    even when the address is public.

    Callers use this to decide what to *claim*, not what to accept: a relay path
    keeps passing an unverified URL through, it just stops vouching for it.
    """
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.netloc or not hostname:
        return False
    return _is_verified_public_auth_host(hostname)


# One provenance-neutral sentence, used on both the downstream relay path and
# the operator acknowledgement path. The acknowledge path echoes a URL the
# operator typed, so the copy must not attribute it to "the server".
UNVERIFIED_URL_CAVEAT = (
    "PMCP has not verified where this URL points -- it checks the URL's form "
    "and rejects private address literals, but it does not resolve host names. "
    "Confirm the destination yourself before opening it."
)


def sanitize_public_auth_url(url: str, *, allow_loopback_http: bool = False) -> str:
    """Validate and redact a public absolute auth metadata or elicitation URL.

    Consiliency/pmcp#341. First, leading C0 controls and spaces are stripped,
    and trailing tabs, CRs and LFs; nothing else is stripped -- a trailing
    space is kept (the startup check then refuses it as whitespace), and a
    trailing NUL or other control character is refused like one anywhere
    else. Then, refused in this order: a character that is not printable
    anywhere -- a C0 or C1 control, DEL, a format character (bidi, zero-width,
    tag), a line or paragraph separator, a space other than the ASCII one
    (`PUBLIC_URL_CONTROL_CHARACTER`); a backslash anywhere
    (`PUBLIC_URL_BACKSLASH`); an unparseable port or host, or port 0
    (`PUBLIC_URL_INVALID`); no http(s) scheme or no host
    (`PUBLIC_URL_NOT_ABSOLUTE`); a host that is not
    a DNS name of dot-separated labels of 1 to 63 ASCII letters, digits and
    hyphens, each starting and ending with a letter or digit, the last
    starting with a letter, so never a number (an IDN in its xn-- form);
    a dotted-quad IPv4 address with no leading zeros;
    or a bracketed IPv6 address with no zone id
    (`PUBLIC_URL_HOST_NOT_CANONICAL`); plain ``http://`` the caller does
    not allow (`PUBLIC_URL_PLAIN_HTTP_REFUSED`); and ``localhost``, a
    name under it, ``localhost6``, ``ip6-localhost`` or a non-public IP address, an IPv6 address also on every IPv4 address it
    embeds (`PUBLIC_URL_NOT_PUBLIC`). A DNS name is not resolved. With
    ``allow_loopback_http`` (only the operator's URL-mode elicitation path),
    ``http://`` to ``localhost`` (any case), ``127.0.0.0/8``, ``::1`` or
    ``::ffff:127.0.0.0/104`` is accepted (`_is_loopback_host`). Userinfo and
    auth-bearing query values are stripped from what is returned, so the
    stored host is the one checked.
    """
    url = url.lstrip(_C0_OR_SPACE).rstrip(_TRAILING_NEWLINE)
    # Any character Python does not count printable: C0, DEL, C1 (U+0080 to
    # U+009F, U+009B among them), format characters (bidi controls,
    # zero-width characters, tag characters), line and paragraph separators
    # and every space but the ASCII one (Consiliency/pmcp#388 round 3: C1 in
    # a peer's elicitation URL reached `pmcp auth connect` raw).
    if not url.isprintable():
        raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_CONTROL_CHARACTER))
    if "\\" in url:
        raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_BACKSLASH))
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        # `from None`: urllib's text quotes the rejected port, and a chained
        # cause reaches any traceback (Consiliency/pmcp#297).
        raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_INVALID)) from None
    if port == 0:
        # Nothing listens on port 0, and `redact_auth_url` would drop it: the
        # URL stored would not be the one given (Consiliency/pmcp#350).
        raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_INVALID))

    if not _is_absolute_http(parsed) or not hostname:
        raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_NOT_ABSOLUTE))
    if not _is_canonical_host(_raw_host(parsed.netloc)):
        raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_HOST_NOT_CANONICAL))

    if parsed.scheme == "http" and (
        not allow_loopback_http or not _is_loopback_host(hostname)
    ):
        raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_PLAIN_HTTP_REFUSED))
    if not (
        allow_loopback_http and parsed.scheme == "http" and _is_loopback_host(hostname)
    ):
        if not _is_public_auth_host(hostname):
            raise ValueError(render_auth_message(AuthMessage.PUBLIC_URL_NOT_PUBLIC))

    return redact_auth_url(url)


@dataclass(frozen=True)
class ResourceServerTokenClaims:
    """Validated non-secret Resource Server token claims."""

    issuer: str
    subject: str | None
    audience: list[str]
    scopes: list[str]
    claims: Mapping[str, Any]


class ResourceServerAuthError(Exception):
    """Raised for failed Resource Server token validation.

    ``description`` must be an `AuthMessage` member (with its ``url`` /
    ``scopes`` fields as keywords) or a `pyjwt_text` pass-through; anything
    else is a `TypeError` at construction (Consiliency/pmcp#326), which a
    subclass cannot avoid either -- whatever it passes up arrives here.
    """

    def __init__(
        self, error: str, description: AuthText | PyJwtText, **fields: str
    ) -> None:
        self.error = error
        # The issuer did sign the token, but it has expired or lacks a scope:
        # both are found only after the signature was verified.
        self.token_was_genuine = error == "insufficient_scope" or (
            isinstance(description, PyJwtText) and description.expired
        )
        self.description = sanitize_auth_diagnostic(
            render_auth_message(description, **fields)
        )
        super().__init__(self.description)


class ResourceServerJWKSUnavailable(ResourceServerAuthError):
    """Raised when Resource Server JWKS cannot be fetched."""

    def __init__(self, description: AuthText, **fields: str) -> None:
        super().__init__("temporarily_unavailable", description, **fields)


class AsyncJWKS:
    """Async TTL-cached JWKS fetcher for Resource Server token validation."""

    def __init__(
        self,
        url: str,
        *,
        ttl_seconds: float = 300,
        max_bytes: int = 512 * 1024,
        forced_refresh_cooldown_seconds: float = 10.0,
        fetch_timeout_seconds: float = 5.0,
        refresh_failure_backoff_seconds: float = 5.0,
    ) -> None:
        self.url = sanitize_public_auth_url(url)
        # The display URL is what a 503 carries in `{url}`: refuse here, not
        # per request, a URL that could not be rendered (#326).
        check_auth_config(jwks_url=self.url)
        self._raw_url = url
        self._ttl_seconds = ttl_seconds
        self._max_bytes = max_bytes
        # S-07 (Consiliency/pmcp#231): at most one *forced* (unknown-kid) refresh
        # per window, so an unauthenticated caller sending random kids cannot
        # drive an outbound fetch per request.
        self._forced_refresh_cooldown_seconds = forced_refresh_cooldown_seconds
        # S-08: a total bound on one fetch (connect + headers + body) ...
        self._fetch_timeout_seconds = fetch_timeout_seconds
        # ... and a shared failure window, so the waiters queued behind a failed
        # fetch fail at once instead of each re-attempting it in turn.
        self._refresh_failure_backoff_seconds = refresh_failure_backoff_seconds
        self._last_forced_refresh: float = float("-inf")
        self._last_refresh_failure: float = float("-inf")
        self._lock: asyncio.Lock | None = None
        self._jwks: Mapping[str, Any] | None = None
        self._expires_at = 0.0

    @property
    def _refresh_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def _cached(self, now: float) -> Mapping[str, Any] | None:
        """The cached JWKS while it is unexpired, else ``None``. Expired keys are
        never served."""
        if self._jwks is not None and now < self._expires_at:
            return self._jwks
        return None

    def _serve_cache_instead(
        self, now: float, *, force_refresh: bool
    ) -> Mapping[str, Any] | None:
        """The unexpired cache when it answers this call without a fetch --
        always for a plain call, and for a forced one while the cooldown is
        active -- else ``None``."""
        cached = self._cached(now)
        if cached is None or not force_refresh:
            return cached
        if now - self._last_forced_refresh < self._forced_refresh_cooldown_seconds:
            return cached
        return None

    async def get(self, *, force_refresh: bool = False) -> Mapping[str, Any]:
        now = time.monotonic()
        # Fast path only: keeps on-cooldown callers off the lock. Not
        # authoritative -- the stamp is written under the lock, so only a check
        # made under the lock is ordered against every stamp (S-07 concurrency).
        served = self._serve_cache_instead(now, force_refresh=force_refresh)
        if served is not None:
            return served
        async with self._refresh_lock:
            now = time.monotonic()
            # (1) Authoritative cache/cooldown re-check: a waiter that queued
            # before another forced caller stamped sees that stamp and its keys.
            served = self._serve_cache_instead(now, force_refresh=force_refresh)
            if served is not None:
                return served
            # (2) S-08 backoff gate: a refresh failed moments ago, so do not
            # stack another fetch behind it. Never stamps the forced-refresh
            # window -- nothing was fetched, so no cooldown is consumed.
            if now - self._last_refresh_failure < self._refresh_failure_backoff_seconds:
                cached = self._cached(now)
                if cached is not None:
                    return cached
                raise ResourceServerJWKSUnavailable(
                    AuthMessage.JWKS_BACKING_OFF, url=self.url
                )
            # (3) A fetch is about to be attempted: the only place the
            # forced-refresh window advances (success or failure alike).
            if force_refresh:
                self._last_forced_refresh = now
            # (4) Fetch; a failure opens the shared backoff window.
            try:
                jwks = await self._fetch()
            except ResourceServerJWKSUnavailable:
                self._last_refresh_failure = time.monotonic()
                raise
            except (TypeError, KeyError):
                # A programming error (e.g. a refused auth message), not an
                # endpoint failure: never a 503, never a backoff window
                # (Consiliency/pmcp#326).
                raise
            except Exception as exc:
                # Any other failure is still a failed refresh: it opens the
                # shared backoff and is the same value-free 503, never a 500
                # that each queued waiter re-earns with its own fetch.
                # Cancellation (a BaseException) is deliberately not caught:
                # it says the caller went away, not that the endpoint failed,
                # so it must not 503 everyone else for the backoff window. The
                # lock and cache are left as they were; the cooldown stamp
                # stays, because the attempt was made.
                self._last_refresh_failure = time.monotonic()
                raise ResourceServerJWKSUnavailable(
                    AuthMessage.JWKS_FETCH_FAILED, url=self.url
                ) from exc
            self._last_refresh_failure = float("-inf")
            self._jwks = jwks
            self._expires_at = time.monotonic() + self._ttl_seconds
            return jwks

    async def get_for_token(self, token: str) -> Mapping[str, Any]:
        jwks = await self.get()
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.InvalidTokenError:
            return jwks
        if isinstance(kid, str) and not _jwks_has_kid(jwks, kid):
            # get() decides whether this forced refresh actually fetches (the
            # S-07 cooldown and the S-08 backoff both live there, under the lock).
            jwks = await self.get(force_refresh=True)
        return jwks

    async def _fetch(self) -> Mapping[str, Any]:
        timeout = aiohttp.ClientTimeout(total=self._fetch_timeout_seconds)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    self._raw_url, allow_redirects=False
                ) as response:
                    if 300 <= response.status < 400:
                        raise ResourceServerJWKSUnavailable(
                            AuthMessage.JWKS_REDIRECT_REFUSED, url=self.url
                        )
                    response.raise_for_status()
                    content = await response.content.read(self._max_bytes + 1)
        except (ResourceServerJWKSUnavailable, TypeError, KeyError):
            # TypeError/KeyError: a programming error, not a fetch failure
            # (Consiliency/pmcp#326).
            raise
        except Exception as exc:
            raise ResourceServerJWKSUnavailable(
                AuthMessage.JWKS_FETCH_FAILED, url=self.url
            ) from exc
        if len(content) > self._max_bytes:
            raise ResourceServerJWKSUnavailable(
                AuthMessage.JWKS_TOO_LARGE, url=self.url
            )
        try:
            jwks = load_json(content, source="JWKS response", encoding="utf-8")
        except (ValueError, RecursionError) as exc:
            # ValueError covers JSONDecodeError and UnicodeDecodeError; a
            # deeply nested body under the size cap raises RecursionError.
            # (`load_json` already classifies all of them as a value-free
            # `JSONParseError`, a ValueError; RecursionError stays listed for
            # the reader.)
            raise ResourceServerJWKSUnavailable(
                AuthMessage.JWKS_INVALID_JSON, url=self.url
            ) from exc
        if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
            raise ResourceServerJWKSUnavailable(
                AuthMessage.JWKS_INVALID_OBJECT, url=self.url
            )
        return jwks


def _jwks_has_kid(jwks: Mapping[str, Any], kid: str) -> bool:
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        return False
    return any(isinstance(key, Mapping) and key.get("kid") == kid for key in keys)


def _select_jwk_key(token: str, jwks: Mapping[str, Any]) -> Any:
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    try:
        key_set = PyJWKSet.from_dict(dict(jwks))
    except jwt.PyJWKSetError as exc:
        # An empty set, or one with no usable key, is a key-set availability
        # problem (503), not a bad token -- and PyJWKSetError is not an
        # InvalidTokenError, so unmapped it escaped as a 500 (see
        # Consiliency/pmcp#320). Fixed text: never echo pyjwt's message or any
        # JWKS content.
        raise ResourceServerJWKSUnavailable(AuthMessage.JWKS_NO_USABLE_KEYS) from exc
    keys = key_set.keys
    if kid:
        for key in keys:
            if key.key_id == kid:
                return key.key
    if len(keys) == 1:
        return keys[0].key
    raise ResourceServerAuthError("invalid_token", AuthMessage.NO_MATCHING_JWK)


def _claim_scopes(claims: Mapping[str, Any]) -> list[str]:
    raw_scope = claims.get("scope")
    scopes: set[str] = set()
    if isinstance(raw_scope, str):
        scopes.update(part for part in raw_scope.split() if part)
    raw_scp = claims.get("scp")
    if isinstance(raw_scp, list):
        scopes.update(part for part in raw_scp if isinstance(part, str) and part)
    return sorted(scopes)


# pyjwt claim-validation errors whose message is fixed text.
_FIXED_TEXT_CLAIM_ERRORS: tuple[type[jwt.InvalidTokenError], ...] = (
    jwt.ExpiredSignatureError,
    jwt.ImmatureSignatureError,
    jwt.InvalidIssuerError,
    jwt.InvalidIssuedAtError,
    jwt.MissingRequiredClaimError,
    jwt.InvalidAlgorithmError,
)


def _decode_with_key(
    token: str,
    signing_key: Any,
    *,
    algorithms: list[str],
    audience: str,
    issuer: str,
) -> dict[str, Any]:
    """``jwt.decode`` with key-preparation failures mapped to ``invalid_token``.

    The token's header picks the algorithm and its ``kid`` picks the key, so an
    unauthenticated caller can pair any allowed algorithm with any published
    key. When they do not fit, pyjwt/cryptography raise from key preparation or
    verification -- ``TypeError`` ("Expecting a PEM-formatted key."),
    ``ValueError``, or ``jwt.InvalidKeyError`` (a ``PyJWTError`` that is not an
    ``InvalidTokenError``) -- which escaped as a 500 (see
    Consiliency/pmcp#231, PR review F1). The ``try`` wraps only this one call,
    whose inputs are the attacker's token and a published key, so a ``TypeError``
    or ``ValueError`` from PMCP's own code elsewhere still surfaces.
    ``InvalidTokenError`` passes through for the caller's own mapping.
    """
    try:
        return jwt.decode(
            token,
            signing_key,
            algorithms=algorithms,
            audience=audience,
            issuer=issuer,
            options={"require": ["iss", "exp", "nbf", "aud"]},
        )
    except jwt.InvalidTokenError:
        raise
    except (jwt.PyJWTError, TypeError, ValueError) as exc:
        raise ResourceServerAuthError(
            "invalid_token", AuthMessage.KEY_CANNOT_VERIFY_TOKEN
        ) from exc


def validate_resource_server_token(
    token: str,
    *,
    issuer: str,
    audience: str,
    required_scopes: list[str] | None = None,
    jwks: Mapping[str, Any] | None = None,
    allowed_algorithms: tuple[str, ...] = ("RS256", "ES256"),
) -> ResourceServerTokenClaims:
    """Validate an AS-issued JWT for PMCP Resource Server mode."""
    if not token:
        raise ResourceServerAuthError("invalid_token", AuthMessage.EMPTY_TOKEN)
    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        if not isinstance(algorithm, str) or algorithm.lower() == "none":
            raise ResourceServerAuthError(
                "invalid_token", AuthMessage.TOKEN_ALGORITHM_UNSUPPORTED
            )
        if jwks is None:
            raise ResourceServerAuthError(
                "invalid_token", AuthMessage.JWKS_URL_REQUIRED
            )
        signing_key = _select_jwk_key(token, jwks)
        claims = _decode_with_key(
            token,
            signing_key,
            algorithms=list(allowed_algorithms),
            audience=audience,
            issuer=issuer,
        )
    except ResourceServerAuthError:
        raise
    except jwt.InvalidAudienceError as exc:
        raise ResourceServerAuthError(
            "invalid_token", AuthMessage.INVALID_AUDIENCE
        ) from exc
    except _FIXED_TEXT_CLAIM_ERRORS as exc:
        # pyjwt's text for these is fixed (or names a claim from PMCP's own
        # required list), so it is safe to keep as the description.
        raise ResourceServerAuthError("invalid_token", pyjwt_text(exc)) from exc
    except jwt.InvalidTokenError as exc:
        # Every other token error may quote the token back (pyjwt names an
        # unknown `crit` extension, for one), so the description is fixed.
        raise ResourceServerAuthError(
            "invalid_token", AuthMessage.INVALID_TOKEN
        ) from exc

    scopes = _claim_scopes(claims)
    # The operator's required scopes the token lacks: names from pmcp's
    # configuration, never the token's (Consiliency/pmcp#297).
    missing_scopes = sorted(
        {scope for scope in required_scopes or [] if scope not in scopes}
    )
    if missing_scopes:
        scope_names = " ".join(missing_scopes)
        raise ResourceServerAuthError(
            "insufficient_scope", AuthMessage.MISSING_SCOPES, scopes=scope_names
        )
    raw_audience = claims.get("aud")
    audiences = raw_audience if isinstance(raw_audience, list) else [raw_audience]
    return ResourceServerTokenClaims(
        # The configured issuer pyjwt just matched the token's `iss` against
        # (exact string equality), never the token's own text: the verified
        # issuer half of a session owner (v14 C5).
        issuer=issuer,
        subject=claims.get("sub") if isinstance(claims.get("sub"), str) else None,
        audience=[str(value) for value in audiences if value],
        scopes=scopes,
        claims=claims,
    )


def sanitize_url_elicitation_url(
    url: str, *, provenance: Literal["remote", "operator"] = "remote"
) -> str:
    """Validate and redact a URL-mode elicitation URL.

    This helper is shared by two call sites whose inputs have very different
    provenance, and one permissiveness cannot be right for both (#211):

    ``remote`` (the default)
        The URL came out of a downstream server's error payload. A loopback
        ``http://`` URL from there is an attempt to steer the operator at
        something on the operator's own machine, so it is refused.

    ``operator``
        The URL was typed by the operator into ``gateway.auth_connect``. Local
        OAuth redirects back to ``http://127.0.0.1``, and refusing that would
        break the frozen local-consent flow, so loopback HTTP stays allowed:
        ``localhost``, ``127.0.0.0/8``, ``[::1]`` and the IPv4-mapped
        ``[::ffff:127.x.y.z]``. Not ``[::127.0.0.1]`` (IPv4-compatible), not
        a legacy numeric form, and never an IPv6 zone id (``[::1%25lo]``),
        which is refused as a non-canonical host (Consiliency/pmcp#341).

    The default is the strict side deliberately: a call site this change misses
    should lose loopback, not silently keep it. Returns ``str`` -- the frozen
    IF-0-ELICIT-1 shape. Ask :func:`is_verified_public_auth_url` separately for
    whether PMCP actually verified the destination.
    """
    try:
        return sanitize_public_auth_url(
            url, allow_loopback_http=provenance == "operator"
        )
    except ValueError as exc:
        raise ValueError(
            render_auth_message(AuthMessage.ELICITATION_URL_INVALID)
        ) from exc


class _UrlTailSpan(NamedTuple):
    """One URL the URL pass rewrote only by encoding its trailing run.

    ``start``/``end`` are offsets into the URL pass's output (the snapshot),
    ``canonical`` is exactly what the URL pass emitted there and ``raw`` is
    the original matched text it replaced."""

    start: int
    end: int
    canonical: str
    raw: str


@dataclass
class _UrlTailRecord:
    """Per-call side record for restoring escaped URL tails
    (Consiliency/pmcp#401).

    ``_sanitize_base`` fills it while it runs and reads only ``claimed``; its
    output is byte-for-byte the unrestored redactor output. ``claimed`` marks that one
    ``_sanitize_base`` call has already used the record; a second call under
    the same record sets ``poisoned`` and the restore then returns its input
    unchanged (fail closed).

    ``base_edits`` holds each base pass's edits (URL, Authorization, Bearer,
    keyword, JWT), in that pass's input offsets, so spans found in the raw
    input can be carried to the base pass's output (Consiliency/pmcp#478).
    Recording them does not change the output either.

    With ``json_text`` the text is one serialized JSON document, and
    ``respelled`` holds what the pass only spelled differently after a JSON
    escape (`_respelled_url_parts`), in the URL pass's output offsets. The
    policy carries those spans through every later pass and puts the original
    spelling back (Consiliency/pmcp#410)."""

    snapshot: str | None = None
    spans: list[_UrlTailSpan] = field(default_factory=list)
    claimed: bool = False
    poisoned: bool = False
    base_edits: list[list[Edit]] | None = None
    json_text: bool = False
    respelled: list[_UrlTailSpan] = field(default_factory=list)
    #: What the policy's patterns and the fixed token shapes match in the
    #: decoded views of the input, and, when they match anything, the edits of
    #: the policy's own passes: each pattern's, then the additive rules'.
    escaped: list[list[tuple[int, int]]] = field(default_factory=list)
    policy_edits: list[list[Edit]] = field(default_factory=list)


# Set only by the two public entry points, each with a fresh record, and reset
# in a ``finally``. A direct ``_sanitize_base`` caller sees ``None``: it records
# nothing and nothing is restored.
_URL_TAIL_RECORD: ContextVar[_UrlTailRecord | None] = ContextVar(
    "_URL_TAIL_RECORD", default=None
)

# The full-match grammar a URL's core must have before its trailing run may be
# restored: ASCII scheme and host, an unreserved path and an unreserved query.
# A conservative proof boundary, not a URL grammar: no ``%``, ``+``, userinfo,
# port or fragment can reach restoration (Consiliency/pmcp#401).
_RESTORABLE_URL_CORE_RE = re.compile(
    r"https?://[A-Za-z0-9.-]+(?:/[A-Za-z0-9._~/-]*)?(?:\?[A-Za-z0-9._~=&-]*)?"
)

# What `_sanitize_base` strips off a URL match before restoration. Main's own
# suffix set is `).,;`; the backslash is added here deliberately. A URL in JSON
# text runs into the `\"` that escapes its closing quote, the URL pass encodes
# that backslash as `%5C`, and the restore puts the backslash back so the JSON
# stays parseable (Consiliency/pmcp#401).
_RESTORABLE_URL_TAIL = ").,;\\"


@contextmanager
def _url_tail_restore(*, json_text: bool = False) -> Iterator[_UrlTailRecord]:
    """Record URL tails for the duration of one public redaction call."""
    record = _UrlTailRecord(json_text=json_text)
    token = _URL_TAIL_RECORD.set(record)
    try:
        yield record
    finally:
        _URL_TAIL_RECORD.reset(token)


def _restore_url_tails(
    text: str, record: _UrlTailRecord, max_length: int | None = None
) -> str:
    """Put back the raw trailing run of each recorded URL in ``text``.

    ``text`` is the final output of every redaction pass. Restoration happens
    only when that output is byte-for-byte the URL pass's snapshot: no later
    pass (Authorization, Bearer, keyword, JWT, operator patterns, additive)
    changed anything, so every recorded offset is exact. Any change by a later
    pass, anywhere in the text, restores nothing. Redactions made by the URL
    pass itself are inside the snapshot and do not cancel restoration.

    Each span must still hold exactly its canonical bytes; it is replaced by
    the raw match, which is the canonical core plus its original trailing
    run. Rebuilt by slicing, never by searching, so a literal canonical URL
    elsewhere is never touched. The later passes include the redactions added
    for Consiliency/pmcp#478 (escaped views and the Authorization credential):
    they cancel the restore like any other change.

    With a nonnegative ``max_length``, only spans wholly inside main's
    ``text[:max_length]`` are restored and nothing past that cut is emitted;
    a span cut by the limit keeps main's partial canonical bytes. A negative
    ``max_length`` returns ``text`` unchanged for the caller's own slice.
    """
    if (
        record.poisoned
        or record.snapshot != text
        or (max_length is not None and max_length < 0)
    ):
        return text
    limit = len(text) if max_length is None else len(text[:max_length])
    parts: list[str] = []
    cursor = 0
    for start, end, canonical, raw in record.spans:
        if end <= limit and text[start:end] == canonical:
            parts.extend((text[cursor:start], raw))
            cursor = end
    parts.append(text[cursor:limit])
    return "".join(parts)


# One JSON escape in serialized text, at any depth of nesting: each document
# inside another doubles the backslashes before the letter. A surrogate pair is
# one escape; half of one is none, so it is never put back.
# A run of backslashes is tried from its start only, or a long one takes
# quadratic time.
_JSON_ESCAPE = (
    r"(?<!\\)(?P<slashes>\\+)(?:(?P<letter>[bfnrt])"
    r"|u(?P<pair>[dD][89abAB][0-9a-fA-F]{2}(?P=slashes)u[dD][c-fC-F][0-9a-fA-F]{2})"
    r"|u(?P<code>(?![dD][89a-fA-F])[0-9a-fA-F]{4}))"
)
_JSON_ESCAPE_RE = re.compile(_JSON_ESCAPE)
_QUERY_TOKEN_RE = re.compile(
    rf"(?P<escape>{_JSON_ESCAPE})|\\+|(?:%[0-9a-fA-F]{{2}})+"
    r"|[A-Za-z0-9_.~/-]+|.",
    re.DOTALL,
)


def _escaped_char(escape: re.Match[str]) -> str:
    """The character a `_JSON_ESCAPE` match spells."""
    if escape["letter"]:
        return {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}[escape["letter"]]
    if escape["code"]:
        return chr(int(escape["code"], 16))
    high, low = int(escape["pair"][:4], 16), int(escape["pair"][-4:], 16)
    return chr(0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00))


def _respelled_url_parts(url: str, printed: str) -> list[_UrlTailSpan]:
    """What `redact_auth_url` only spelled differently in ``url``, a URL match
    in serialized JSON, and ``printed`` as ``printed`` (offsets into it).

    The match runs over JSON escapes: over the line break after a URL into the
    next line (`?v=1\\nTitle:` is printed `?v=1%5CnTitle%3A`), and over the
    `\\u00e9` of a query (`%5Cu00e9`). Listed are

    * every escape in the query, and the `=` after an escaped `&`;
    * from the first escaped character that no URL holds (white space, `<`,
      `>`, `'`) on, and in the `).,;` run before it, everything else the pass
      printed differently, added or dropped: that text is not the URL's.

    Listed is not put back: that takes `_spelled_out`, which a `+` printed as a
    space, a lower-cased host or a dropped `#` never is. Not listed: a value
    the pass replaced, and a backslash that is still the URL's: the one that
    escapes the quote right after a URL stays as the pass printed it
    (Consiliency/pmcp#483).

    The walk below spells the whole of ``printed`` again, piece by piece; if
    the result is not ``printed``, nothing is listed."""
    if _JSON_ESCAPE_RE.search(url) is None:
        return []
    work(len(url) + len(printed))
    head = url.partition("#")[0]
    end_of_url = len(url) + 1
    for escape in _JSON_ESCAPE_RE.finditer(head):
        char = _escaped_char(escape)
        if char.isspace() or char in "<>'":
            end_of_url = escape.start()
            break
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return []  # printed as it was
    prefix, mark, query = head.partition("?")
    host_at = len(parsed.scheme) + len("://")
    path_at = host_at + len(parsed.netloc)
    netloc, path = prefix[host_at:path_at], prefix[path_at:]
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if port:
        host = f"{host}:{port}"

    spans: list[_UrlTailSpan] = []
    pieces: list[str] = []
    at = 0

    def put(shown: str, raw: str, back: bool) -> None:
        nonlocal at
        if back and shown != raw:
            spans.append(_UrlTailSpan(at, at + len(shown), shown, raw))
        pieces.append(shown)
        at += len(shown)

    put(prefix[:host_at], prefix[:host_at], False)
    put(host, netloc, end_of_url < path_at)
    put(path, path, False)

    offset = len(prefix) + len(mark)
    while end_of_url > offset and url[end_of_url - 1 : end_of_url] in tuple(").,;"):
        end_of_url -= 1
    after_ampersand = False

    def put_query_text(text: str, offset: int) -> None:
        nonlocal after_ampersand
        for token in _QUERY_TOKEN_RE.finditer(text):
            raw = token.group()
            shown = quote(unquote(raw.replace("+", " ")))
            back = offset + token.start() >= end_of_url
            if token["escape"]:
                back = True
                after_ampersand = after_ampersand or _escaped_char(token) == "&"
            elif raw == "=" and after_ampersand:
                back, after_ampersand = True, False
            put(shown, raw, back)

    any_shown = False
    for number, pair in enumerate(query.split("&") if query else []):
        if number:
            put("&" if pair and any_shown else "", "&", offset >= end_of_url)
            offset += 1
        if not pair:
            continue  # the pass drops an empty pair
        if not any_shown:
            pieces.append("?")
            at += 1
            any_shown = True
        key, equals, value = pair.partition("=")
        put_query_text(key, offset)
        value_at = offset + len(key) + len(equals)
        if unquote(key.replace("+", " ")).lower() in AUTH_SECRET_QUERY_KEYS:
            put("=" + quote("[REDACTED]"), "", False)
        else:
            put("=", equals, value_at >= end_of_url)
            put_query_text(value, value_at)
        offset += len(pair)
    put("", url[len(head) :], len(head) >= end_of_url)
    return spans if "".join(pieces) == printed else []


def _spelled_out(span: _UrlTailSpan) -> bool:
    """Does what the URL pass printed spell the whole original? Then putting
    it back only decodes the pass's own percent escapes, and shows no character
    that the pass had not printed. The policy puts nothing else back, whatever
    its rules make of it."""
    return unquote_to_bytes(span.canonical) == span.raw.encode()


class _JsonView(NamedTuple):
    """A serialized document (``leaf`` False), or one string of it, decoded.
    ``at`` holds the offset in the whole document of each character, and of the
    end."""

    text: str
    at: Sequence[int]
    leaf: bool


_JSON_STRING_RE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.DOTALL)
_JSON_CHARS_RE = re.compile(
    r"[^\\]+|\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"
    r"|\\u[0-9a-fA-F]{4}|\\.",
    re.DOTALL,
)


def _json_views(text: str, wanted: Sequence[int]) -> tuple[list[_JsonView], list[int]]:
    """``text``, a JSON document, and each string in it that holds one of the
    offsets ``wanted`` (ascending), decoded exactly once; and the same for a
    string that is itself a document. A string that is not one is a leaf.

    Then the offsets in ``text`` where a line starts, ascending: at each
    string, and in a leaf at each line break. A line runs to the next start."""
    views = [_JsonView(text, range(len(text) + 1), False)]
    starts = {0}
    for view in views:  # grows
        if view.leaf:
            for line_break in re.finditer(r"\r?\n", view.text):
                starts.add(view.at[line_break.start()])
            continue
        work(len(view.text))
        for literal in _JSON_STRING_RE.finditer(view.text):
            start, end = view.at[literal.start()], view.at[literal.end()]
            starts.add(start)
            i = bisect.bisect_left(wanted, start)
            if i == len(wanted) or wanted[i] >= end:
                continue
            parts: list[str] = []
            at: list[int] = []
            for token in _JSON_CHARS_RE.finditer(
                view.text, literal.start() + 1, literal.end() - 1
            ):
                part = token.group()
                if part[0] == "\\":
                    # half of a surrogate pair cannot be encoded
                    part = encodable(load_json(f'"{part}"', source="JSON escape"))
                    at.append(view.at[token.start()])
                else:
                    at.extend(view.at[token.start() : token.end()])
                parts.append(part)
            at.append(view.at[literal.end() - 1])
            string = "".join(parts)
            views.append(_JsonView(string, at, not _is_json_document(string)))
    return views, sorted(starts)


def _is_json_document(text: str) -> bool:
    """Is ``text`` a JSON document that can hold a string?"""
    if text.lstrip()[:1] not in tuple('{["'):
        return False
    try:
        load_json(text, source="redaction candidate")
    except (ValueError, RecursionError):
        return False
    return True


def _carry_respelled(
    spans: list[_UrlTailSpan], edits: list[Edit]
) -> list[_UrlTailSpan]:
    """``spans`` (ascending) in the output of the pass that made ``edits``. A
    span the pass changed any part of is dropped."""
    if not spans or not edits:
        return spans
    work(len(spans) + len(edits))
    carried: list[_UrlTailSpan] = []
    shift = i = 0
    for span in spans:
        while i < len(edits) and edits[i].end - edits[i].kept_suffix <= span.start:
            shift += edits[i].new_len - (edits[i].end - edits[i].start)
            i += 1
        if i == len(edits) or edits[i].start + edits[i].kept_prefix >= span.end:
            carried.append(
                span._replace(start=span.start + shift, end=span.end + shift)
            )
    return carried


def _respell(text: str, spans: list[_UrlTailSpan]) -> tuple[str, list[int]]:
    """``text``, the output of every redaction pass, with the original spelling
    of each of ``spans`` (ascending), and where each one then starts. Each one
    replaces exactly the characters a pass wrote for it, and only where they
    are all still there."""
    parts: list[str] = []
    places: list[int] = []
    cursor = shift = 0
    for start, end, shown, raw in spans:
        places.append(start + shift)
        if start >= cursor and text[start:end] == shown:
            parts.extend((text[cursor:start], raw))
            cursor = end
            shift += len(raw) - len(shown)
    parts.append(text[cursor:])
    return "".join(parts), places


def _span_edits(text: str, spans: list[Span]) -> list[Edit]:
    """The edits that apply the disjoint ``spans`` to ``text``."""
    return [make_edit(a, b, text[a:b], new) for a, b, new in spans]


def _put_back(redacted: str, text: str, record: _UrlTailRecord) -> list[Edit]:
    """The edits `_restore_url_tails` made to ``redacted`` to get ``text``."""
    if text == redacted:
        return []
    return [make_edit(*span) for span in record.spans]


def _registered_then_encodable(text: str) -> str:
    """``text`` without registered values and with a UTF-8 encoding. The
    values go first, as they were registered; and again when the text changed,
    because joining a surrogate pair can spell one."""
    text = redact_registered(text)
    readable = encodable(text)
    return text if readable == text else redact_registered(readable)


def sanitize_auth_diagnostic(value: object, *, max_length: int | None = 400) -> str:
    """Return a display-safe diagnostic string for auth failures.

    The redactor's own rules run first, unchanged (`_sanitize_base`); the
    additive rules (`pmcp.redaction_additive`) then run over that output and
    can only replace more of it with the marker (Consiliency/pmcp#234). The
    cut is taken last, as before.

    The spans of `escape_view_spans`, found in the raw input, are carried
    through the base pass's recorded edits and applied with the additive
    rules (Consiliency/pmcp#478). Tokens with a fixed form that only a decoded
    view shows, and the word after a keyword and escaped white space, are
    withheld last, over the finished text.
    """
    # An exception goes through `exception_text`: a validation error's own
    # text carries the rejected value (Consiliency/pmcp#297).
    raw = exception_text(value) if isinstance(value, BaseException) else str(value)
    # Exact-value redaction of resolved secrets and the service-account token
    # first, before every other pass and the cut (Consiliency/pmcp#487 plan
    # 3.7): unconditional, raw and JSON-escaped forms.
    raw = _registered_then_encodable(raw)
    with _url_tail_restore() as record:
        base = _sanitize_base(raw)
        carried = carried_view_spans(raw, base, _usable_edits(record))
        # Tokens with a fixed form behind an escape (Consiliency/pmcp#482), and
        # the word after a keyword and escaped white space
        found = escaped_spans(raw, [fixed_shape_spans])
        if any(found):
            merged = additive_spans(base, None, carried)
            redacted = apply_redaction_spans(base, merged)
            text = _restore_url_tails(redacted, record)
            edits = _usable_edits(record) or [[]]
            edits += [_span_edits(base, merged), _put_back(redacted, text, record)]
            spans: list[Span] = []
            for number, each in enumerate(found):  # a keyword is read in keys too
                spans += carry_escaped_spans(raw, each, edits, text, keys=number == 1)
            text = withhold_spans(text, spans)
            return text if max_length is None else text[:max_length]
        # Not merely redundant: with nothing carried (the common case) the
        # call stays today's one-argument `redact_additive(base)`, which
        # `test_context_reset_on_exception` replaces with a one-argument stub.
        text = (
            redact_additive(base, extra=carried) if carried else redact_additive(base)
        )
        # Last, after every redaction pass and before the cut
        # (Consiliency/pmcp#401).
        text = _restore_url_tails(text, record, max_length)
    return text if max_length is None else text[:max_length]


def _sanitize_base(text: str) -> str:
    """The redactor's own rules, in order: URLs, Authorization, Bearer, the
    keyword rule, JWTs.

    Under a public entry point's record (`_url_tail_restore`) it also records
    which URL matches only had their trailing run encoded, and the exact
    text after the URL pass (Consiliency/pmcp#401), and each pass's edits
    (Consiliency/pmcp#478). The returned text is unchanged by recording."""
    record = _URL_TAIL_RECORD.get()
    if record is not None:
        if record.claimed:
            # A second call under one record: its offsets would not line up
            # with the first. Fail closed (main's output, nothing restored).
            record.poisoned = True
            record = None
        else:
            record.claimed = True
    # Cumulative length change of the URL pass so far: translates a match's
    # input offset into its offset in the URL pass's output.
    shift = 0
    # Each pass's edits (Consiliency/pmcp#478); appended to only under a record.
    url_edits: list[Edit] = []
    auth_edits: list[Edit] = []
    bearer_edits: list[Edit] = []
    keyword_values: list[tuple[int, int]] = []
    jwt_edits: list[Edit] = []

    def redact_url_match(match: re.Match[str]) -> str:
        nonlocal shift
        whole = match.group(0)
        raw_url = whole.rstrip(").,;")  # trailing sentence punctuation, in one pass
        out = redact_auth_url(raw_url) + whole[len(raw_url) :]
        core = whole.rstrip(_RESTORABLE_URL_TAIL)
        if (
            record is not None
            and core != whole
            and out != whole
            and _RESTORABLE_URL_CORE_RE.fullmatch(core)
            # The core is unchanged by URL redaction and normalization, and
            # is what the URL pass printed: the only difference a restore can
            # make is the original trailing run.
            and redact_auth_url(core) == core
            and out.startswith(core)
        ):
            start = match.start() + shift
            record.spans.append(_UrlTailSpan(start, start + len(out), out, whole))
        elif record is not None and record.json_text and out != whole:
            start = match.start() + shift
            record.respelled += [
                span._replace(start=start + span.start, end=start + span.end)
                for span in _respelled_url_parts(
                    raw_url, out[: len(out) - len(whole) + len(raw_url)]
                )
            ]
        shift += len(out) - len(whole)
        if record is not None and out != whole:
            url_edits.append(make_edit(match.start(), match.end(), whole, out))
        return out

    text = re.sub(r"https?://[^\s\"'<>]+", redact_url_match, text)
    if record is not None:
        record.snapshot = text
    recording = record is not None
    # These two patterns are mirrored, with the value stopping at a quote or
    # a backslash, by `pmcp.redaction_additive._BASE_AUTHORIZATION_RE` and
    # `_BASE_BEARER_RE`; `test_base_rules_in_views_are_the_base_pass_rules`
    # pins them to this source text, so change both together.
    text = re.sub(
        r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?[^\s,;]+",
        _recording(r"\1[REDACTED]", auth_edits if recording else None),
        text,
    )
    text = re.sub(
        r"(?i)(\bbearer\s+)[^\s,;]+",
        _recording(r"\1[REDACTED]", bearer_edits if recording else None),
        text,
    )
    before_keywords = text
    text = redact_keyword_values(
        text, _KEYWORD_KEY_START, edits=keyword_values if recording else None
    )
    text = _JWT_RE.sub(_recording("[REDACTED]", jwt_edits if recording else None), text)
    if record is not None:
        record.base_edits = [
            url_edits,
            auth_edits,
            bearer_edits,
            [
                make_edit(start, end, before_keywords[start:end], "[REDACTED]")
                for start, end in keyword_values
            ],
            jwt_edits,
        ]
    return text


def _recording(
    template: str, sink: list[Edit] | None
) -> Callable[[re.Match[str]], str]:
    """A replacement function that returns exactly what ``re.sub`` returns for
    the string ``template`` (`Match.expand`), and appends the edit to
    ``sink`` when one is given (Consiliency/pmcp#478)."""

    def replace(match: re.Match[str]) -> str:
        out = match.expand(template)
        if sink is not None and out != match.group(0):
            sink.append(make_edit(match.start(), match.end(), match.group(0), out))
        return out

    return replace


def _usable_edits(record: _UrlTailRecord | None) -> list[list[Edit]] | None:
    """The record's base-pass edits, or None when there is no record or a
    second base pass poisoned it (callers then fall back to reading the base
    output)."""
    if record is None or record.poisoned or record.base_edits is None:
        return None
    return record.base_edits


def _parse_www_auth_params(raw: str) -> dict[str, str]:
    params: dict[str, str] = {}
    index = 0
    length = len(raw)
    while index < length:
        while index < length and raw[index] in " \t,":
            index += 1
        key_start = index
        while index < length and (raw[index].isalnum() or raw[index] in "_-"):
            index += 1
        key = raw[key_start:index].lower()
        while index < length and raw[index].isspace():
            index += 1
        if not key or index >= length or raw[index] != "=":
            break
        index += 1
        while index < length and raw[index].isspace():
            index += 1
        if index < length and raw[index] == '"':
            index += 1
            value_parts: list[str] = []
            while index < length:
                char = raw[index]
                if char == "\\" and index + 1 < length:
                    value_parts.append(raw[index + 1])
                    index += 2
                    continue
                if char == '"':
                    index += 1
                    break
                value_parts.append(char)
                index += 1
            params[key] = "".join(value_parts)
        else:
            value_start = index
            while index < length and raw[index] not in ", \t":
                index += 1
            params[key] = raw[value_start:index]
        while index < length and raw[index] not in ",":
            index += 1
    return params


def parse_www_authenticate(header: str) -> AuthChallengeInfo | None:
    """Parse a WWW-Authenticate challenge for non-secret MCP auth hints."""
    if not header.strip():
        return None

    # Split only on commas that start another auth scheme or parameter boundary.
    challenge = header.strip()
    scheme, _, rest = challenge.partition(" ")
    if not scheme:
        return None

    params = _parse_www_auth_params(rest)

    scope = params.get("scope")
    missing = params.get("missing_scope") or scope or ""
    missing_scopes = [part for part in missing.split() if part]
    resource_metadata_url = None
    resource_metadata_url_verified = False
    if params.get("resource_metadata"):
        try:
            resource_metadata_url = sanitize_public_auth_url(
                params["resource_metadata"]
            )
        except ValueError:
            resource_metadata_url = None
        else:
            resource_metadata_url_verified = is_verified_public_auth_url(
                params["resource_metadata"]
            )

    return AuthChallengeInfo(
        scheme=scheme,
        resource_metadata_url=resource_metadata_url,
        resource_metadata_url_verified=resource_metadata_url_verified,
        scope=scope,
        missing_scopes=missing_scopes,
        error=params.get("error"),
        error_description=sanitize_auth_diagnostic(params["error_description"])
        if params.get("error_description")
        else None,
    )


def protected_resource_metadata_urls(endpoint_url: str) -> list[str]:
    """Candidate OAuth protected-resource metadata URLs for a downstream
    endpoint, in the order to try them: path-scoped, then root."""
    try:
        # `urlsplit`, not `urlparse`: a `;params` suffix is part of the path
        # (v14 C4 r1), as on the gateway side.
        parsed = urlsplit(endpoint_url)
    except ValueError:
        # Caught at the parse site: urllib's text quotes the URL
        # (Consiliency/pmcp#388 round 2). An unparseable URL has no candidates.
        return []
    if not parsed.scheme or not parsed.netloc:
        return []
    root = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
    candidates: list[str] = []
    path = parsed.path.rstrip("/")
    # Path-scoped first, root fallback second (RFC 9728 section 3.1; v14 C4):
    # a server that hosts several resources answers the path-scoped URL. A
    # path with a dot segment names no one resource: root only (v14 C4 r1).
    if path and not has_dot_segment(path):
        candidates.append(f"{root}{PROTECTED_RESOURCE_WELL_KNOWN}{path}")
    candidates.append(f"{root}{PROTECTED_RESOURCE_WELL_KNOWN}")
    return candidates


def normalize_auth_metadata(
    metadata: Mapping[str, object] | None = None,
    *,
    protected_resource_metadata_url: str | None = None,
    authorization_server_metadata_url: str | None = None,
    oidc_issuer_url: str | None = None,
    oidc_discovery_url: str | None = None,
    client_id_metadata_document_url: str | None = None,
    declared_scopes: list[str] | None = None,
    granted_scopes: list[str] | None = None,
    missing_scopes: list[str] | None = None,
    diagnostics: list[str] | None = None,
) -> AuthMetadataInfo:
    """Normalize untrusted authorization metadata into PMCP's public shape."""
    normalized_diagnostics = [sanitize_auth_diagnostic(d) for d in (diagnostics or [])]
    # Per-field, not per-object: these five URLs are independent, so one flag
    # cannot be honest about a mix of a literal and a name (#211).
    verified_urls: list[str] = []

    def public_url(raw_url: str | None, field_name: str) -> str | None:
        if not raw_url:
            return None
        try:
            safe_url = sanitize_public_auth_url(raw_url)
        except ValueError as exc:
            normalized_diagnostics.append(
                f"{field_name} ignored: {sanitize_auth_diagnostic(exc)} "
                f"({redact_auth_url(raw_url)})"
            )
            return None
        if is_verified_public_auth_url(raw_url):
            verified_urls.append(field_name)
        else:
            normalized_diagnostics.append(
                f"{field_name} is relayed unverified: PMCP did not resolve "
                f"{safe_url} and cannot confirm where it points."
            )
        return safe_url

    metadata = metadata or {}
    scopes_supported = metadata.get("scopes_supported")
    scope_text = metadata.get("scope")
    inferred_scopes: list[str] = []
    if isinstance(scopes_supported, list):
        inferred_scopes = [s for s in scopes_supported if isinstance(s, str)]
    elif isinstance(scope_text, str):
        inferred_scopes = [s for s in scope_text.split() if s]

    issuer = metadata.get("issuer")
    authorization_servers = metadata.get("authorization_servers")
    auth_server_url = authorization_server_metadata_url
    if not auth_server_url and isinstance(authorization_servers, list):
        auth_server_url = next(
            (s for s in authorization_servers if isinstance(s, str)), None
        )

    client_id_doc = client_id_metadata_document_url
    if not client_id_doc and isinstance(
        metadata.get("client_id_metadata_document"), str
    ):
        client_id_doc = str(metadata["client_id_metadata_document"])

    issuer_url = oidc_issuer_url or issuer

    return AuthMetadataInfo(
        protected_resource_metadata_url=public_url(
            protected_resource_metadata_url, "protected_resource_metadata_url"
        ),
        authorization_server_metadata_url=public_url(
            auth_server_url, "authorization_server_metadata_url"
        ),
        oidc_issuer_url=public_url(issuer_url, "oidc_issuer_url")
        if isinstance(issuer_url, str)
        else None,
        oidc_discovery_url=public_url(oidc_discovery_url, "oidc_discovery_url"),
        client_id_metadata_document_url=public_url(
            client_id_doc, "client_id_metadata_document_url"
        ),
        declared_scopes=list(
            dict.fromkeys([*(declared_scopes or []), *inferred_scopes])
        ),
        granted_scopes=granted_scopes or [],
        missing_scopes=missing_scopes or [],
        diagnostics=normalized_diagnostics,
        verified_urls=verified_urls,
    )


#: The object :func:`_embedded_object_text` finds. Anchored at a line's
#: start, so each line is scanned once: unanchored, ``(\{.*\})`` restarts at
#: every ``{`` and is quadratic on a peer's text of many ``{`` and no ``}``.
_EMBEDDED_OBJECT_RE = re.compile(r"(?m)^[^{\n]*(\{[^\n]*\})")


def _embedded_object_text(text: str) -> str | None:
    r"""What ``re.search(r"(\{.*\})", text)`` finds -- on the first line
    holding a ``{`` with a ``}`` after it, from that ``{`` to the line's last
    ``}`` -- in linear time (round 1 codex F001's audit: the unanchored regex
    took 368 s at 1 MiB)."""
    # Missing either brace makes a match impossible; skip regex work only in
    # that case (Consiliency/pmcp#444). Text containing both braces still uses
    # the unchanged anchored regex and its linear per-line scanning cost. Both
    # braces are necessary, not sufficient: same-line matching still applies.
    # The 50/200ms elicitation wall tests cover this fast path; separate CPU
    # growth tests exercise actual matching on long and repeated short lines.
    # This is no universal timing guarantee or confirmed hosted-cause diagnosis.
    if "{" not in text or "}" not in text:
        return None
    found = _EMBEDDED_OBJECT_RE.search(text)
    return found.group(1) if found else None


def parse_url_elicitation_error(payload: object) -> list[UrlElicitationInfo]:
    """Parse JSON-RPC URLElicitationRequiredError payloads.

    An exception whose chain holds a registered value-bearing error yields
    nothing: an elicitation comes from the SDK or a downstream, never from
    validation, and the rejected value must not be read back as an
    elicitation id or URL (Consiliency/pmcp#297 rev 20, round-18 codex F001).
    """
    if isinstance(payload, BaseException):
        if safe_exc_info(payload) is None:
            return []
        payload = payload.args[0] if payload.args else str(payload)
    if isinstance(payload, str):
        payload_text = payload
        try:
            payload = load_json(payload_text, source="URL elicitation payload")
        except json.JSONDecodeError:
            embedded = _embedded_object_text(payload_text)
            if embedded is None:
                return []
            try:
                payload = load_json(embedded, source="URL elicitation payload")
            except json.JSONDecodeError:
                return []
    if not isinstance(payload, Mapping):
        return []

    error = payload.get("error", payload)
    if not isinstance(error, Mapping) or error.get("code") != -32042:
        return []
    data = error.get("data")
    if not isinstance(data, Mapping):
        data = error

    entries = data.get("elicitations")
    if not isinstance(entries, list):
        entries = [data]

    parsed_entries: list[UrlElicitationInfo] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        elicitation_id = entry.get("elicitationId") or entry.get("elicitation_id")
        url = entry.get("url")
        if not isinstance(elicitation_id, str) or not isinstance(url, str):
            continue
        if not elicitation_id.isprintable():
            # Printable only, like its URL: it is shown to the operator and
            # copied into `next_step` (Consiliency/pmcp#388 round 3).
            continue
        try:
            safe_url = sanitize_url_elicitation_url(url, provenance="remote")
        except ValueError:
            continue
        message = entry.get("message")
        verified = is_verified_public_auth_url(url)
        # `next_step` is the string an agent actually follows, so the caveat has
        # to live inside it. A `url_verified: false` field alongside an
        # unqualified "Open the URL" instruction still gets the URL opened.
        follow_up = (
            "open the URL out of band, complete consent, then call "
            f"gateway.auth_connect(auth_mode='url_elicitation', "
            f"server_name='<server>', elicitation_id='{elicitation_id}', "
            "consent_acknowledged=true)."
        )
        parsed_entries.append(
            UrlElicitationInfo(
                elicitation_id=elicitation_id,
                url=safe_url,
                url_verified=verified,
                message=message if isinstance(message, str) else None,
                next_step=(
                    f"{follow_up[0].upper()}{follow_up[1:]}"
                    if verified
                    else f"{UNVERIFIED_URL_CAVEAT} Once confirmed, {follow_up}"
                ),
            )
        )
    return parsed_entries


def fetch_json_metadata(
    url: str, *, timeout: float = 5.0
) -> tuple[dict[str, object] | None, str | None]:
    """Fetch public auth metadata without forwarding credentials.

    This is the fail-closed side of #211. PMCP *retrieves* this URL itself, so
    "accepted but unverified" is not good enough here the way it is on a relay
    path: the host must be one PMCP classified as a public IP literal. Loopback
    HTTP and unresolved names are both refused, and refused **before** the
    opener is reached, so a rejected URL is never requested.

    This gates the interface rather than removing it: ``fetch_json_metadata`` is
    frozen by IF-0-SAFEURL-4 (``plans/phase-plan-v4-safeurl.md``), so deleting
    it would break that freeze even though it has no production caller today.
    """
    try:
        safe_url = sanitize_public_auth_url(url)
    except ValueError as exc:
        return None, sanitize_auth_diagnostic(exc)
    if not is_verified_public_auth_url(url):
        return None, (
            f"{safe_url}: refused before fetching -- PMCP retrieves only URLs "
            "whose host it verified as a public IP literal, and it does not "
            "resolve host names."
        )
    try:
        request = Request(safe_url, headers={"Accept": "application/json"})
        with urlopen(request, timeout=timeout) as response:
            content_type = response.headers.get("content-type", "")
            body = response.read(1024 * 256)
        if "json" not in content_type.lower():
            return None, f"{safe_url} returned non-JSON content"
        data = load_json(body, source="auth metadata response", encoding="utf-8")
        if not isinstance(data, dict):
            return None, f"{safe_url} returned JSON that was not an object"
        return data, None
    except Exception as exc:
        return None, f"{safe_url}: {sanitize_auth_diagnostic(exc)}"
