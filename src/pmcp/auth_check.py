"""Provider credential checks (Consiliency/pmcp#487 P3, plan 3.8).

A server pmcp ships may declare an ``auth_check``: one HTTPS GET to a host and
path pinned in pmcp's own ``manifest.yaml``, with the credential in a header.
pmcp makes it in the background after the server was spawned, with exactly the
value that child was given. The provider's documented authentication-failure
status -- and nothing else -- sets ``credential_rejected``.

* **Who may declare one.** Only pmcp's shipped manifest. A declaration from an
  overlay, a ``.mcp.json``, a discovered server or a tool argument is refused
  with :data:`AUTH_CHECK_NOT_ALLOWED_HERE`: it would choose where a credential
  is sent.
* **The request.** A direct TLS connection: no HTTP client library, so no
  proxy, ``.netrc``, redirect or environment setting can steer it, and no
  library logs its headers. Certificate and host name are verified against
  ``certifi``'s roots; ``SSL_CERT_FILE``, ``SSL_CERT_DIR`` and
  ``SSLKEYLOGFILE`` are not consulted. At most :data:`TIMEOUT_SECONDS` in all
  and :data:`RESPONSE_CAP_BYTES` read; only the status line is parsed.
* **The state.** :class:`CredentialStates` binds every answer to the credential
  generation it was asked for: a late answer for an older spawn or an older
  value changes nothing.

Nothing here logs, renders or returns a credential, a header or a response.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import itertools
import os
import re
import ssl
import socket
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from pmcp.waits import bounded_wait

if TYPE_CHECKING:
    from pmcp.types import ResolvedServerConfig

#: An ``auth_check`` declared anywhere but pmcp's shipped manifest.
AUTH_CHECK_NOT_ALLOWED_HERE = "auth_check_not_allowed_here"
#: A shipped declaration outside the supported form (a packaging error).
AUTH_CHECK_INVALID = "auth_check_invalid"

#: The whole check: name lookup, connect, TLS, request and response.
TIMEOUT_SECONDS = 5.0
#: At most this much of the response is ever read.
RESPONSE_CAP_BYTES = 4096

#: ``accepted``: the provider authenticated the credential. ``rejected``: it
#: answered its documented authentication failure. ``None``: anything else --
#: a timeout, a network or TLS failure, 3xx, 403, 429, 5xx -- which changes
#: nothing.
Outcome = Literal["accepted", "rejected"]

#: The only status that counts as a successful check.
_ACCEPTED_STATUS = 200
#: The statuses a provider may document as "this credential is not valid".
_REJECTABLE_STATUSES = frozenset({401, 403})

_HOST = re.compile(
    r"(?=.{4,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)
_PATH = re.compile(r"(?:/[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)+")
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
#: What a credential may be to go into a header: visible ASCII, so it can
#: never end the header line or the request.
_HEADER_VALUE = re.compile(r"[\x21-\x7e]{1,4096}")
_STATUS_LINE = re.compile(rb"HTTP/1\.[01] ([0-9]{3})(?: [^\r\n]*)?\r\n")

#: The spellings of the declaration's key, in any file or argument.
DECLARATION_KEYS = ("auth_check", "authCheck")


class AuthCheckRefusedError(Exception):
    """An ``auth_check`` declaration pmcp does not honour. Value-free."""

    def __init__(self, reason: str) -> None:
        self.reason = (
            reason
            if reason in (AUTH_CHECK_NOT_ALLOWED_HERE, AUTH_CHECK_INVALID)
            else AUTH_CHECK_INVALID
        )
        super().__init__(f"auth_check refused ({self.reason})")


@dataclass(frozen=True)
class AuthCheck:
    """One pinned provider check, from pmcp's shipped manifest."""

    host: str
    path: str
    #: The child's environment variable that holds the credential.
    env_var: str
    header: str = "Authorization"
    scheme: str = "Bearer"
    rejected_status: int = 401


@dataclass(frozen=True)
class SpawnEvidence:
    """What an installed process was really started with, for its adoption.

    ``values``: for every variable a shipped check names, the value in that
    child's environment, ``None`` when it was not there. A variable that is
    not listed is unknown. ``config``: what the environment was built from,
    with its references as they are written. Held in memory until the handoff,
    never rendered.
    """

    values: Mapping[str, str | None] = field(repr=False)
    credential: SpawnCredential | None = field(default=None, repr=False)
    config: ResolvedServerConfig | None = field(default=None, repr=False)


