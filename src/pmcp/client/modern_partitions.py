"""Per-caller partitions of the modern peer's catalog (v14 MODERN M1c-1b).

The modern peer's descriptors, catalog and schemas are cached per verified
caller, never shared between callers. A partition belongs to one principal
and one generation -- the effective definition, its revision and the policy
digest -- so a change to any of them makes the partition stale; a stale
partition is refetched on its next access (never on a timer) and served only
when the refetch succeeds.

The principal is taken only from what the gateway verified:

* over stdio there is one caller, the process owner (:data:`OWNER`);
* over HTTP in resource-server mode it is the subject the transport recorded
  under ``scope["pmcp.principal"]`` when it bound a verified token -- the
  canonical
  ``[issuer, claim name, original value]`` encoding of
  ``pmcp.transport.principal``, which distinguishes every triple exactly (no
  normalisation, no case folding);
* a shared-secret request, or an unauthenticated request to a gateway bound
  to a literal loopback address, has no verified caller and gets a fresh
  partition of its own that dies with the request (:class:`RequestLocal`);
* anything else is :class:`Unauthenticated` and refused the modern route.

Nothing else -- Host, Origin, forwarded or peer addresses, requestor context,
``clientInfo`` -- takes part, so none of it can select another caller's
partition.
"""

from __future__ import annotations

import contextvars
import itertools
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from pmcp.transport.principal import AUTH_MODE_SCOPE_KEY, PRINCIPAL_SCOPE_KEY

#: The one caller of a gateway serving stdio.
OWNER = "local-owner"

_REQUEST_IDS = itertools.count(1)


@dataclass(frozen=True)
class RequestLocal:
    """A request with no verified caller: its partition is its own and is
    dropped when the request ends."""

    serial: int


@dataclass(frozen=True)
class Unauthenticated:
    """An HTTP request with no verified caller and no request-local
    standing: the modern route is refused to it before any fetch, and the
    peer is never contacted on its behalf."""


Principal = str | RequestLocal | Unauthenticated

_PRINCIPAL: contextvars.ContextVar[Principal] = contextvars.ContextVar(
    "pmcp_modern_principal", default=OWNER
)


_HTTP_REQUEST: contextvars.ContextVar[
    tuple[MutableMapping[str, Any], Principal] | None
] = contextvars.ContextVar("pmcp_modern_http_request", default=None)


@contextmanager
def bound_http_request(
    scope: MutableMapping[str, Any], principal: Principal
) -> Iterator[None]:
    """A trusted request scope identity, never a caller-supplied partition key."""
    token = _HTTP_REQUEST.set((scope, principal))
    try:
        with bound_principal(principal), request_scope():
            yield
    finally:
        _HTTP_REQUEST.reset(token)


def current_principal() -> Principal:
    """The caller whose partition this context may use."""
    return _PRINCIPAL.get()


def principal_of(ctx: Any, *, loopback_none: bool = False) -> Principal:
    """The verified caller of one request context -- an allow-list.

    ``ctx.request`` is ``None`` over stdio: the process owner. Over HTTP the
    transport records its auth mode under ``scope["pmcp.auth_mode"]``:

    * ``resource-server`` with a verified ``pmcp.principal``: that caller;
    * ``shared-secret``: a request of its own;
    * ``none``, when the gateway is bound to a literal loopback address
      (``loopback_none``): a request of its own.

    Anything else -- no or an unknown auth mode, ``resource-server`` without
    a verified subject, ``none`` on any other bind -- is
    :class:`Unauthenticated`, which the modern route refuses before any
    fetch. A new entry path that forgets to record its mode fails closed."""
    request = getattr(ctx, "request", None)
    if request is None:
        return OWNER
    scope = getattr(request, "scope", None)
    if not isinstance(scope, dict):
        return Unauthenticated()
    bound = _HTTP_REQUEST.get()
    if bound is not None and bound[0] is scope:
        return bound[1]
    mode = scope.get(AUTH_MODE_SCOPE_KEY)
    if mode == "resource-server":
        subject = scope.get(PRINCIPAL_SCOPE_KEY)
        if isinstance(subject, str) and subject:
            return "verified:" + subject
        return Unauthenticated()
    if mode == "shared-secret" or (mode == "none" and loopback_none):
        return new_request_local()
    return Unauthenticated()


def new_request_local() -> RequestLocal:
    """A principal of one request's own (no verified caller)."""
    return RequestLocal(next(_REQUEST_IDS))


@contextmanager
def bound_principal(principal: Principal) -> Iterator[Principal]:
    """Bind ``principal`` for the duration of one request."""
    token = _PRINCIPAL.set(principal)
    try:
        yield principal
    finally:
        _PRINCIPAL.reset(token)


#: The partitions this request fetched, by principal: used for the whole
#: request whatever the peer's freshness, and never kept past it.
_PINS: contextvars.ContextVar[dict[Principal, Any] | None] = contextvars.ContextVar(
    "pmcp_modern_pins", default=None
)


@contextmanager
def request_scope() -> Iterator[None]:
    """One request's pin scope (reused when one is already open)."""
    if _PINS.get() is not None:
        yield
        return
    token = _PINS.set({})
    try:
        yield
    finally:
        _PINS.reset(token)


def pin_partition(principal: Principal, partition: Any) -> None:
    """Pin ``partition`` for the rest of the current request, if any."""
    pins = _PINS.get()
    if pins is not None:
        pins[principal] = partition


def pinned_partition(principal: Principal) -> Any:
    """The partition the current request fetched for ``principal``."""
    pins = _PINS.get()
    return None if pins is None else pins.get(principal)
