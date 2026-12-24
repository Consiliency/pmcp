"""Bind resource-server HTTP sessions to a verified principal (v14 C5).

The MCP SDK's ``StreamableHTTPSessionManager`` records, for each session, the
principal of the request that opened it -- ``(client_id, issuer, subject)``
from ``scope["user"].access_token`` -- and answers a request for that session
from any other principal exactly as it answers an unknown session (``404
Session not found``). It can only do that when ``scope["user"]`` is an
``AuthenticatedUser``; before this module pmcp set none, so every session was
unowned and any token the gateway accepted could drive any session.

``principal_from_claims`` turns a token pmcp has already verified
(signature, issuer, audience, expiry and required scopes, by
``validate_resource_server_token``) into that ``AuthenticatedUser``:

* the principal is ONE operator-selected claim (``--principal-claim`` /
  ``PMCP_PRINCIPAL_CLAIM``, default ``sub``), used for every token -- there is
  no per-token fallback to another claim and no dotted (nested) lookup;
* its value must be a string with non-whitespace content, kept exactly as the
  token carries it (no stripping, no Unicode normalisation);
* the SDK subject is the canonical JSON array ``[issuer, claim name, value]``,
  so no choice of values can make two different principals encode alike;
* the access token's ``token`` is a fixed placeholder, its ``client_id`` the
  gateway's fixed identity, and its ``claims`` hold only the configured issuer:
  neither the raw bearer nor any other claim reaches the SDK.

Shared-secret and unauthenticated modes set no user, so their sessions stay
unowned exactly as before. Session binding is not tenant isolation.
"""

from __future__ import annotations

import json
from collections.abc import MutableMapping
from typing import Any

from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from starlette.authentication import AuthCredentials

from pmcp.auth import (
    AuthMessage,
    ResourceServerAuthError,
    ResourceServerTokenClaims,
    render_auth_message,
)

#: The default principal claim (RFC 7519 ``sub``).
DEFAULT_PRINCIPAL_CLAIM = "sub"

#: Claims that are the same for every user of a deployment, or describe the
#: token rather than its user: selecting one would put every caller in one
#: principal and let any of them drive any session.
RESERVED_PRINCIPAL_CLAIMS: frozenset[str] = frozenset(
    {
        "iss",
        "aud",
        "azp",
        "client_id",
        "scope",
        "scp",
        "iat",
        "nbf",
        "exp",
        "jti",
        "typ",
    }
)

#: ``AccessToken.token`` for every bridged principal: never the raw bearer.
VERIFIED_TOKEN_PLACEHOLDER = "pmcp-verified"
#: ``AccessToken.client_id`` for every bridged principal: one fixed gateway
#: identity, so the session owner is decided by issuer and principal alone.
GATEWAY_CLIENT_ID = "pmcp-gateway"


def validate_principal_claim(name: object) -> str:
    """Return ``name`` if it can select the principal claim, else raise.

    Run once, at startup. The name must be a non-blank string with no
    surrounding whitespace and only printable characters (no control, format
    or separator character other than an inner space), and must not
    be one of :data:`RESERVED_PRINCIPAL_CLAIMS`. It names one top-level claim
    literally: a dot is part of the name (namespaced claims such as
    ``https://example.com/user_id`` are top-level), never a path. The error
    never repeats the configured value.
    """
    if (
        not isinstance(name, str)
        or not name.strip()
        or name != name.strip()
        or not name.isprintable()
    ):
        raise ValueError(render_auth_message(AuthMessage.PRINCIPAL_CLAIM_INVALID))
    if name in RESERVED_PRINCIPAL_CLAIMS:
        raise ValueError(render_auth_message(AuthMessage.PRINCIPAL_CLAIM_RESERVED))
    return name


def encode_principal(issuer: str, claim_name: str, value: str) -> str:
    """The SDK subject for one principal: canonical JSON, not concatenation.

    ``json.dumps`` of a list of strings, with fixed separators and ASCII
    escaping, is injective over strings a JSON decoder can produce (every
    value in a verified token is one): distinct ``(issuer, claim, value)``
    triples always encode differently, whatever characters (quotes, commas,
    separators, lone surrogates, non-ASCII) the value holds. It is not
    injective over every Python string: a high surrogate followed by a low
    one encodes like the astral character they pair to, but no JSON decoder
    yields that pair as two code points.
    """
    return json.dumps(
        [issuer, claim_name, value], ensure_ascii=True, separators=(",", ":")
    )


def principal_from_claims(
    claims: ResourceServerTokenClaims, *, claim_name: str
) -> AuthenticatedUser:
    """The SDK user for a token ``validate_resource_server_token`` verified.

    Raises ``ResourceServerAuthError("invalid_token", ...)`` with a fixed,
    value-free message when the selected claim is absent, not a string, or
    empty/whitespace-only. Anything other than verified claims is refused the
    same way: this is the one door from a bearer token to a session owner.
    """
    if (
        not isinstance(claims, ResourceServerTokenClaims)
        or not isinstance(claims.issuer, str)
        or not claims.issuer
    ):
        raise ResourceServerAuthError("invalid_token", AuthMessage.INVALID_TOKEN)
    if claim_name not in claims.claims:
        raise ResourceServerAuthError(
            "invalid_token", AuthMessage.PRINCIPAL_CLAIM_MISSING
        )
    value = claims.claims[claim_name]
    if not isinstance(value, str):
        raise ResourceServerAuthError(
            "invalid_token", AuthMessage.PRINCIPAL_CLAIM_NOT_STRING
        )
    if not value.strip():
        raise ResourceServerAuthError(
            "invalid_token", AuthMessage.PRINCIPAL_CLAIM_BLANK
        )
    access_token = AccessToken(
        token=VERIFIED_TOKEN_PLACEHOLDER,
        client_id=GATEWAY_CLIENT_ID,
        scopes=list(claims.scopes),
        subject=encode_principal(claims.issuer, claim_name, value),
        claims={"iss": claims.issuer},
    )
    return AuthenticatedUser(access_token)


#: Where a verified request carries its principal for the gateway's own use:
#: the encoded ``[issuer, claim name, value]`` subject, never the bearer or
#: the SDK user object (v14 MODERN M1c-1b per-caller partitions).
PRINCIPAL_SCOPE_KEY = "pmcp.principal"

#: The authentication mode a request passed (``resource-server``,
#: ``shared-secret`` or ``none``), recorded by the transport once it is
#: admitted: a fixed word, never a credential.
AUTH_MODE_SCOPE_KEY = "pmcp.auth_mode"


def attach_principal(scope: MutableMapping[str, Any], user: AuthenticatedUser) -> None:
    """Put ``user`` where the SDK session manager reads it: ``scope["user"]``,
    with its scopes as Starlette ``AuthCredentials`` in ``scope["auth"]``;
    and its encoded subject alone under :data:`PRINCIPAL_SCOPE_KEY`."""
    scope["user"] = user
    scope["auth"] = AuthCredentials(list(user.scopes))
    scope[PRINCIPAL_SCOPE_KEY] = user.access_token.subject
