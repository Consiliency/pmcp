"""The numbers callers know pending requests by (Consiliency/pmcp#328)."""

from __future__ import annotations

import itertools

_HANDLES = itertools.count(1)


def next_request_handle() -> int:
    """A handle for one pending request, for ``gateway.list_pending`` and
    ``gateway.cancel``.

    It is not the id the request has on the wire, and says nothing about it: a
    caller who knew that id could answer the request through a server that
    prints what it receives. One count for the whole process, so a handle never
    names another connection's request later.
    """
    return next(_HANDLES)
