"""Per-caller partitions of the modern peer's catalog (v14 MODERN M1c-1b).

The modern peer's descriptors, catalog and schemas are cached per verified
caller, never shared between callers. A partition belongs to one principal
and one generation -- the effective definition, its revision and the policy
digest -- so a change to any of them makes the partition stale; a stale
partition is refetched on its next access (never on a timer) and served only
when the refetch succeeds.

The principal is taken only from what the gateway verified:

* over stdio there is one caller, the process owner (:data:`OWNER`);
* over HTTP in resource-server mode it is the SDK subject pmcp attached to
  ``scope["user"]`` from a verified token -- the canonical
  ``[issuer, claim name, original value]`` encoding of
  ``pmcp.transport.principal``, which distinguishes every triple exactly (no
  normalisation, no case folding);
* any other HTTP request (shared secret, unauthenticated loopback) has no
  verified caller and gets a fresh partition of its own that dies with the
  request (:class:`RequestLocal`).

Nothing else -- Host, Origin, forwarded or peer addresses, requestor context,
``clientInfo`` -- takes part, so none of it can select another caller's
partition.
"""

from __future__ import annotations

import contextvars
import itertools
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

#: The one caller of a gateway serving stdio.
OWNER = "local-owner"

_REQUEST_IDS = itertools.count(1)


@dataclass(frozen=True)
class RequestLocal:
    """A request with no verified caller: its partition is its own and is
    dropped when the request ends."""

    serial: int


Principal = str | RequestLocal

_PRINCIPAL: contextvars.ContextVar[Principal] = contextvars.ContextVar(
    "pmcp_modern_principal", default=OWNER
)


def current_principal() -> Principal:
    """The caller whose partition this context may use."""
    return _PRINCIPAL.get()


def principal_of(ctx: Any) -> Principal:
    """The verified caller of one request context.

    ``ctx.request`` is ``None`` over stdio: the process owner. Over HTTP only
    a user pmcp attached from a verified token counts; everything else is a
    request of its own."""
    request = getattr(ctx, "request", None)
    if request is None:
        return OWNER
    scope = getattr(request, "scope", None)
    user = scope.get("user") if isinstance(scope, dict) else None
    subject = _verified_subject(user)
    if subject is not None:
        return subject
    return RequestLocal(next(_REQUEST_IDS))


def _verified_subject(user: Any) -> str | None:
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    from pmcp.transport.principal import GATEWAY_CLIENT_ID

    if not isinstance(user, AuthenticatedUser):
        return None
    token = user.access_token
    if token.client_id != GATEWAY_CLIENT_ID or not isinstance(token.subject, str):
        return None
    return "verified:" + token.subject


@contextmanager
def bound_principal(principal: Principal) -> Iterator[Principal]:
    """Bind ``principal`` for the duration of one request."""
    token = _PRINCIPAL.set(principal)
    try:
        yield principal
    finally:
        _PRINCIPAL.reset(token)