@dataclass(frozen=True)
class SpawnCredential:
    """The exact value one spawned child was given, and the check for it."""

    check: AuthCheck
    value: str = field(repr=False)


def declares_auth_check(entry: object) -> bool:
    """Does this untrusted mapping declare an ``auth_check``?"""
    return isinstance(entry, Mapping) and any(
        entry.get(key) is not None for key in DECLARATION_KEYS
    )


def parse_auth_check(declared: object, env_var: object, *, origin: str) -> AuthCheck:
    """The declaration of an entry from ``origin``, or a typed refusal.

    THE gate: ``origin`` must be ``shipped_manifest``, whatever the
    declaration says.
    """
    if origin != "shipped_manifest":
        raise AuthCheckRefusedError(AUTH_CHECK_NOT_ALLOWED_HERE)
    known = {"host", "path", "header", "scheme", "rejected_status"}
    if not isinstance(declared, Mapping) or not set(declared) <= known:
        raise AuthCheckRefusedError(AUTH_CHECK_INVALID)
    host = declared.get("host")
    path = declared.get("path")
    header = declared.get("header", "Authorization")
    scheme = declared.get("scheme", "Bearer")
    status = declared.get("rejected_status", 401)
    texts: list[tuple[re.Pattern[str], object]] = [
        (_HOST, host),
        (_PATH, path),
        (_TOKEN, header),
        (_TOKEN, scheme),
        (_ENV_NAME, env_var),
    ]
    if any(not isinstance(v, str) or not p.fullmatch(v) for p, v in texts):
        raise AuthCheckRefusedError(AUTH_CHECK_INVALID)
    if type(status) is not int or status not in _REJECTABLE_STATUSES:
        raise AuthCheckRefusedError(AUTH_CHECK_INVALID)
    return AuthCheck(
        host=str(host),
        path=str(path),
        env_var=str(env_var),
        header=str(header),
        scheme=str(scheme),
        rejected_status=status,
    )


def trusted_auth_check(server: Any) -> AuthCheck | None:
    """``server``'s check if pmcp's shipped manifest declared it, else ``None``.

    Raises :class:`AuthCheckRefusedError` for an entry of any other origin
    that carries one (a discovered server, an overlay), so no path can hand a
    check to a spawn by building a ``ServerConfig`` itself.
    """
    check = getattr(server, "auth_check", None)
    if check is None:
        return None
    if (
        not isinstance(check, AuthCheck)
        or getattr(server, "entry_origin", None) != "shipped_manifest"
    ):
        raise AuthCheckRefusedError(AUTH_CHECK_NOT_ALLOWED_HERE)
    return check


def spawn_credential(
    check: AuthCheck | None, child_env: Mapping[str, str]
) -> SpawnCredential | None:
    """The credential ``child_env`` -- the environment a child was started
    with -- carries for ``check``; ``None`` when there is nothing to check.

    A value that cannot be a header value (a control character, a space, a
    newline, too long) is never sent.

    Deliberately NOT registered for exact-value redaction: a plain credential
    may be any text -- one a repository file supplies, even a word pmcp or
    another server prints -- and the registry rewrites every server's output.
    Nothing in this module renders the value; a resolved ``op://`` value was
    registered when it was resolved.
    """
    if check is None:
        return None
    value = child_env.get(check.env_var)
    if not isinstance(value, str) or not _HEADER_VALUE.fullmatch(value):
        return None
    return SpawnCredential(check, value)


# --------------------------------------------------------------------------- #
# The request
# --------------------------------------------------------------------------- #

#: Test seams, never set in production. ``transport``: an async callable that
#: replaces the whole request; ``resolve``: the name lookup; ``port`` and
#: ``cafile``: a local HTTPS endpoint.
_test_overrides: dict[str, Any] = {}

_T = TypeVar("_T")

#: Live preparation threads in this process, at most. A stalled name lookup
#: cannot be interrupted, so its thread holds a slot until it really exits;
#: with none free a check gives no answer. Nothing queues.
MAX_WORKERS = 4
_workers = threading.BoundedSemaphore(MAX_WORKERS)


