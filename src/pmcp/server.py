"""MCP Gateway Server."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import logging
import math
import os
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from pathlib import Path
from collections.abc import Awaitable, AsyncIterator
from typing import Any, Literal

import jsonschema
from starlette.requests import Request
import pydantic
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler
from mcp.types import (
    BlobResourceContents,
    CallToolRequestParams,
    CallToolResult,
    ContentBlock,
    GetPromptRequestParams,
    GetPromptResult,
    ListPromptsResult,
    ListResourcesResult,
    ListToolsResult,
    PaginatedRequestParams,
    Prompt,
    PromptArgument,
    ReadResourceRequestParams,
    ReadResourceResult,
    Resource,
    TextContent,
    TextResourceContents,
    Tool,
)

from pmcp import __version__
from pmcp.argument_errors import (
    describe_model_error,
    describe_schema_error,
    exception_text,
    install_log_scrubber,
    safe_exc_info,
    safe_traceback_text,
)
from pmcp.env_store import (
    bind_project_root,
    credential_value,
    first_party_skills_setting,
    host_safe_tool_names_enabled,
)
from pmcp.secret_registry import (
    install_log_redaction,
    redact_registered,
    redact_registered_in,
)
from mcp.shared.exceptions import MCPError
from pmcp.client.manager import ClientManager, DownstreamError
from pmcp.client.modern_partitions import (
    OWNER,
    RequestLocal,
    Unauthenticated,
    bound_principal,
    bound_http_request,
    new_request_local,
    principal_of,
    request_scope,
)
from pmcp.client.modern_adapter import (
    ADAPTER_ERROR_CODE,
    ADAPTER_MESSAGE,
    DOWNSTREAM_PEER_ERROR_MESSAGE,
    AdapterRefused,
    ModernInternalError,
    ModernPeerError,
)
from pmcp.client.result_guard import UnsupportedResult
from pmcp.client.sse_limits import SseEventLimitExceeded
from pmcp.config.guidance import GuidanceConfig, load_guidance_config
from pmcp.config.loader import (
    build_startup_observation_snapshot,
    is_legacy_manifest_auto_start_enabled,
    log_startup_skips,
    load_configs,
    load_disabled_auto_start,
    load_enabled_auto_start,
    resolve_startup_configs,
    summarize_startup_resolution,
)
from pmcp.identity import (
    filter_self_references,
    acquire_singleton_lock,
    release_singleton_lock,
)
from pmcp.errors import ErrorCode, GatewayException, StdioLineLimitExceeded
from pmcp.key_preview import log_line, preview_in_use
from pmcp.manifest.loader import load_manifest
from pmcp.manifest.refresher import (
    DEFAULT_CACHE_DIR,
    get_cache_path,
    load_descriptions_cache,
    refresh_all,
)
from pmcp.policy.policy import PolicyManager
from pmcp.prompt_content import (
    PromptContentError,
    build_prompt_result,
    redact_prompt_result,
)
from pmcp.provision_gate import manifest_refusal
from pmcp.resource_routing import (
    GUIDANCE_RESOURCE_ID,
    GUIDANCE_RESOURCE_URI,
    QUALIFIED_RESOURCE_PREFIX,
    ResourceReadRefused,
    UnknownResource,
    content_resource_uri,
    decode_qualified_resource_uri,
    has_utf8_encoding,
    is_reserved_resource_uri,
    listed_resource_uris,
    redact_resource_result,
    resolve_resource_uri,
)
from pmcp.scoped_advisor_audit import (
    SCOPED_ADVISOR_AUDIT_CAPABILITY,
    ScopedAdvisorAudit,
    ScopedAdvisorAuditError,
)
from pmcp.skills.upstream import FirstPartyRoute, SkillsStatus
from pmcp.subscriptions import BusCatalogEventSink
from pmcp.servers_off import ServersOff, find_servers_off
from pmcp.summary import generate_capability_summary
from pmcp.sdk_rejections import (
    PMCP_HANDLER_MARK,
    PMCP_LOG_LEVEL_ATTRIBUTE,
    PMCP_REASON_ATTRIBUTE,
    PMCP_TRACEBACK_ATTRIBUTE,
)
from pmcp.tools.handlers import (
    GATEWAY_TOOL_INPUT_MODELS,
    GatewayTools,
    get_gateway_tool_definitions,
)
from pmcp.tools.names import (
    canonical_tool_name,
    host_safe_text,
    host_safe_tool,
    respell_result,
)
from pmcp.tools.schema import gate_error_for, validate_at_gate
from pmcp.types import (
    DescriptionsCache,
    GatewayDiagnosticsInfo,
    InvokeInput,
    ResourceInfo,
    ServerStatusEnum,
)
from pmcp.waits import bounded_wait

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, *, minimum: int) -> int:
    """Read a positive int from the environment, clamped to ``minimum``.

    Small local copy of `transport/http.py`'s `_env_int` (SL-4's file, not
    imported from here to avoid a cross-lane import during P3B's parallel
    execution) -- same behaviour: an absent or unparsable value falls back
    to `default`, a parsable one is floored at `minimum`.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _literal_loopback_bind(host: str) -> bool:
    """Is ``host`` a literal loopback address (127.0.0.0/8 or ``::1``)?

    The HTTP gateway serves unauthenticated requests the modern peer only
    when bound to such an address. Names -- ``localhost``, ``*.localhost`` --
    are never trusted (they are loopback only if the resolver agrees), and an
    IPv4-mapped IPv6 address is refused rather than classified per Python
    version: both fail closed."""
    try:
        address = ipaddress.ip_address(host.strip().removeprefix("[").removesuffix("]"))
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and (
        address.ipv4_mapped is not None or address.scope_id
    ):
        return False
    return address.is_loopback


def _names_this_computer(host: str) -> bool:
    """Does a gateway bound to ``host`` listen on this computer only?

    A literal loopback address, or ``localhost`` -- which only decides whether
    the start warns, so the name is enough here.
    """
    return _literal_loopback_bind(host) or host.strip().lower() == "localhost"


def _manifest_for(project_root: Path | None) -> Any:
    """``load_manifest`` for ``project_root``; ``None`` is the served project.

    The project overlay follows the same root as the credentials
    (Consiliency/pmcp#372 round 12). With no project the call stays
    ``load_manifest()``, which reads the served project's overlay.
    """
    if project_root is None:
        return load_manifest()
    return load_manifest(project_root=project_root)


def _listed_resource(resource: ResourceInfo, listed_uri: str) -> Resource:
    """One `resources/list` entry: the catalog entry under its listed URI.

    Title, declared size, MIME type and the safe `_meta` entries are carried
    as the server gave them (nothing is invented when absent). Icons and
    annotations are downstream data of a fixed shape: one the protocol model
    rejects is left out rather than failing the whole listing.
    """
    raw_meta = (resource.raw_metadata or {}).get("_meta")
    fields: dict[str, Any] = {
        "uri": listed_uri,
        "name": resource.name or resource.uri,
        "title": resource.title,
        "description": resource.description,
        "mime_type": resource.mime_type,
        "size": resource.size,
        "_meta": raw_meta if isinstance(raw_meta, dict) and raw_meta else None,
    }
    for optional in (
        {"icons": resource.icons, "annotations": resource.annotations},
        {"icons": resource.icons},
        {"annotations": resource.annotations},
    ):
        try:
            return Resource(**fields, **optional)
        except pydantic.ValidationError:
            continue
    return Resource(**fields)


def _spell_non_finite(value: Any) -> Any:
    """A copy of ``value`` with every non-finite number spelled as a string.
    One frame per level, no more than ``json`` itself uses to write it."""
    if isinstance(value, float) and not math.isfinite(value):
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        members = {}
        for key, item in value.items():
            members[_spell_non_finite(key)] = _spell_non_finite(item)
        return members
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            items.append(_spell_non_finite(item))
        return items
    return value


def _with_json_numbers(value: Any) -> Any:
    """``value``, holding only numbers JSON can write (Consiliency/pmcp#335).

    JSON has no NaN and no infinity, but Python's parser reads them (and
    ``1e400``, as an infinity) off a downstream's wire, and its encoder writes
    them back as bare words a strict client cannot parse. Each becomes the
    string ``"NaN"``, ``"Infinity"`` or ``"-Infinity"``, the spelling ProtoJSON
    uses. A ``null`` would lose which of the three it was and read as a value
    the downstream left empty; refusing would lose the whole result.

    Anything ``json`` can already write is returned as the same object, so a
    valid result is never copied or changed. A value it cannot write for
    another reason is returned too, for the caller's own dump to refuse.
    """
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        pass
    except (TypeError, RecursionError):
        return value
    else:
        return value
    return _spell_non_finite(value)


class _RequestRefused(ValueError):
    """A resource read or prompt get this module refuses. Its text is
    pmcp's, written for the caller; it may name the URI or prompt the caller
    asked for."""


class _GatewayFault(ValueError):
    """A request pmcp should have served and could not. Fixed text."""


#: The exceptions whose own text pmcp has reviewed for callers: fixed text or
#: a fixed reason, and `DownstreamError`, whose text is the downstream's own
#: message once `pmcp.client.manager._downstream_error` has withheld the SDK's.
#: Matched by exact class: a subclass's text is not one pmcp reviewed.
_REVIEWED_REASONS: tuple[type[Exception], ...] = (
    _RequestRefused,
    _GatewayFault,
    DownstreamError,
    ResourceReadRefused,
    ScopedAdvisorAuditError,
    SseEventLimitExceeded,
    StdioLineLimitExceeded,
    UnknownResource,
    UnsupportedResult,
)

#: Those of them that are failures, not refusals, and the level each is logged
#: at (`PMCP_LOG_LEVEL_ATTRIBUTE`): pmcp's own, and a downstream's.
_FAILURE_LEVELS: dict[type[Exception], int] = {
    _GatewayFault: logging.ERROR,
    ScopedAdvisorAuditError: logging.ERROR,
    SseEventLimitExceeded: logging.WARNING,
    StdioLineLimitExceeded: logging.WARNING,
}


def _is_manager_failure(
    kind: type[Exception],
    text: str,
    server_name: str,
    method: str,
    prompt_id: str | None,
) -> bool:
    """Whether an exception of class ``kind`` and text ``text`` is one of the
    failures `ClientManager` reports as a builtin exception for a request to
    ``server_name``: the exact class and the whole text, whose only parts are
    the server's name, the method, a status word and the prompt the caller
    named. A builtin exception raised by anything else (an
    `OSError` naming a path, say) is not one."""
    if kind is ValueError:
        return prompt_id is not None and text == f"Unknown prompt: {prompt_id}"
    if kind is ConnectionError:
        return text == f"Server {server_name} disconnected"
    if kind is TimeoutError:
        return text == f"Request {method} timed out"
    if kind is RuntimeError:
        return text in {
            "Process not running",
            "Remote stream not connected",
            f"Server {server_name} is not connected",
            *(f"Server {server_name} is {status.value}" for status in ServerStatusEnum),
        }
    return False