async def _off_loop(work: Callable[[], _T]) -> _T:
    """Run blocking ``work`` in a daemon thread.

    Not ``asyncio.to_thread``: a name lookup cannot be interrupted, and the
    loop's default executor is joined at shutdown. Raises :class:`OSError`
    when :data:`MAX_WORKERS` threads are already alive.
    """
    slots = _workers
    if not slots.acquire(blocking=False):
        raise OSError("auth_check")
    loop = asyncio.get_running_loop()
    done: asyncio.Future[_T] = loop.create_future()

    def settle(result: _T | None, failed: bool) -> None:
        if done.done():
            return
        if failed:
            done.set_exception(OSError("auth_check"))
        else:
            done.set_result(result)  # type: ignore[arg-type]

    def run() -> None:
        result: _T | None = None
        failed = False
        try:
            result = work()
        except Exception:  # noqa: BLE001 - value-free: only "it failed" leaves
            failed = True
        finally:
            slots.release()
        with contextlib.suppress(RuntimeError):  # the loop has closed
            loop.call_soon_threadsafe(settle, result, failed)

    try:
        threading.Thread(target=run, name="pmcp-auth-check", daemon=True).start()
    except RuntimeError:  # no thread could be started
        slots.release()
        raise OSError("auth_check") from None
    return await done


def _tls_context() -> ssl.SSLContext:
    """Verified TLS that the environment cannot redirect or weaken.

    Not ``ssl.create_default_context``: it writes session keys to
    ``SSLKEYLOGFILE`` and reads ``SSL_CERT_FILE``/``SSL_CERT_DIR``.
    """
    import certifi

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(
        cafile=_test_overrides.get("cafile") or certifi.where()
    )
    return context


def _resolve(host: str) -> list[str]:
    override = _test_overrides.get("resolve")
    if override is not None:
        return list(override(host))
    found = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    # IPv4 first: a host with a broken IPv6 route must not spend the budget.
    found.sort(key=lambda item: item[0] != socket.AF_INET)
    return list(dict.fromkeys(str(item[4][0]) for item in found))[:4]


def _prepare(host: str) -> tuple[ssl.SSLContext, list[str]]:
    return _tls_context(), _resolve(host)


def _request_bytes(credential: SpawnCredential) -> bytes:
    check = credential.check
    return (
        f"GET {check.path} HTTP/1.1\r\n"
        f"Host: {check.host}\r\n"
        f"{check.header}: {check.scheme} {credential.value}\r\n"
        "Accept: */*\r\n"
        "Accept-Encoding: identity\r\n"
        "User-Agent: pmcp-auth-check\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode("ascii")


_Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


async def _open(address: str, host: str, context: ssl.SSLContext) -> _Streams | None:
    try:
        return await asyncio.open_connection(
            address,
            _test_overrides.get("port", 443),
            ssl=context,
            server_hostname=host,
            ssl_handshake_timeout=TIMEOUT_SECONDS,
            limit=RESPONSE_CAP_BYTES,
        )
    except Exception:  # noqa: BLE001 - no connection, whatever the cause
        return None


def _discard(connecting: asyncio.Task[_Streams | None]) -> None:
    """Cancel a connection attempt; close it if it completes anyway."""

    def close(done: asyncio.Task[_Streams | None]) -> None:
        streams = None if done.cancelled() else done.result()
        if streams is not None:
            streams[1].transport.abort()

    connecting.cancel()
    connecting.add_done_callback(close)


async def _connect(
    address: str, host: str, context: ssl.SSLContext, timeout: float
) -> _Streams | None:
    """A connection whose certificate is verified for ``host``, or ``None``."""
    connecting = asyncio.ensure_future(_open(address, host, context))
    try:
        await asyncio.wait({connecting}, timeout=timeout)
    except asyncio.CancelledError:
        _discard(connecting)
        raise
    if not connecting.done():
        _discard(connecting)
        return None
    return None if connecting.cancelled() else connecting.result()


async def _exchange(
    credential: SpawnCredential, context: ssl.SSLContext, addresses: Sequence[str]
) -> int | None:
    """The response's status, or ``None``. Nothing is resent or followed."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TIMEOUT_SECONDS
    streams: _Streams | None = None
    for index, address in enumerate(addresses):
        share = (deadline - loop.time()) / (len(addresses) - index)
        if share <= 0:
            return None
        streams = await _connect(address, credential.check.host, context, share)
        if streams is not None:
            break
    if streams is None:
        return None
    reader, writer = streams
    try:
        writer.write(_request_bytes(credential))
        await writer.drain()
        received = b""
        while b"\r\n" not in received and len(received) < RESPONSE_CAP_BYTES:
            chunk = await reader.read(RESPONSE_CAP_BYTES - len(received))
            if not chunk:
                break
            received += chunk
        match = _STATUS_LINE.match(received)
        return int(match.group(1)) if match else None
    finally:
        # At once: no TLS close handshake with a peer that may never answer.
        writer.transport.abort()


async def _status(credential: SpawnCredential) -> int | None:
    transport = _test_overrides.get("transport")
    if transport is not None:
        return await transport(credential)  # type: ignore[no-any-return]
    context, addresses = await _off_loop(lambda: _prepare(credential.check.host))
    return await _exchange(credential, context, addresses)


async def run_auth_check(credential: SpawnCredential) -> Outcome | None:
    """Ask the provider about ``credential``. Never raises but for cancellation."""
    try:
        status = await bounded_wait(_status(credential), TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 - every failure is "no answer"; never rendered
        return None
    if status == _ACCEPTED_STATUS:
        return "accepted"
    if status == credential.check.rejected_status:
        return "rejected"
    return None


# --------------------------------------------------------------------------- #
# The state
# --------------------------------------------------------------------------- #


@dataclass
class _Record:
    env_var: str
    digest: bytes = field(repr=False)
    generation: int = 0
    #: Counts spawns: an answer counts only for the latest one.
    spawn: int = 0
    rejected: bool = False


@dataclass(frozen=True)
class CheckTicket:
    """Which spawn, of which credential generation, an answer is for."""

    name: str
    generation: int
    spawn: int


class CredentialStates:
    """Which servers' current credential the provider rejected (plan 3.8).

    Per server name: a *generation*, new whenever a spawn gives the child a
    different value, and the rejection of that generation. Values are held
    only as a digest keyed with a random per-process key.
    """

    def __init__(self) -> None:
        self._key = os.urandom(32)
        self._records: dict[str, _Record] = {}
        # Never reused, so a ticket outlives no record: one taken before a
        # ``forget`` can never match a record made after it.
        self._spawns = itertools.count(1)

    def _digest(self, value: str | None) -> bytes:
        text = b"" if value is None else b"=" + value.encode("utf-8", "surrogatepass")
        return hmac.new(self._key, text, hashlib.sha256).digest()

    def spawned(
        self,
        name: str,
        child_env: Mapping[str, str | None],
        credential: SpawnCredential | None,
        *,
        complete: bool = True,
    ) -> CheckTicket | None:
        """Record a spawn of ``name`` with ``child_env``.

        ``complete``: ``child_env`` is the whole environment, so a variable
        that is not in it was absent. Otherwise such a variable is UNKNOWN,
        which is no evidence of a change: the generation and its rejection
        stay.

        A value different from the previous spawn's starts a new generation,
        which clears the rejection; the same value keeps it. Every earlier
        ticket for ``name`` stops counting.
        """
        record = self._records.get(name)
        if credential is None and record is None:
            return None
        if credential is not None:
            env_var = credential.check.env_var
        else:
            assert record is not None
            env_var = record.env_var
        if record is not None and not complete and env_var not in child_env:
            record.spawn = next(self._spawns)
            return None
        digest = self._digest(child_env.get(env_var))
        if record is None:
            record = self._records[name] = _Record(env_var, digest)
        elif record.env_var != env_var or not hmac.compare_digest(
            record.digest, digest
        ):
            record.env_var = env_var
            record.digest = digest
            record.generation += 1
            record.rejected = False
        record.spawn = next(self._spawns)
        if credential is None:
            return None
        return CheckTicket(name, record.generation, record.spawn)

    def answer(self, ticket: CheckTicket, outcome: Outcome | None) -> bool:
        """Apply a check's outcome; whether it counted.

        ``None`` changes nothing, and neither does an answer for an older
        spawn or an older generation.
        """
        record = self._records.get(ticket.name)
        if (
            outcome is None
            or record is None
            or record.generation != ticket.generation
            or record.spawn != ticket.spawn
        ):
            return False
        record.rejected = outcome == "rejected"
        return True

    def forget(self, name: str) -> None:
        """Drop everything about ``name``: its credential is gone."""
        self._records.pop(name, None)

    def names(self) -> list[str]:
        return list(self._records)

    def rejected(self, name: str) -> bool:
        record = self._records.get(name)
        return record is not None and record.rejected