async def _proxied(
    work: Awaitable[Any], server_name: str, method: str, prompt_id: str | None = None
) -> Any:
    """Await a request to a downstream server. The manager's own failures are
    marked with their text, for `_described_errors`; every exception keeps its
    class and is raised as it is."""
    try:
        return await work
    except Exception as error:
        # Matched as the manager wrote it, sent as `exception_text` renders it:
        # a name with a control character or a registered secret in it is
        # rewritten there, and would no longer match.
        if safe_exc_info(error) is not None:
            if _is_manager_failure(
                type(error), str(error), server_name, method, prompt_id
            ):
                setattr(error, PMCP_REASON_ATTRIBUTE, exception_text(error))
                if type(error) is not ValueError:  # not the unknown prompt
                    setattr(error, PMCP_LOG_LEVEL_ATTRIBUTE, logging.WARNING)
        raise


def _described_errors(handler: Any) -> Any:
    """Wrap a request handler so an exception it lets escape never carries a
    validation or parse error's text to the caller (Consiliency/pmcp#297,
    rev 10; codes kept in rev 11).

    The SDK maps an escaping exception to the wire
    (`mcp/shared/jsonrpc_dispatcher.py` `handler_exception_to_error_data`):
    an `MCPError` carries its own `ErrorData`; a bare pydantic
    `ValidationError` becomes `-32602 "Invalid request parameters"` with no
    text. Anything else depends on the SDK and the protocol era. On a
    handshake-era connection SDK 2.2 and 2.3 send `code=0, message=str(e)`,
    which is where a wrapper such as `ValueError(f"... {e}") from e` sends
    the value, and SDK 2.4 sends `-32603 "Internal server error"`. On the
    modern era every SDK sends the latter.

    So that a caller on SDK 2.4 still learns why pmcp refused, an exception
    whose text pmcp has reviewed (`_REVIEWED_REASONS`, `_proxied`, and the
    description below) carries it in `PMCP_REASON_ATTRIBUTE`. The mapping
    pmcp installs (`pmcp.sdk_rejections`) sends it on a handshake-era
    connection with code 0, on every SDK: what SDK 2.2 and 2.3 send anyway,
    but rendered by `exception_text` (registered secrets redacted, terminal
    control characters escaped).
    An exception that is not marked is unexpected, and is left to the SDK.
    The SDK logs an exception only when it maps it itself, so that mapping
    logs a marked one, at the level set here. A replacement is logged as an
    error, with the traceback of the exception it replaced.

    When the chain holds a validation or parse error, the replacement keeps
    the mapping's code and changes only the text:
    - an `MCPError` keeps its code, with the structural description as its
      message and no `data` (rev 23);
    - a bare `ValidationError` keeps `-32602`, now with the structural
      description;
    - anything else is a `ValueError` of its description (code 0).

    The replacement is raised outside the `except`, so it chains nothing.
    Every other exception passes with its class and text unchanged.
    """
    import functools
    import inspect

    from mcp.shared.exceptions import MCPError
    from mcp.types import INVALID_PARAMS
    from pydantic import ValidationError

    from pmcp.transport.lifetimes import within_request_lifetime

    if inspect.isasyncgenfunction(handler):
        return handler

    @functools.wraps(handler)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        # The verified caller of this request selects its own partition of
        # the modern peer's catalog (v14 MODERN M1c-1b); a request with no
        # verified caller gets one of its own, dropped when it ends.
        owner = getattr(handler, "__self__", None)
        manager = getattr(owner, "_client_manager", None)
        loopback = getattr(manager, "modern_loopback_unauthenticated", None)
        loopback_none = callable(loopback) and loopback() is True
        principal = (
            principal_of(args[0], loopback_none=loopback_none) if args else OWNER
        )
        if principal == OWNER and getattr(manager, "_modern_binding", None) != (
            "local_stdio"
        ):
            # The process owner exists only on the stdio binding; elsewhere a
            # request without a transport context has no standing at all.
            principal = Unauthenticated()
        try:
            with bound_principal(principal), request_scope():
                return await _described(*args, **kwargs)
        finally:
            drop = getattr(manager, "drop_modern_partition", None)
            if isinstance(principal, RequestLocal) and callable(drop):
                drop(principal)

    async def _described(*args: Any, **kwargs: Any) -> Any:
        replacement: Exception | None = None
        try:
            # Over HTTP the handler joins its request's lifetime: it marks
            # the request started and is cancelled at the request's absolute
            # cap (Consiliency/pmcp#491). On stdio this is a plain await.
            return await within_request_lifetime(handler(*args, **kwargs))
        except Exception as error:
            # pmcp's handler's own error: the SDK-side rewrite
            # (`pmcp.sdk_rejections`) passes it unchanged (rev 20).
            setattr(error, PMCP_HANDLER_MARK, True)
            if safe_exc_info(error) is not None:
                if type(error) in _REVIEWED_REASONS:
                    setattr(error, PMCP_REASON_ATTRIBUTE, exception_text(error))
                    level = _FAILURE_LEVELS.get(type(error), logging.INFO)
                    setattr(error, PMCP_LOG_LEVEL_ATTRIBUTE, level)
                raise
            described = exception_text(error)
            if isinstance(error, MCPError):
                # Keep the code. The message and `data` are the wrapper's own,
                # and an exception that chains a value-bearing error is never
                # rendered from them (rev 18's rule, applied to `MCPError` in
                # rev 23, round-21 claude N1): rev 12 kept them unless they
                # matched what was rejected, which a short or reformatted copy
                # passed.
                replacement = MCPError(error.code, described)
            elif isinstance(error, ValidationError):
                replacement = MCPError(INVALID_PARAMS, described)
            else:
                replacement = ValueError(described)
                setattr(replacement, PMCP_REASON_ATTRIBUTE, described)
                setattr(replacement, PMCP_LOG_LEVEL_ATTRIBUTE, logging.ERROR)
                frames = safe_traceback_text(error)
                setattr(replacement, PMCP_TRACEBACK_ATTRIBUTE, frames)
        setattr(replacement, PMCP_HANDLER_MARK, True)
        raise replacement

    return wrapper


#: The value-free internal error of the modern route.
INTERNAL_ERROR = -32603
INTERNAL_ERROR_MESSAGE = "Internal error"


class _ModernWireError(MCPError):
    """A modern-peer refusal or peer error answered as a JSON-RPC error by
    the modern gateway routes. Built only from fixed text, a fixed
    reason or the peer's integer code."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(code, message, data)
        # A PMCP-owned, value-free audit field. The audit never inspects the
        # SDK error envelope or retains its message/data.
        self.audit_denied = code == ADAPTER_ERROR_CODE and data == {
            "reason": "access_denied"
        }


async def _modern_wire(work: Awaitable[Any]) -> Any:
    """Await a resource read or prompt get, answering a modern-peer refusal
    as -31004 (header mismatch: -32020) with data.reason, and a relayable
    peer error under its own code, each with a fixed message (v14 MODERN
    M1b). Anything else is raised unchanged."""
    try:
        return await work
    except AdapterRefused as refused:
        reason = refused.reason
        code = refused.code
    except ModernPeerError as peer_error:
        code = peer_error.code
        raise _ModernWireError(code, DOWNSTREAM_PEER_ERROR_MESSAGE) from None
    except ModernInternalError:
        raise _ModernWireError(INTERNAL_ERROR, INTERNAL_ERROR_MESSAGE) from None
    raise _ModernWireError(code, ADAPTER_MESSAGE, {"reason": reason})


async def _ensure_modern(manager: Any, method: str) -> None:
    """Fetch (or refresh, when stale) the calling principal's partition of
    the modern catalog before a shared surface reads it -- only when the
    route, binding and server policy allow ``method``: a request those
    refuse sends nothing to the peer."""
    ensure = getattr(manager, "ensure_modern_partition", None)
    if callable(ensure):
        pending = ensure(method)
        # A stand-in manager answers something that is not awaitable.
        if inspect.isawaitable(pending):
            await pending


def _is_modern_target(manager: Any, target_id: str) -> bool:
    """Does ``target_id`` (``server::name``) belong to the opted-in entry?
    A manager without the modern adapter (or a stand-in) answers no."""
    is_modern = getattr(manager, "is_modern_tool", None)
    return callable(is_modern) and is_modern(target_id) is True


def _modern_stage(
    manager: ClientManager,
    target_id: str,
    *,
    allowed: bool,
    method: str,
    before_fetch: bool = False,
) -> None:
    """The modern stage-2 refusal of a resource read or prompt get whose
    target is the opted-in entry's: -31004 with data.reason, in the same
    order as gateway.invoke (route, policy, installed peer). A legacy target
    is left to its own checks."""
    if not _is_modern_target(manager, target_id):
        return
    reason = manager.modern_route_refusal(
        target_id, tool_allowed=allowed, method=method, before_fetch=before_fetch
    )
    if reason is not None:
        raise _ModernWireError(ADAPTER_ERROR_CODE, ADAPTER_MESSAGE, {"reason": reason})


class GatewayServer:
    """MCP Gateway Server."""

    #: Advertise ``gateway_invoke`` instead of ``gateway.invoke``. Read once, at
    #: construction: the tools and instructions a caller was given must not
    #: change under it.
    _host_safe_tool_names: bool = False

    def __init__(
        self,
        project_root: Path | None = None,
        custom_config_path: Path | None = None,
        policy_path: Path | None = None,
        cache_dir: Path | None = None,
        guidance_config_path: Path | None = None,
        host: str = "127.0.0.1",
        port: int = 3344,
        lock_dir: Path | str | None = None,
        audit_jsonl: Path | str | None = None,
        auth_token: str | None = None,
        max_concurrent_spawns: int = 8,
        rate_limit_rpm: int = 0,
        request_timeout: int = 60,
        auth_mode: Literal["none", "shared-secret", "resource-server"] | None = None,
        resource_server_issuer: str | None = None,
        resource_server_jwks_url: str | None = None,
        resource_server_audience: str | None = None,
        required_scopes: list[str] | None = None,
        allowed_origins: list[str] | None = None,
        principal_claim: str = "sub",
        protected_resource_metadata_url: str | None = None,
        authorization_server_issuers: list[str] | None = None,
    ) -> None:
        # Exact-value redaction of resolved secrets on every log record
        # (Consiliency/pmcp#487 plan 3.7); idempotent.
        install_log_redaction()
        # Idempotent; again here in case a record factory was replaced since
        # import (Consiliency/pmcp#297).
        install_log_scrubber()
        # The project this object serves, BOUND at construction: the explicit
        # root, else the served one, else the one discovered from the working
        # directory NOW. Everything it loads (configs, endpoints) and every
        # credential it looks up use this one root, so a later chdir cannot
        # pair this project's endpoint with another project's credential
        # (Consiliency/pmcp#372 round 16, board round 15 claude F001).
        self._project_root: Path = bind_project_root(project_root)
        self._custom_config_path = custom_config_path
        self._cache_dir = cache_dir or DEFAULT_CACHE_DIR
        self._descriptions_cache_path = get_cache_path(self._cache_dir)
        self._host = host
        self._port = port
        self._auth_token = auth_token
        self._max_concurrent_spawns = max_concurrent_spawns
        self._rate_limit_rpm = rate_limit_rpm
        self._request_timeout = request_timeout
        self._host_safe_tool_names = host_safe_tool_names_enabled()
        self._auth_mode = auth_mode
        self._resource_server_issuer = resource_server_issuer
        self._resource_server_jwks_url = resource_server_jwks_url
        self._resource_server_audience = resource_server_audience
        self._required_scopes = required_scopes
        self._allowed_origins = allowed_origins
        # Resource-server mode: the claim each HTTP session is bound to,
        # validated by `create_http_app` at startup (v14 C5).
        self._principal_claim = principal_claim
        # Authorization discovery (v14 C4): an explicit metadata URL (else
        # derived from the audience in resource-server mode) and the issuer
        # identities to advertise (else the validating issuer), both checked
        # by `create_http_app` at startup.
        self._protected_resource_metadata_url = protected_resource_metadata_url
        self._authorization_server_issuers = authorization_server_issuers
        # Lock directory - None means use global default (~/.pmcp)
        self._lock_dir: Path | None = Path(lock_dir) if lock_dir else None

        # Initialize policy manager
        self._policy_manager = PolicyManager(
            policy_path, project_root=self._project_root
        )
        self._scoped_advisor_audit: ScopedAdvisorAudit | None = None
        self._audit_jsonl = Path(audit_jsonl) if audit_jsonl is not None else None
        if audit_jsonl is not None:
            if not self._policy_manager.is_scoped_advisor_policy():
                raise ValueError(
                    "--audit-jsonl requires the exact explicit scoped-advisor policy"
                )

        # Initialize guidance config
        self._guidance_config: GuidanceConfig = load_guidance_config(
            guidance_config_path
        )
        logger.info(f"Guidance level: {self._guidance_config.level}")

        # IF-0-P3B-2: bus, sink, and listen handler are constructed here,
        # before ClientManager -- `_create_server` (which registers the
        # handler on `Server`) runs later, so a bus created there would be
        # invisible to a ClientManager already built.
        self._subscription_bus = InMemorySubscriptionBus()
        self._catalog_events = BusCatalogEventSink(self._subscription_bus)
        self._listen_handler = ListenHandler(
            self._subscription_bus,
            max_subscriptions=_env_int("PMCP_MAX_LISTEN_STREAMS", 64, minimum=1),
        )

        # Initialize client manager. catalog_events=self._catalog_events
        # completes IF-0-P3B-2: ClientManager's catalog mutators publish
        # through the same sink the listen handler's bus is wired to.
        self._client_manager = ClientManager(
            max_tools_per_server=self._policy_manager.get_max_tools_per_server(),
            max_concurrent_spawns=self._max_concurrent_spawns,
            project_root=self._project_root,
            catalog_events=self._catalog_events,
        )
        # The modern downstream peer honours the server-level policy at
        # install and at every dispatch, like a legacy server.
        self._client_manager.set_modern_server_policy(
            self._policy_manager.is_server_allowed
        )
        # A partition of the modern catalog built under another policy is
        # stale (v14 MODERN M1c-1b).
        self._client_manager.set_modern_policy_generation(
            lambda: self._policy_manager.policy_digest
        )

        # Initialize gateway tools handler
        self._gateway_tools = GatewayTools(
            client_manager=self._client_manager,
            policy_manager=self._policy_manager,
            project_root=self._project_root,
            custom_config_path=custom_config_path,
            guidance_config=self._guidance_config,
            descriptions_cache_path=self._descriptions_cache_path,
        )
        self._client_manager.set_start_check(self._gateway_tools.start_refusal)
        self._client_manager.set_result_guard_sink(
            self._gateway_tools.record_result_guard
        )
        if self._audit_jsonl is not None:
            self._scoped_advisor_audit = ScopedAdvisorAudit(
                self._audit_jsonl, policy_digest=self._policy_manager.policy_digest
            )
            self._policy_manager.activate_scoped_advisor()
        self._gateway_tools.set_transport_diagnostics(
            GatewayDiagnosticsInfo(
                transport="gateway",
                capabilities=(
                    [SCOPED_ADVISOR_AUDIT_CAPABILITY]
                    if self._scoped_advisor_audit is not None
                    else []
                ),
                policy_digest=(
                    self._policy_manager.policy_digest
                    if self._scoped_advisor_audit is not None
                    else None
                ),
            )
        )

        # S0 first-party Skills (specs/mcp-skills.md): nothing at all unless
        # the operator's own environment enables it. The manifest pin and the
        # installed distribution/version are checked here, at startup.
        self._skills: FirstPartyRoute | None = None
        skills_setting = first_party_skills_setting()
        if skills_setting.enabled:
            self._skills = FirstPartyRoute(
                pin=skills_setting.manifest_sha256,
                is_resource_allowed=self._policy_manager.is_resource_allowed,
                require_audit=self._require_scoped_audit,
                record=self._record_skills_decision,
            )

        # Server will be created after initialization with capability summary
        self._server: Server | None = None
        self._capability_summary: str = ""

        # Pre-built descriptions cache
        self._descriptions_cache: DescriptionsCache | None = None

    def _create_server(self, instructions: str | None = None) -> None:
        """Create the MCP server with optional capability instructions."""
        self._server = Server(
            "mcp-gateway",
            version=__version__,
            instructions=instructions,
            on_list_tools=_described_errors(self._handle_list_tools),
            on_call_tool=_described_errors(self._handle_call_tool),
            on_list_resources=_described_errors(self._handle_list_resources),
            on_read_resource=_described_errors(self._handle_read_resource),
            on_list_prompts=_described_errors(self._handle_list_prompts),
            on_get_prompt=_described_errors(self._handle_get_prompt),
            # A `ListenHandler` object the SDK drives as a stream, not a
            # coroutine; it renders its own failures (Consiliency/pmcp#287).
            on_subscriptions_listen=self._listen_handler,
        )
        self._server._pmcp_modern_http_scope = self._modern_http_scope  # type: ignore[attr-defined]
        if self._skills is not None:
            # Handlers, reservation and declaration together, or none of
            # them when the SDK lacks a required facility.
            self._skills.install(self._server, wrap=_described_errors)

    def skills_status(self) -> SkillsStatus | None:
        """Typed S0 status; ``None`` when the operator switch is off."""
        return self._skills.status() if self._skills is not None else None

    def _record_skills_decision(
        self, operation: str, outcome: str, reason: str | None
    ) -> None:
        if self._scoped_advisor_audit is None:
            return
        self._scoped_advisor_audit.record_skills_decision(
            operation=operation, scope="first_party", outcome=outcome, reason=reason
        )

    def _record_scoped_invocation(
        self,
        *,
        gateway_tool: str | None,
        terminal_status: str,
        arguments: dict[str, Any] | None,
        result: Any,
    ) -> None:
        if self._scoped_advisor_audit is None:
            return
        self._scoped_advisor_audit.record_invocation(
            gateway_tool=gateway_tool,
            terminal_status=terminal_status,
            arguments=arguments,
            result=result,
        )

    def _require_scoped_audit(self) -> None:
        if self._scoped_advisor_audit is not None:
            self._scoped_advisor_audit.require_available()

    def _advertised(self, text: str) -> str:
        """pmcp's own ``text`` with its tools named as this gateway lists them."""
        return host_safe_text(text) if self._host_safe_tool_names else text

    async def _handle_list_tools(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: PaginatedRequestParams | None,
    ) -> ListToolsResult:
        """Adapter for `tools/list`: wraps the bare-list body into a typed result."""

        async def list_tools() -> list[Tool]:
            self._require_scoped_audit()
            return sorted(
                (
                    host_safe_tool(tool) if self._host_safe_tool_names else tool
                    for tool in get_gateway_tool_definitions()
                    if self._policy_manager.is_gateway_tool_allowed(tool.name)
                ),
                key=lambda tool: tool.name,
            )

        return ListToolsResult(tools=await list_tools())

    def _find_gateway_tool(self, name: str) -> Tool | None:
        """Look up a gateway tool definition by name, for input-schema validation."""
        return next(
            (tool for tool in get_gateway_tool_definitions() if tool.name == name),
            None,
        )

    async def _handle_call_tool(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: CallToolRequestParams,
    ) -> CallToolResult:
        """Adapter for `tools/call`.

        Restores the behaviour the removed 1.x ``call_tool`` decorator supplied:
        argument unpacking from typed params, tool input-schema validation
        (2.0.0's low-level ``Server`` does none), and wrapping the domain
        body's bare ``list[TextContent]`` into a ``CallToolResult``.
        """
        # Either spelling is accepted, whichever is advertised. From here on
        # there is only the dotted name: policy, the schema gate, dispatch, the
        # audit and the logs never see the other one (Consiliency/pmcp#368).
        name = canonical_tool_name(params.name)
        arguments = params.arguments or {}

        tool = self._find_gateway_tool(name)
        # Policy is judged once, before the schema (Consiliency/pmcp#296): a
        # blocked name is recorded `denied` by `call_tool` whatever its
        # arguments, and its schema is never disclosed through a validation
        # message. `call_tool` reads this same verdict, so no name can skip
        # the gate as "blocked" and then be dispatched as "allowed".
        allowed = self._policy_manager.is_gateway_tool_allowed(name)
        # What the scoped audit may read from this call: the registry's name
        # (never the caller's string), and only the top-level keys the tool's
        # schema declares, of arguments that passed the gate. A blocked or
        # unregistered call never met a schema, so nothing in it is vouched
        # for. The gate refuses an undeclared key (Consiliency/pmcp#236).
        audited_name = tool.name if tool is not None else None
        audited_arguments: dict[str, Any] | None = None
        if tool is not None and allowed:
            try:
                validate_at_gate(arguments, tool.input_schema)
            except jsonschema.ValidationError as e:
                try:
                    if self._scoped_advisor_audit is not None:
                        self._scoped_advisor_audit.record_rejected_arguments(
                            gateway_tool=tool.name,
                            error=e,
                            schema=tool.input_schema,
                            arguments=arguments,
                        )
                except ScopedAdvisorAuditError:
                    logger.error("Scoped advisor audit channel failed")
                    return CallToolResult(
                        is_error=True,
                        content=[
                            TextContent(
                                type="text",
                                text=json.dumps(
                                    {
                                        "error": True,
                                        "message": "Scoped advisor audit channel failed",
                                    }
                                ),
                            )
                        ],
                    )
                # Never `e.message`: for `type`, `pattern`, `enum` and length
                # errors it quotes the rejected value (Consiliency/pmcp#297).
                return CallToolResult(
                    is_error=True,
                    content=[
                        TextContent(
                            type="text",
                            text="Input validation error: "
                            + describe_schema_error(
                                e,
                                tool.input_schema,
                                arguments,
                                tool_name=self._advertised(tool.name),
                            ),
                        )
                    ],
                )
            declared = tool.input_schema.get("properties") or {}
            audited_arguments = {
                key: value for key, value in arguments.items() if key in declared
            }

        # An MCP error unless the call succeeded: a refusal and a failure are
        # both one to the host, which still gets the whole answer as text.
        is_error = True

        async def call_tool(name: str, arguments: dict[str, Any]) -> list[ContentBlock]:
            nonlocal is_error
            try:
                result: Any
                self._require_scoped_audit()

                if not allowed:
                    payload = {
                        "error": True,
                        "message": "Gateway tool blocked by policy: "
                        + self._advertised(name),
                    }
                    # Nothing from the call: `audited_arguments` is None
                    # here, and `payload` echoes the caller's name.
                    self._record_scoped_invocation(
                        gateway_tool=audited_name,
                        terminal_status="denied",
                        arguments=audited_arguments,
                        result=None,
                    )
                    return [
                        TextContent(type="text", text=json.dumps(payload, indent=2))
                    ]

                if tool is None:
                    # Fail closed on any name the registry does not list: only
                    # a registered name went through the schema gate above, so
                    # nothing below -- the scoped-audit model check or a
                    # dispatch branch -- may run for anything else. This
                    # raises inside the audited path, like an unknown name
                    # always has (Consiliency/pmcp#236, X1).
                    raise ValueError(f"Unknown tool: {name}")

                if self._scoped_advisor_audit is not None and name == "gateway.invoke":
                    scoped_input = InvokeInput.model_validate(arguments)
                    if scoped_input.run_correlation_id is None:
                        raise ValueError(
                            "scoped advisor invoke requires run, seat, and evidence correlations"
                        )

                if name == "gateway.catalog_search":
                    result = await self._gateway_tools.catalog_search(arguments)
                elif name == "gateway.describe":
                    result = await self._gateway_tools.describe(arguments)
                elif name == "gateway.invoke":
                    try:
                        result = await self._gateway_tools.invoke(arguments)
                    except AdapterRefused as refused:
                        # The modern downstream adapter's closed refusal:
                        # Its closed code, fixed message and only data.reason. A
                        # policy refusal is recorded "denied". If the record
                        # cannot be written, the answer is withheld: the
                        # refusal is "unavailable", whatever the real reason.
                        reason = refused.reason
                        code = refused.code
                        audited = self._record_modern_failure(
                            audited_name,
                            audited_arguments,
                            "AdapterRefused",
                            "denied" if reason == "access_denied" else "failure",
                        )
                        raise _ModernWireError(
                            code if audited else ADAPTER_ERROR_CODE,
                            ADAPTER_MESSAGE,
                            {"reason": reason if audited else "unavailable"},
                        ) from None
                    except ModernInternalError:
                        # A fault on the modern route: the value-free
                        # internal error, once its record is written.
                        if not self._record_modern_failure(
                            audited_name,
                            audited_arguments,
                            "ModernInternalError",
                            "failure",
                        ):
                            raise _ModernWireError(
                                ADAPTER_ERROR_CODE,
                                ADAPTER_MESSAGE,
                                {"reason": "unavailable"},
                            ) from None
                        raise _ModernWireError(
                            INTERNAL_ERROR, INTERNAL_ERROR_MESSAGE
                        ) from None
                    except ModernPeerError as peer_error:
                        # A relayable downstream error keeps its code, under
                        # a fixed message -- once its record is written.
                        code = peer_error.code
                        if not self._record_modern_failure(
                            audited_name,
                            audited_arguments,
                            "ModernPeerError",
                            "failure",
                        ):
                            raise _ModernWireError(
                                ADAPTER_ERROR_CODE,
                                ADAPTER_MESSAGE,
                                {"reason": "unavailable"},
                            ) from None
                        raise _ModernWireError(
                            code, DOWNSTREAM_PEER_ERROR_MESSAGE
                        ) from None
                elif name == "gateway.refresh":
                    result = await self._gateway_tools.refresh(arguments)
                elif name == "gateway.connect_server":
                    result = await self._gateway_tools.connect_server(arguments)
                elif name == "gateway.disconnect_server":
                    result = await self._gateway_tools.disconnect_server(arguments)
                elif name == "gateway.restart_server":
                    result = await self._gateway_tools.restart_server(arguments)
                elif name == "gateway.health":
                    result = await self._gateway_tools.health()
                elif name == "gateway.config_status":
                    result = await self._gateway_tools.config_status()
                elif name == "gateway.get_startup_policy":
                    result = await self._gateway_tools.get_startup_policy()
                elif name == "gateway.set_startup_policy":
                    result = await self._gateway_tools.set_startup_policy(arguments)
                elif name == "gateway.request_capability":
                    result = await self._gateway_tools.request_capability(arguments)
                elif name == "gateway.sync_environment":
                    result = await self._gateway_tools.sync_environment(arguments)
                elif name == "gateway.provision":
                    result = await self._gateway_tools.provision(arguments)
                elif name == "gateway.update_server":
                    result = await self._gateway_tools.update_server(arguments)
                elif name == "gateway.auth_connect":
                    result = await self._gateway_tools.auth_connect(arguments)
                elif name == "gateway.submit_feedback":
                    result = await self._gateway_tools.submit_feedback(arguments)
                elif name == "gateway.provision_status":
                    result = await self._gateway_tools.provision_status(arguments)
                elif name == "gateway.list_pending":
                    result = await self._gateway_tools.list_pending(arguments)
                elif name == "gateway.cancel":
                    result = await self._gateway_tools.cancel(arguments)
                elif name == "gateway.tasks_list":
                    result = await self._gateway_tools.tasks_list(arguments)
                elif name == "gateway.tasks_get":
                    result = await self._gateway_tools.tasks_get(arguments)
                elif name == "gateway.tasks_result":
                    result = await self._gateway_tools.tasks_result(arguments)
                elif name == "gateway.tasks_cancel":
                    result = await self._gateway_tools.tasks_cancel(arguments)
                elif name == "gateway.search_registry":
                    result = await self._gateway_tools.search_registry(arguments)
                elif name == "gateway.register_discovered_server":
                    result = await self._gateway_tools.register_discovered_server(
                        arguments
                    )
                else:
                    raise ValueError(f"Unknown tool: {name}")

                output = result
                # Convert Pydantic model to dict if needed
                if hasattr(result, "model_dump"):
                    result = result.model_dump()
                # Safety net (Consiliency/pmcp#487 plan 3.7, #499 r1 A1): every
                # gateway tool response is exact-value redacted of resolved
                # secrets, keys and values recursively, before it is audited
                # or serialized -- whatever path built it.
                before_redaction = result
                result = redact_registered_in(result)
                # The one exit every gateway tool's result takes, so strict
                # JSON is settled here: before the size check, which a longer
                # spelling can fail, and before the audit's result digest.
                result = _with_json_numbers(result)
                # Recursive replacement can grow even an exact fit (#356).
                # Only these two handlers return a policy-budgeted payload.
                if (
                    name in ("gateway.invoke", "gateway.tasks_result")
                    and result is not before_redaction
                    and isinstance(result, dict)
                    and result.get("result") is not None
                ):
                    chars = (arguments.get("options") or {}).get("max_output_chars")
                    max_bytes = chars * 4 if chars is not None else None
                    if not self._policy_manager.output_fits(
                        result["result"], max_bytes
                    ):
                        result.update(result="", summary=None)
                        # The safety pass may have redacted this key too.
                        result[redact_registered("truncated")] = True
                    elif (
                        result.get("summary")
                        and result["result"] != before_redaction["result"]
                    ):
                        # The old excerpt may end midway through a new match.
                        result["summary"] = None
                # After the redaction, which must see the text as it was
                # written, and before the audit's digest of what is sent.
                if self._host_safe_tool_names:
                    respell_result(output, result)

                terminal_status = "success"
                if isinstance(result, dict) and result.get("ok") is False:
                    terminal_status = (
                        "denied"
                        if result.get("auth_state") == "policy_denied"
                        else "failure"
                    )
                self._record_scoped_invocation(
                    gateway_tool=audited_name,
                    terminal_status=terminal_status,
                    arguments=audited_arguments,
                    result=result,
                )

                text = json.dumps(result, indent=2, allow_nan=False)
                is_error = terminal_status != "success"
                return [TextContent(type="text", text=text)]

            except ScopedAdvisorAuditError:
                logger.error("Scoped advisor audit channel failed")
                if name == "gateway.invoke" and self._targets_modern_peer(arguments):
                    # Required audit unavailable on the modern route: the
                    # fixed refusal, and nothing is dispatched or revealed.
                    raise _ModernWireError(
                        ADAPTER_ERROR_CODE, ADAPTER_MESSAGE, {"reason": "unavailable"}
                    ) from None
                return [
                    TextContent(
                        type="text",
                        text=json.dumps(
                            {
                                "error": True,
                                "message": "Scoped advisor audit channel failed",
                            }
                        ),
                    )
                ]
            except _ModernWireError:
                # Built (and audited) in the gateway.invoke branch below:
                # passes to the SDK as is.
                raise
            except Exception as e:
                # A `ValidationError`'s text renders the rejected value
                # (pydantic's `input_value=...`, a validator's own message,
                # jsonschema's `message`), so it is described from its
                # structure instead, in the log, the response and the audit
                # (Consiliency/pmcp#297). The tool's own argument model
                # rejecting the call is described against the tool's schema;
                # anything else goes through `exception_text`, which is
                # `str(e)` for every exception that is not (and does not
                # embed) a validation error.
                input_model = GATEWAY_TOOL_INPUT_MODELS.get(audited_name or "")
                rejected_by_model = (
                    isinstance(e, pydantic.ValidationError)
                    and input_model is not None
                    and e.title == input_model.__name__
                )
                if (
                    isinstance(e, pydantic.ValidationError)
                    and rejected_by_model
                    and tool is not None
                ):
                    reason = describe_model_error(e, tool.input_schema, arguments)
                    described = f"Invalid arguments: {reason}"
                    logger.error(
                        "Tool execution error: invalid arguments for %s: %s",
                        audited_name,
                        reason,
                    )
                elif tool is None:
                    # Only an unregistered name raises here; it is the
                    # caller's string, so it is not logged (Consiliency/pmcp#297).
                    described = exception_text(e)
                    logger.error("Tool execution error: unknown gateway tool")
                else:
                    # Exact-value redaction before the log line, the audit and
                    # the cut below (#499 r2 R2-2).
                    described = redact_registered(exception_text(e))
                    logger.error(f"Tool execution error: {described}")
                try:
                    failure_status = (
                        "denied"
                        if isinstance(e, GatewayException)
                        and e.code == ErrorCode.E402_TOOL_DENIED
                        else "failure"
                    )
                    if rejected_by_model and tool is not None:
                        # Like a gate rejection: an `audit.rejection` (tool,
                        # path, nothing the caller sent), not an invocation
                        # whose correlations nothing vouched for.
                        if self._scoped_advisor_audit is not None:
                            self._scoped_advisor_audit.record_rejected_arguments(
                                gateway_tool=tool.name,
                                error=e,
                                schema=tool.input_schema,
                                arguments=arguments,
                            )
                    else:
                        self._record_scoped_invocation(
                            gateway_tool=audited_name,
                            terminal_status=failure_status,
                            arguments=audited_arguments,
                            result={"error_type": type(e).__name__},
                        )
                except ScopedAdvisorAuditError:
                    logger.error("Scoped advisor audit channel failed")
                    return [
                        TextContent(
                            type="text",
                            text=json.dumps(
                                {
                                    "error": True,
                                    "message": "Scoped advisor audit channel failed",
                                }
                            ),
                        )
                    ]
                return [
                    TextContent(
                        type="text",
                        text=json.dumps(
                            {
                                "error": True,
                                # Redacted BEFORE the truncation (plan 3.7).
                                "message": self._advertised(
                                    redact_registered(described)
                                )[:400],
                            }
                        ),
                    )
                ]

        content = await call_tool(name, arguments)
        return CallToolResult(content=content, is_error=is_error)

    @asynccontextmanager
    async def _modern_http_scope(
        self, request: Request, body: Any
    ) -> AsyncIterator[dict[str, Any] | None]:
        """Apply adapter refusal order after SDK transport/era admission.

        Handle gateway.invoke and prompt gets targeting the opted-in entry,
        and modern downstream resource reads (including unresolved bare URIs).
        First-party Skills and guidance reads keep their own handling.
        """
        from mcp.shared.inbound import InboundModernRoute, classify_inbound_request
        from pmcp.client.modern_adapter import validate_incoming_mirrors

        params = body.get("params") if isinstance(body, dict) else None
        if (
            not isinstance(body, dict)
            or body.get("jsonrpc") != "2.0"
            or type(body.get("id")) not in (int, str)
            or not isinstance(params, dict)
        ):
            yield None
            return
        route = classify_inbound_request(body)
        if not isinstance(route, InboundModernRoute):
            yield None
            return
        method = body.get("method")
        principal = principal_of(
            SimpleNamespace(request=request),
            loopback_none=self._client_manager.modern_loopback_unauthenticated(),
        )
        error: dict[str, Any] | None = None
        try:
            with bound_http_request(request.scope, principal):
                # Resolve only from this caller's view, never an owner's or
                # another caller's cache. Qualified resource URIs name their
                # origin directly and need no catalog fetch for admission.
                audit_name = "gateway.invoke"
                audited_arguments: dict[str, Any] | None = None
                parsed: InvokeInput | None = None
                target: str | None = None
                # As the caller spelled it: the mirrored `Mcp-Name` header is
                # compared with it below.
                name = params.get("name")
                allowed = True
                if (
                    method == "tools/call"
                    and isinstance(name, str)
                    and canonical_tool_name(name) == "gateway.invoke"
                    and self._targets_modern_peer(params.get("arguments"))
                ):
                    arguments = params["arguments"]
                    parsed = InvokeInput.model_validate(arguments)
                    target = parsed.tool_id
                    audited_arguments = {
                        key: value
                        for key, value in arguments.items()
                        if key != "arguments" and key in InvokeInput.model_fields
                    }
                elif method == "prompts/get":
                    try:
                        prompt = GetPromptRequestParams.model_validate(params)
                    except pydantic.ValidationError:
                        yield None
                        return
                    if _is_modern_target(self._client_manager, prompt.name):
                        audit_name = "prompts/get"
                        target = name = prompt.name
                        allowed = self._policy_manager.is_prompt_allowed(target)
                elif method == "resources/read":
                    try:
                        resource = ReadResourceRequestParams.model_validate(params)
                    except pydantic.ValidationError:
                        yield None
                        return
                    name = resource.uri
                    audit_name = "resources/read"
                    claimed = (
                        self._skills is not None
                        and self._skills.claim(name) is not None
                    )
                    # First-party ownership precedes downstream routing.
                    # Their handlers retain their own audit/refusal contract.
                    if claimed or name == GUIDANCE_RESOURCE_URI:
                        yield None
                        return
                    if self._resource_targets_modern(name):
                        resolved = resolve_resource_uri(
                            name,
                            self._client_manager.get_all_resources(),
                            known_server_names=self._client_manager.known_server_names(),
                        )
                        audit_name = "resources/read"
                        target = resolved.resource_id
                        allowed = self._policy_manager.is_resource_allowed(target)
                if (
                    (target is None and method != "resources/read")
                    or not isinstance(name, str)
                    or not isinstance(method, str)
                ):
                    yield None
                    return
                # Even a cold caller partition must refuse resource mirrors
                # before fetching. Apply the same resource envelope check to
                # unresolved/legacy/hidden URIs, without discovering their
                # origin or distinguishing a hidden URI from a missing one.
                try:
                    try:
                        self._require_scoped_audit()
                    except Exception:
                        # Availability checks can fail outside the audit's
                        # typed exception; never expose that as internal error.
                        raise AdapterRefused("unavailable") from None
                    if parsed is not None:
                        await self._gateway_tools.admit_modern_invoke(
                            parsed,
                            time.monotonic(),
                            self._gateway_tools._extract_trace_context(arguments),
                        )
                    elif target is not None:
                        # Resources/prompts have no tool-schema exclusion to
                        # fetch. Bound mirrors before the handler's catalog
                        # refresh so a refusal makes no peer contact.
                        reason = self._client_manager.modern_route_refusal(
                            target,
                            tool_allowed=allowed,
                            method=method,
                            before_fetch=True,
                        )
                        if reason is not None:
                            raise AdapterRefused(reason)
                    validate_incoming_mirrors(
                        request.scope.get("headers", []),
                        self._client_manager._modern_limits,
                        method=method,
                        name=name,
                        version=route.protocol_version,
                    )
                except AdapterRefused as refused:
                    reason, code = refused.reason, refused.code
                    if not self._record_modern_failure(
                        audit_name,
                        audited_arguments,
                        "AdapterRefused",
                        "denied" if reason == "access_denied" else "failure",
                    ):
                        reason, code = "unavailable", ADAPTER_ERROR_CODE
                    error = {
                        "code": code,
                        "message": ADAPTER_MESSAGE,
                        "data": {"reason": reason},
                    }
                except ScopedAdvisorAuditError:
                    error = {
                        "code": ADAPTER_ERROR_CODE,
                        "message": ADAPTER_MESSAGE,
                        "data": {"reason": "unavailable"},
                    }
                except Exception:
                    audited = self._record_modern_failure(
                        audit_name, None, "ModernInternalError", "failure"
                    )
                    error = (
                        {
                            "code": INTERNAL_ERROR,
                            "message": "Modern downstream adapter internal error",
                        }
                        if audited
                        else {
                            "code": ADAPTER_ERROR_CODE,
                            "message": ADAPTER_MESSAGE,
                            "data": {"reason": "unavailable"},
                        }
                    )
                yield error
        finally:
            if isinstance(principal, RequestLocal):
                self._client_manager.drop_modern_partition(principal)

    def _targets_modern_peer(self, arguments: Any) -> bool:
        """Is this gateway.invoke call one the allowed path would dispatch to
        the opted-in entry? Only a call that passes exactly the checks the
        allowed path requires before dispatch -- gateway.invoke allowed by
        the gateway_tools policy, the transport gate, the invoke model
        and, under the scoped-advisor audit, the correlation check -- and
        names a tool of the opted-in entry answers yes. Anything else is
        answered as a legacy call would be, so the answer discloses neither
        the gateway_tools policy nor which entry is modern."""
        if not self._policy_manager.is_gateway_tool_allowed("gateway.invoke"):
            return False
        tool = self._find_gateway_tool("gateway.invoke")
        if tool is None:
            return False
        try:
            if gate_error_for(arguments, tool.input_schema) is not None:
                return False
            # The gate above already refuses every shape a lax model would
            # coerce (a string for a number, an integer for a boolean), so
            # the model here admits exactly what the allowed path admits --
            # an integral float such as 5000.0 included.
            parsed = InvokeInput.model_validate(arguments)
        except Exception:
            return False
        if self._scoped_advisor_audit is not None and parsed.run_correlation_id is None:
            return False
        return _is_modern_target(self._client_manager, parsed.tool_id)

    def _resource_targets_modern(self, uri: str) -> bool:
        """Does a resource URI resolve to the opted-in entry's origin?"""
        try:
            resolved = resolve_resource_uri(
                uri,
                self._client_manager.get_all_resources(),
                known_server_names=self._client_manager.known_server_names(),
            )
        except Exception:
            return False
        if not _is_modern_target(self._client_manager, resolved.resource_id):
            return False
        if decode_qualified_resource_uri(uri) is None:
            # A bare URI names no origin: one the policy hides must be
            # answered as a nonexistent URI is, also while the audit is
            # unavailable, so it is not a modern target here.
            policy = self._policy_manager
            if not (
                policy.is_server_allowed(resolved.server_name)
                and policy.is_resource_allowed(resolved.resource_id)
            ):
                return False
        return True

    def _record_modern_failure(
        self,
        gateway_tool: str | None,
        arguments: Any,
        error_type: str,
        terminal_status: Literal["denied", "failure"],
    ) -> bool:
        """The scoped audit record of a modern refusal: its class and
        terminal status only. ``False`` when the record could not be
        written."""
        try:
            self._record_scoped_invocation(
                gateway_tool=gateway_tool,
                terminal_status=terminal_status,
                arguments=arguments,
                result={"error_type": error_type},
            )
        except Exception:
            logger.error("Scoped advisor audit channel failed")
            return False
        return True

    async def _audited_modern_wire(self, method: str, work: Awaitable[Any]) -> Any:
        """Record resource/prompt modern failures before exposing their wire error.

        Use the existing invocation audit format, retaining only the operation
        digest, error class and terminal status. No URI, prompt name, arguments
        or peer error data enter the audit. Legacy errors pass through unchanged.
        """
        try:
            return await _modern_wire(work)
        except _ModernWireError as error:
            error_type = (
                "AdapterRefused"
                if error.code in (ADAPTER_ERROR_CODE, -32020)
                else "ModernInternalError"
                if error.code == INTERNAL_ERROR
                else "ModernPeerError"
            )
            if self._record_modern_failure(
                method,
                None,
                error_type,
                "denied" if error.audit_denied else "failure",
            ):
                raise
        # As for gateway.invoke, a failed audit write withholds the original
        # outcome. Raise outside the handler to retain no exception context.
        raise _ModernWireError(
            ADAPTER_ERROR_CODE, ADAPTER_MESSAGE, {"reason": "unavailable"}
        )

    async def _handle_list_resources(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: PaginatedRequestParams | None,
    ) -> ListResourcesResult:
        """Adapter for `resources/list`: proxies downstream servers + L3 guidance."""
        skills = self._skills

        async def list_resources() -> list[Resource]:
            self._require_scoped_audit()
            # The audit first: a request it refuses sends nothing to the peer.
            await _ensure_modern(self._client_manager, "resources/read")
            # The complete catalog decides which URIs collide, before policy
            # removes anything: what a caller may see must not change the URI
            # another entry is listed under.
            resources = self._client_manager.get_all_resources()
            listed_uris = listed_resource_uris(resources)
            resource_list: list[Resource] = []
            for r in resources:
                # A downstream row imitating the reserved first-party Skills
                # authority, bare or wrapped, is never listed.
                if skills is not None and skills.suppresses_downstream(r.uri):
                    continue
                # An origin the server policy denies is omitted whole, even
                # when the resource policy alone would allow the entry.
                if not self._policy_manager.is_server_allowed(r.server_name):
                    continue
                if not self._policy_manager.is_resource_allowed(r.resource_id):
                    continue
                listed_uri = listed_uris.get((r.server_name, r.uri))
                if listed_uri is None:
                    continue
                resource_list.append(_listed_resource(r, listed_uri))

            # The gateway-owned guidance resource: its own resource-policy
            # check, not a server allow/deny list, decides whether it is
            # listed.
            if (
                self._guidance_config.include_methodology_resource
                and self._policy_manager.is_resource_allowed(GUIDANCE_RESOURCE_ID)
            ):
                resource_list.append(
                    Resource(
                        uri=GUIDANCE_RESOURCE_URI,
                        name="Code Execution Guide",
                        description="Comprehensive guide for using PMCP with code execution patterns",
                        mime_type="text/markdown",
                    )
                )

            # First-party Skills files: on the qualified route only.
            if skills is not None:
                for row in await skills.inventory(ctx):
                    resource_list.append(Resource(**row))

            return sorted(resource_list, key=lambda resource: str(resource.uri))

        return ListResourcesResult(resources=await list_resources())

    async def _handle_read_resource(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: ReadResourceRequestParams,
    ) -> ReadResourceResult:
        """Adapter for `resources/read`."""
        # The Skills reservation classifies the raw spelling before any
        # resource, origin or peer lookup. A claimed read is answered by the
        # Skills route alone -- verified bytes or a refusal -- and is never
        # retried through ordinary resource routing.
        skills = self._skills
        claim = skills.claim(params.uri) if skills is not None else None
        if skills is not None and claim is not None:
            verified = await skills.read(ctx, params.uri, claim)
            item: TextResourceContents | BlobResourceContents
            if verified.text is not None:
                item = TextResourceContents(
                    uri=verified.uri, mime_type=verified.mime_type, text=verified.text
                )
            else:
                item = BlobResourceContents(
                    uri=verified.uri,
                    mime_type=verified.mime_type,
                    blob=verified.blob or "",
                )
            return ReadResourceResult(contents=[item], ttl_ms=0, cache_scope="private")

        async def read_resource(
            uri: str,
        ) -> list[TextResourceContents | BlobResourceContents]:
            uri_str = str(uri)
            try:
                self._require_scoped_audit()
            except ScopedAdvisorAuditError:
                # Audit first on the modern route too: -31004 unavailable.
                if self._resource_targets_modern(uri_str):
                    raise _ModernWireError(
                        ADAPTER_ERROR_CODE, ADAPTER_MESSAGE, {"reason": "unavailable"}
                    ) from None
                raise

            # The exact gateway-owned guidance URI is served locally. A
            # downstream copy of it is reachable only in qualified form.
            if uri_str == GUIDANCE_RESOURCE_URI:
                if not self._policy_manager.is_resource_allowed(GUIDANCE_RESOURCE_ID):
                    raise _RequestRefused("Resource blocked by policy")
                if not self._guidance_config.include_methodology_resource:
                    raise _RequestRefused(
                        "Code execution guidance resource is disabled"
                    )

                # Read the guidance markdown file
                guidance_path = (
                    Path(__file__).parent / "resources" / "code_execution_guide.md"
                )
                if not guidance_path.exists():
                    raise _GatewayFault("Code execution guide not found")

                with open(guidance_path, encoding="utf-8") as f:
                    content = self._advertised(f.read())

                return [
                    TextResourceContents(
                        uri=uri_str,
                        mime_type="text/markdown",
                        text=content,
                    )
                ]

            # The modern peer is contacted only for a URI that may be its own,
            # and only after route and policy allow it: a qualified URI of the
            # modern origin once its checks pass, a bare URI (which can only be
            # resolved against the caller's partition) once route, binding and
            # server policy allow it. The guidance URI above and a qualified
            # URI of any other origin send nothing to the peer (M1c-1b).
            # Qualified only in the exact canonical spelling resolution
            # accepts: an uppercase or otherwise non-canonical prefix is
            # refused invalid_uri below, before anything reaches the peer.
            qualified = (
                decode_qualified_resource_uri(uri_str)
                if uri_str.startswith(QUALIFIED_RESOURCE_PREFIX)
                else None
            )
            if qualified is not None:
                origin, downstream = qualified
                target = f"{origin}::{downstream}"
                if _is_modern_target(self._client_manager, target):
                    _modern_stage(
                        self._client_manager,
                        target,
                        allowed=self._policy_manager.is_server_allowed(origin)
                        and self._policy_manager.is_resource_allowed(target),
                        method="resources/read",
                        before_fetch=True,
                    )
                    await _ensure_modern(self._client_manager, "resources/read")
            elif is_reserved_resource_uri(uri_str) or not has_utf8_encoding(uri_str):
                # A malformed or non-canonical reserved URI is refused exactly
                # as resolution would refuse it, before anything reaches the
                # peer (#545).
                raise ResourceReadRefused("invalid_uri")
            else:
                await _ensure_modern(self._client_manager, "resources/read")

            # Otherwise, proxy to exactly one downstream origin. Resolution
            # reads the complete catalog (ambiguity does not depend on policy)
            # and raises a fixed refusal for a malformed, reserved or
            # ambiguous URI; it never picks the first match.
            try:
                resolved = resolve_resource_uri(
                    uri_str,
                    self._client_manager.get_all_resources(),
                    known_server_names=self._client_manager.known_server_names(),
                )
            except UnknownResource:
                raise _RequestRefused(f"Unknown resource: {uri_str}") from None
            except ResourceReadRefused as refused:
                # Two origins list this bare URI. If the policy hides every
                # one of them, the answer is what a nonexistent URI gets: an
                # all-hidden collision is not distinguishable (#545).
                hidden = refused.reason == "ambiguous_uri" and not any(
                    self._policy_manager.is_server_allowed(entry.server_name)
                    and self._policy_manager.is_resource_allowed(entry.resource_id)
                    for entry in self._client_manager.get_all_resources()
                    if entry.uri == uri_str
                )
                if hidden:
                    raise _RequestRefused(f"Unknown resource: {uri_str}") from None
                raise

            # A bare (unqualified) URI resolves from the whole catalog, so a
            # modern resource the policy hides answers exactly what a
            # nonexistent one does; only its qualified form, which names the
            # origin itself, gets the adapter's access_denied.
            resource_allowed = self._policy_manager.may_read_resource(
                resolved.server_name, resolved.uri, listed=True
            )
            if (
                not resource_allowed
                and decode_qualified_resource_uri(uri_str) is None
                and _is_modern_target(self._client_manager, resolved.resource_id)
            ):
                raise _RequestRefused(f"Unknown resource: {uri_str}")
            # The modern origin's stage-2 order first: route, then policy
            # (server and resource), then an installed peer -- -31004 with
            # data.reason (v14 MODERN M1b part 2).
            _modern_stage(
                self._client_manager,
                resolved.resource_id,
                allowed=resource_allowed,
                method="resources/read",
            )
            # A resource its server does not list is refused once a deny
            # pattern could match that server: the pattern sees only the
            # caller's spelling of the URI, not what the server reads it as
            # (#522). After the stage above, which answers `unavailable` when
            # this caller's modern listing could not be fetched.
            if not resolved.listed:
                resource_allowed = self._policy_manager.may_read_resource(
                    resolved.server_name, resolved.uri, listed=False
                )
                _modern_stage(
                    self._client_manager,
                    resolved.resource_id,
                    allowed=resource_allowed,
                    method="resources/read",
                )
            # Both policies, on the RESOLVED origin and ID, for a listed, a
            # legacy and an unlisted qualified read alike. Being listed is not
            # authorization, and a denied server is refused even when the
            # resource policy alone allows the ID. One text for every case: it
            # does not say whether the resource exists.
            if not resource_allowed:
                raise _RequestRefused("Resource blocked by policy")

            # The origin must already be online. A resource read never
            # connects, lazy-starts, provisions or reconnects a server.
            if not self._client_manager.is_resource_origin_online(resolved.server_name):
                raise ResourceReadRefused("not_connected")

            result = await _modern_wire(
                _proxied(
                    self._client_manager.read_resource(resolved),
                    resolved.server_name,
                    "resources/read",
                )
            )
            # Exact-value redaction of resolved secrets (Consiliency/pmcp#487
            # plan 3.7), unconditional -- of everything but the blobs the
            # manager admitted, which are forwarded byte-identical.
            result = redact_resource_result(result)
            contents = result.get("contents", [])

            # Each returned item is stamped with the connection that served
            # it, in the form `resources/list` gives that pair now. Whatever
            # origin the item's own URI claims is opaque downstream data.
            listed_uris = listed_resource_uris(self._client_manager.get_all_resources())
            converted: list[TextResourceContents | BlobResourceContents] = []
            for c in contents:
                if not isinstance(c, dict):
                    continue
                claimed = c.get("uri")
                item_uri = content_resource_uri(
                    resolved.server_name,
                    claimed if isinstance(claimed, str) and claimed else resolved.uri,
                    listed_uris,
                )
                mime_type = c.get("mimeType")
                if not isinstance(mime_type, str):
                    mime_type = None
                # Host-only metadata stays structured metadata; it is never
                # written into the text a model reads.
                meta = c.get("_meta") if isinstance(c.get("_meta"), dict) else None
                if "blob" in c:
                    converted.append(
                        BlobResourceContents(
                            uri=item_uri,
                            mime_type=mime_type,
                            blob=c["blob"],
                            _meta=meta or None,
                        )
                    )
                elif "text" in c:
                    # Text follows the output policy: exact-value redaction
                    # of registered secrets (unconditional), the policy size
                    # cap, and the redaction patterns a policy file
                    # configures. The built-in rules of the optional
                    # tool-output redaction -- the default patterns and the
                    # redactor's fixed credential rules -- are not applied:
                    # they rewrite ordinary prose, and a resource read has no
                    # option to turn them off.
                    processed = self._policy_manager.process_output(
                        c["text"], redact=True, configured_patterns_only=True
                    )
                    if processed["truncated"] and not processed["result"]:
                        # Even the marker could not fit. An empty resource
                        # would be indistinguishable from a valid empty file.
                        raise _RequestRefused("Resource text exceeds output limit")
                    converted.append(
                        TextResourceContents(
                            uri=item_uri,
                            mime_type=mime_type,
                            text=processed["result"],
                            _meta=meta or None,
                        )
                    )
            return converted

        return ReadResourceResult(
            contents=await self._audited_modern_wire(
                "resources/read", read_resource(params.uri)
            )
        )

    async def _handle_list_prompts(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: PaginatedRequestParams | None,
    ) -> ListPromptsResult:
        """Adapter for `prompts/list`: proxies downstream servers."""

        async def list_prompts() -> list[Prompt]:
            self._require_scoped_audit()
            # The audit first: a request it refuses sends nothing to the peer.
            await _ensure_modern(self._client_manager, "prompts/get")
            prompts = self._client_manager.get_all_prompts()
            # Filter by policy
            allowed_prompts = [
                p
                for p in prompts
                if self._policy_manager.is_prompt_allowed(p.prompt_id)
                # The server-level policy too, as resources/list applies it:
                # a denied server's prompts are not listed.
                and self._policy_manager.is_server_allowed(p.server_name)
            ]
            prompts_list = [
                Prompt(
                    name=p.prompt_id,  # Use full ID for uniqueness
                    description=p.description,
                    arguments=[
                        PromptArgument(
                            name=arg.name,
                            description=arg.description,
                            required=arg.required,
                        )
                        for arg in (p.arguments or [])
                    ]
                    if p.arguments
                    else None,
                )
                for p in allowed_prompts
            ]
            return sorted(prompts_list, key=lambda prompt: prompt.name)

        return ListPromptsResult(prompts=await list_prompts())

    async def _handle_get_prompt(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: GetPromptRequestParams,
    ) -> GetPromptResult:
        """Adapter for `prompts/get`. The body already returns `GetPromptResult`
        directly, so this adapter only unpacks typed params."""

        async def get_prompt(
            name: str, arguments: dict[str, str] | None = None
        ) -> GetPromptResult:
            try:
                self._require_scoped_audit()
            except ScopedAdvisorAuditError:
                # Audit first on the modern route too: -31004 unavailable.
                if _is_modern_target(self._client_manager, name):
                    raise _ModernWireError(
                        ADAPTER_ERROR_CODE, ADAPTER_MESSAGE, {"reason": "unavailable"}
                    ) from None
                raise
            # Route and policy before anything reaches the peer; the caller's
            # partition is fetched only after (v14 MODERN M1c-1b).
            _modern_stage(
                self._client_manager,
                name,
                allowed=self._policy_manager.is_prompt_allowed(name),
                method="prompts/get",
                before_fetch=True,
            )
            if _is_modern_target(self._client_manager, name):
                # Only a prompt of the modern entry, its checks passed,
                # reaches the peer.
                await _ensure_modern(self._client_manager, "prompts/get")
            # name is the prompt_id (server::name format)
            # A modern-peer prompt: the stage-2 order, -31004 with data.reason.
            _modern_stage(
                self._client_manager,
                name,
                allowed=self._policy_manager.is_prompt_allowed(name),
                method="prompts/get",
            )
            # Check policy
            prompt_info = self._client_manager.get_prompt_info(name)
            prompt_server = (
                prompt_info.server_name
                if prompt_info is not None
                else name.partition("::")[0]
            )
            # The server-level policy too, as resources/read applies it
            # (#545): a denied server's prompt is refused.
            if not (
                self._policy_manager.is_prompt_allowed(name)
                and self._policy_manager.is_server_allowed(prompt_server)
            ):
                raise _RequestRefused(f"Prompt blocked by policy: {name}")

            def may_read(uri: str, listed: bool) -> bool:
                return self._policy_manager.may_read_resource(
                    prompt_server, uri, listed=listed
                )

            try:
                result = await _modern_wire(
                    _proxied(
                        self._client_manager.get_prompt(name, arguments),
                        prompt_server,
                        "prompts/get",
                        prompt_id=name,
                    )
                )
                # The manager checked the base64 payloads of the answer; they
                # are held out of the redaction and passed on unchanged.
                return build_prompt_result(
                    redact_prompt_result(result),
                    prompt_server,
                    listed_resource_uris(self._client_manager.get_all_resources()),
                    may_read=may_read,
                    redact=self._policy_manager.redact_configured_patterns,
                )
            except PromptContentError as error:
                logger.warning(f"[{prompt_server}] {exception_text(error)}")
                raise

        return await self._audited_modern_wire(
            "prompts/get", get_prompt(params.name, params.arguments)
        )

    async def initialize(self) -> None:
        """Initialize connections to downstream servers and generate capability summary."""
        logger.info("Initializing MCP Gateway...")
        # Build the SDK message registries off the event loop, once per
        # process, so the first downstream error does not parse the SDK on
        # it (Consiliency/pmcp#388 round 2, claude nit).
        import threading

        from pmcp.sdk_rejections import warm_registries

        threading.Thread(
            target=warm_registries, name="pmcp-sdk-registries", daemon=True
        ).start()

        # Load pre-built descriptions cache
        cache_path = self._descriptions_cache_path
        self._descriptions_cache = load_descriptions_cache(cache_path)

        if self._descriptions_cache:
            logger.info(
                f"Loaded pre-built descriptions for {len(self._descriptions_cache.servers)} servers"
            )
            # Update GatewayTools with loaded cache for offline discovery
            self._gateway_tools._descriptions_cache = self._descriptions_cache
        else:
            logger.info("No pre-built descriptions cache found")

        # Load configs from .mcp.json files
        self._gateway_tools.begin_config_generation()
        configs = load_configs(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )

        # Filter out the gateway itself to prevent recursive connection
        # Uses command-based detection, not just name matching
        configs = filter_self_references(configs)
        manifest = None
        manifest_servers = {}
        try:
            manifest = _manifest_for(self._project_root)
            manifest_servers = manifest.servers
            self._gateway_tools.note_manifest(manifest)
        except Exception as e:
            self._gateway_tools.note_load_failed("manifest")
            # Class only: an error's text can quote overlay input (Consiliency/pmcp#342).
            logger.warning(
                f"Failed to load manifest startup configs: {type(e).__name__}"
            )

        self._gateway_tools.note_configs(configs)
        # The startup modern-peer definition is the first delivered value
        # (IF-M2), before any legacy registration: its entry never takes the
        # legacy route while opted in.
        if await self._gateway_tools.seed_modern_config(configs):
            # Fixed text; the gateway still serves. The opted-in entry stays
            # off the legacy route, and the next accepted refresh retries.
            logger.warning("Modern downstream peer not enabled at startup")

        enabled_auto_start = load_enabled_auto_start(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        disabled_auto_start = load_disabled_auto_start(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )

        resolution = resolve_startup_configs(
            configs,
            manifest_servers=manifest_servers,
            enabled_auto_start=enabled_auto_start,
            disabled_auto_start=disabled_auto_start,
            provisioned_server_names=self._gateway_tools._provisioned_registry,
            is_server_allowed=self._policy_manager.is_server_allowed,
            # May raise a typed CredentialUnavailableError, which the resolver
            # contains to the entry that asked (Consiliency/pmcp#342, #487).
            is_auth_available=lambda env_var: bool(
                credential_value(env_var, root=self._project_root)
            ),
            legacy_manifest_auto_start=is_legacy_manifest_auto_start_enabled(),
            project_root=self._project_root,
            package_refusal=lambda server: manifest_refusal(
                server, self._policy_manager
            ),
        )
        self._gateway_tools.set_startup_observations(
            build_startup_observation_snapshot(resolution)
        )

        counts = summarize_startup_resolution(resolution)
        logger.info(
            "Startup policy summary: "
            f"eager={counts['eager']}, lazy={counts['lazy']}, "
            f"skipped={counts['skipped']}, policy_denied={counts['policy_denied']}, "
            f"missing_auth={counts['missing_auth']}, "
            f"credential_unavailable={counts['credential_unavailable']}, "
            f"unknown_auto_start={counts['unknown_auto_start']}"
        )
        servers_off = ServersOff()
        if manifest is not None:
            try:
                servers_off = find_servers_off(
                    manifest,
                    configs,
                    enabled_auto_start - disabled_auto_start,
                    policy=self._policy_manager,
                    project_root=self._project_root,
                )
            except Exception as exc:  # only advice: it must not stop the start
                logger.warning(
                    f"Cannot list servers that are off: {type(exc).__name__}"
                )
        log_startup_skips(logger, "startup", resolution.skipped, servers_off.in_use)

        try:
            on = enabled_auto_start - disabled_auto_start
            on |= self._gateway_tools._provisioned_registry.keys()
            preview = preview_in_use(configs, manifest_servers, on, self._project_root)
            if line := log_line(preview):
                logger.info(line)
        except Exception as exc:  # only advice: it must not stop the start
            logger.debug(f"No preview of 9.0: {type(exc).__name__}")

        # Register lazy configs FIRST (before connecting auto-start)
        self._client_manager.register_lazy_configs(resolution.lazy_configs)

        # Connect ONLY auto-start servers eagerly
        errors: list[str] = []
        if resolution.eager_configs:
            errors = await self._client_manager.connect_all(resolution.eager_configs)
            if errors:
                logger.warning(
                    f"Some auto-start servers failed to connect: {len(errors)} errors"
                )

        # Start health monitor for heartbeat tracking
        self._client_manager.start_health_monitor()

        statuses = self._client_manager.get_all_server_statuses()
        online = sum(1 for s in statuses if s.status.value == "online")
        # The shared catalog only: the capability summary becomes the
        # initialize instructions every caller receives, so no caller's
        # modern partition (the owner's included) may contribute to it.
        with bound_principal(new_request_local()):
            shared_tools = self._client_manager.get_all_tools()
        tools = [
            tool
            for tool in shared_tools
            if self._policy_manager.is_server_allowed(tool.server_name)
            and self._policy_manager.is_tool_allowed(tool.tool_id)
        ]

        logger.info(
            f"Gateway initialized: {online}/{len(statuses)} servers online, {len(tools)} tools indexed"
        )

        # Generate capability summary for MCP instructions
        # Use cached descriptions when available, otherwise the startup index.
        logger.info("Generating capability summary...")
        if self._policy_manager.scoped_advisor_active:
            self._capability_summary = self._advertised(
                "PMCP scoped advisor research: only approved Firecrawl and Bright "
                "Data tools are available. Use gateway.catalog_search, "
                "gateway.describe, and correlated gateway.invoke calls."
            )
        else:
            self._capability_summary = await generate_capability_summary(
                tools,
                cache=self._descriptions_cache,
                include_code_guidance=self._guidance_config.include_mcp_instructions,
                custom_instructions=self._guidance_config.custom_instructions,
                is_gateway_tool_allowed=self._policy_manager.is_gateway_tool_allowed,
                spell_gateway_tools=self._advertised,
                provisionable_categories=manifest.get_category_summary(servers_off.all)
                if manifest
                else None,
            )

        # If no cache and we have tools, auto-generate cache for next time.
        # Only for connected (auto_start) servers that run the manifest's own
        # definition: refresh_all starts the manifest's server of each name,
        # which for a configured server is not what the operator runs.
        started_from_manifest = {
            c.name for c in resolution.eager_configs if c.source == "manifest"
        }
        connected_names = [
            s.name
            for s in statuses
            if s.status.value == "online" and s.name in started_from_manifest
        ]
        if not self._descriptions_cache and tools and manifest and connected_names:
            logger.info("Auto-generating descriptions cache for future startups...")
            try:
                self._descriptions_cache = await refresh_all(
                    manifest=manifest,
                    cache_path=cache_path,
                    servers=connected_names,
                    policy=self._policy_manager,
                )
                # Update GatewayTools with newly generated cache
                self._gateway_tools._descriptions_cache = self._descriptions_cache
                logger.info(
                    f"Cached descriptions for {len(self._descriptions_cache.servers)} servers"
                )
            except Exception as e:
                logger.warning(f"Failed to auto-generate cache: {exception_text(e)}")

        logger.debug("Capability summary:\n%s", self._capability_summary)

        # Create MCP server with capability instructions
        self._create_server(instructions=self._capability_summary)

    async def run(self, transport: str = "stdio") -> None:
        """Run the MCP server with specified transport.

        Args:
            transport: "stdio" (default) or "http"
        """
        if transport == "http":
            await self._run_http()
        else:
            await self._run_stdio()

    async def _run_stdio(self) -> None:
        """Run with stdio transport (default behavior)."""
        from mcp.server.stdio import stdio_server

        # Acquire singleton lock to prevent multiple gateway instances
        # Uses self._lock_dir (None = global lock at ~/.pmcp)
        if not acquire_singleton_lock(self._lock_dir):
            if self._scoped_advisor_audit is not None:
                self._scoped_advisor_audit.complete()
            logger.error(
                "Another gateway instance is already running. "
                "Only one gateway should run at a time to prevent recursive spawning."
            )
            raise RuntimeError("Another gateway instance is already running")

        try:
            # One local owner over stdio: the only upstream binding the modern
            # downstream adapter is qualified for in this slice.
            self._client_manager.set_modern_upstream_binding("local_stdio")
            await self.initialize()

            if self._server is None:
                raise RuntimeError("Server not initialized after initialization")

            async with stdio_server() as (read_stream, write_stream):
                logger.info("MCP Gateway server started (stdio)")
                await self._server.run(
                    read_stream,
                    write_stream,
                    self._server.create_initialization_options(),
                )
        finally:
            await self.shutdown()

    async def _run_http(self) -> None:
        """Run with HTTP/SSE transport."""
        import uvicorn

        from pmcp.transport.http import create_http_app, resolved_auth_mode

        # Acquire singleton lock to prevent multiple gateway instances
        # Uses self._lock_dir (None = global lock at ~/.pmcp)
        if not acquire_singleton_lock(self._lock_dir):
            if self._scoped_advisor_audit is not None:
                self._scoped_advisor_audit.complete()
            logger.error(
                "Another gateway instance is already running. "
                "Only one gateway should run at a time to prevent recursive spawning."
            )
            raise RuntimeError("Another gateway instance is already running")

        try:
            # An HTTP-serving gateway serves the modern peer per caller (v14
            # MODERN M1c-2a); unauthenticated requests are served
            # request-local only when the gateway is bound to a literal
            # loopback address.
            self._client_manager.set_modern_upstream_binding(
                "http", loopback=_literal_loopback_bind(self._host)
            )
            await self.initialize()

            if self._server is None:
                raise RuntimeError("Server not initialized after initialization")

            app = create_http_app(
                self._server,
                auth_token=self._auth_token,
                auth_mode=self._auth_mode,
                rate_limit_rpm=self._rate_limit_rpm,
                request_timeout=self._request_timeout,
                resource_server_issuer=self._resource_server_issuer,
                resource_server_jwks_url=self._resource_server_jwks_url,
                resource_server_audience=self._resource_server_audience,
                required_scopes=self._required_scopes,
                allowed_origins=self._allowed_origins,
                remote_header_names=self._gateway_tools.remote_header_names,
                principal_claim=self._principal_claim,
                protected_resource_metadata_url=self._protected_resource_metadata_url,
                authorization_server_issuers=self._authorization_server_issuers,
            )
            logger.info(
                f"MCP Gateway server started (http://{self._host}:{self._port})"
            )

            if resolved_auth_mode(
                self._auth_mode, self._auth_token
            ) == "none" and not _names_this_computer(self._host):
                logger.warning(
                    "This gateway listens beyond this computer and has no login. "
                    "/mcp serves only requests addressed to localhost, 127.0.0.1, "
                    "[::1] or a listed --allowed-origin host, but that is not a "
                    "login: anyone who can reach the port may be able to use the "
                    "gateway. Set PMCP_AUTH_TOKEN, or use --host 127.0.0.1. In a "
                    "container, publish the port on 127.0.0.1 only."
                )

            config = uvicorn.Config(
                app,
                host=self._host,
                port=self._port,
                log_level="warning",
            )
            server = uvicorn.Server(config)
            await server.serve()
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        """Shutdown the server."""
        logger.info("Shutting down MCP Gateway...")
        # IF-0-P3B-2: close open listen streams first. `close()` is sync and
        # only closes memory object streams owned by their own handler
        # tasks (no `disconnect_all`/`ClientManager` interaction, no
        # cancel-scope crossing), so ordering it first here does not widen
        # the anyio shutdown debt (Execution Notes > Decision 3). On a real
        # process exit this runs from a `finally` after the transport has
        # already ended, so the graceful `SubscriptionsListenResult` frame
        # may not reach the wire -- that is spec-legal (an abrupt transport
        # close carries no response); EC-P3B-2's server-close half is proven
        # deterministically in-process instead (test_listen_registration.py).
        self._listen_handler.close()
        try:
            await bounded_wait(self._client_manager.disconnect_all(), timeout=10.0)
        except asyncio.CancelledError:
            # `disconnect_all` runs in its own task, which loop shutdown can
            # cancel before its first instruction -- then neither its
            # handlers nor its fallback run. Kill and abandon here,
            # synchronously, and re-raise (Consiliency/pmcp#324, codex round 6).
            self._client_manager.abandon_all_now()
            raise
        except asyncio.TimeoutError:
            # The budget ran out (e.g. another operation held the lifecycle
            # lock): finish synchronously rather than only log, as on a
            # cancel (Consiliency/pmcp#324, implementation addition).
            logger.warning("Shutdown timed out, forcing disconnect")
            self._client_manager.abandon_all_now()
        except Exception as e:
            logger.error(f"Error during shutdown: {exception_text(e)}")
        finally:
            from pmcp.child_output import drain_pending_spawns
            from pmcp.manifest.installer import get_job_manager

            try:
                # Every spawn still in flight is owned and killed before the
                # loop's own cancellation of every task, which would let
                # CPython kill a leader alone (Consiliency/pmcp#388 round 14,
                # codex F001). Bounded.
                await drain_pending_spawns()
            finally:
                # Every install job's process -- one running, or a started
                # server waiting to be adopted -- dies with the gateway,
                # synchronously and on every exit (round 13, claude F001).
                get_job_manager().shutdown()
                # Always release singleton lock
                release_singleton_lock()
                if self._scoped_advisor_audit is not None:
                    self._scoped_advisor_audit.complete()
        logger.info("MCP Gateway shut down")
