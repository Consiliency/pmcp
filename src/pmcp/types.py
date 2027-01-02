"""Type definitions for MCP Gateway using Pydantic."""

from __future__ import annotations

from dataclasses import dataclass, field as dataclass_field
from datetime import datetime
from enum import Enum
import math
import re
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    field_validator,
    model_validator,
)

from pmcp.argument_errors import (
    AUTH_CHECK_ARGUMENT,
    CORRELATION_ID_CHARSET,
    PACKAGE_NAME_INVALID,
    SCOPED_CORRELATION_INCOMPLETE,
    PACKAGE_PATTERN_VERSIONED,
    argument_error,
)
from pmcp.auth_check import DECLARATION_KEYS, AuthCheck, declares_auth_check
from pmcp.parsing import parse_timestamp
from pmcp.validation import is_valid_package_name, version_separator_index

GuardReason = Literal[
    "interaction_required",
    "unknown_result_type",
    "unsupported_task",
    "unsupported_protocol",
]

#: The protocol-metadata key of the disabled Files extension (file-transfer
#: targets). Its whole entry is removed from every downstream result and
#: listing. Defined here, below both `pmcp.client.result_guard` (which owns the
#: sanitizer) and `pmcp.resource_routing` (which must not import `pmcp.client`).
FILES_META_KEY: Literal["io.modelcontextprotocol/files"] = (
    "io.modelcontextprotocol/files"
)

# === Transport Types ===

GatewayTransport = Literal["stdio", "http"]

AuthState = Literal[
    "none",
    "missing_auth",
    "credential_unavailable",
    "credential_rejected",
    "insufficient_scope",
    "elicitation_required",
    "policy_denied",
    "unknown",
]

#: Highest first (Consiliency/pmcp#487 plan 3.8): when several states hold for
#: one server, the first of these is the one reported.
AUTH_STATE_PRECEDENCE: tuple[AuthState, ...] = (
    "policy_denied",
    "credential_unavailable",
    "credential_rejected",
    "missing_auth",
    "elicitation_required",
    "insufficient_scope",
    "unknown",
    "none",
)


def highest_auth_state(*states: str | None) -> AuthState:
    """The state to report when all of ``states`` hold (``None``: no state)."""
    for state in AUTH_STATE_PRECEDENCE:
        if state in states:
            return state
    return "none"


AuthEventKind = Literal[
    "missing_credential",
    "credential_unavailable",
    "credential_rejected",
    "credential_stored",
    "remote_auth_challenge",
    "insufficient_scope",
    "url_elicitation_required",
    "url_elicitation_acknowledged",
    "policy_denied",
]


class AuthStateSemanticsInfo(BaseModel):
    """Machine-readable operator semantics for an auth state."""

    meaning: str
    primary_next_action: str
    evidence_fields: list[str] = Field(default_factory=list)


DEFAULT_AUTH_STATE_SEMANTICS: dict[AuthState, AuthStateSemanticsInfo] = {
    "none": AuthStateSemanticsInfo(
        meaning="No auth action is currently required.",
        primary_next_action="No operator auth action is required.",
        evidence_fields=[],
    ),
    "missing_auth": AuthStateSemanticsInfo(
        meaning="A required credential or credential-backed header is unavailable.",
        primary_next_action="Provide the missing credential with gateway.auth_connect or configure the named environment variable.",
        evidence_fields=["missing_env_vars", "auth_methods", "auth_metadata"],
    ),
    "credential_unavailable": AuthStateSemanticsInfo(
        meaning=(
            "PMCP refuses to start the server. Either it could not determine the "
            "server's credential (for example its user store exists but cannot be "
            "read), and starts nothing without the credential or with a fallback "
            "value; or the key it has is not for a server that a project "
            "configures (project_configured); or the server's MCP config entry "
            "cannot be used "
            "(command_required, entry_unusable, config_unreadable, "
            "overlay_reference_unused, own_command_line, url_not_set), and nothing "
            "else is started under its name."
        ),
        primary_next_action=(
            "Follow next_step if there is one. Otherwise fix the condition named "
            "by credential_reason (for store_unreadable: make "
            "~/.config/pmcp/pmcp.env a readable regular file; after an edit of an "
            "MCP config file, run gateway.refresh), then retry "
            "gateway.connect_server or gateway.restart_server."
        ),
        evidence_fields=["credential_reason", "errors", "next_step"],
    ),
    "credential_rejected": AuthStateSemanticsInfo(
        meaning=(
            "The provider answered its documented authentication failure for "
            "the credential the server was last started with: it is revoked, "
            "expired or wrong."
        ),
        primary_next_action=(
            "Replace the credential where it is kept (the user store, or the "
            "1Password item it references), then gateway.restart_server."
        ),
        evidence_fields=["next_step"],
    ),
    "insufficient_scope": AuthStateSemanticsInfo(
        meaning="A credential was present but lacks one or more required scopes.",
        primary_next_action="Grant the missing scopes with the upstream provider, then retry.",
        evidence_fields=["auth_challenge.missing_scopes", "auth_metadata"],
    ),
    "elicitation_required": AuthStateSemanticsInfo(
        meaning="The remote server requires an out-of-band URL consent flow.",
        primary_next_action="Open the sanitized URL, complete consent, then acknowledge the elicitation with gateway.auth_connect.",
        evidence_fields=["url_elicitations", "url_elicitation"],
    ),
    "policy_denied": AuthStateSemanticsInfo(
        meaning="PMCP policy refused the requested auth-sensitive action.",
        primary_next_action="Review PMCP policy configuration before retrying.",
        evidence_fields=["next_step"],
    ),
    "unknown": AuthStateSemanticsInfo(
        meaning="PMCP could not classify the auth condition.",
        primary_next_action="Inspect sanitized diagnostics and retry after resolving the reported condition.",
        evidence_fields=["error", "next_step"],
    ),
}


#: The largest integer every JSON peer reads exactly (RFC 7493 s2.2, I-JSON):
#: the upper bound on numeric task hints pmcp forwards downstream.
MAX_FORWARDED_TASK_NUMBER = 2**53 - 1

#: MCP 2025-11-25 carries `TaskMetadata.ttl`, `Task.ttl` and `Task.pollInterval`
#: in milliseconds; pmcp's own interface uses seconds (Consiliency/pmcp#330).
MS_PER_SECOND = 1000

#: The largest `task.ttl` / `task.poll_interval` a caller may send, in seconds:
#: times `MS_PER_SECOND`, it is still at most `MAX_FORWARDED_TASK_NUMBER` ms
#: (Consiliency/pmcp#298 bound, restated for Consiliency/pmcp#330).
MAX_TASK_SECONDS = MAX_FORWARDED_TASK_NUMBER // MS_PER_SECOND


class GatewayArguments(BaseModel):
    """Base for every model that parses arguments an agent sends to a gateway
    tool, and for every model nested inside one. The advertised ``inputSchema``
    of each gateway tool is derived from its model (Consiliency/pmcp#236), so
    this base marks which models are agent-facing argument contracts. Models
    that parse *downstream* data (McpTaskInfo, registry results, .mcp.json)
    must NOT use this base.

    An argument no field declares is refused, not dropped: a misspelled
    ``redact_secrets`` must not return unredacted output as a success. The
    advertised schemas say so too (``additionalProperties: false``). Arguments
    for a downstream tool are a free-form ``dict`` field and are not checked.
    """

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _refuse_auth_check(cls, data: Any) -> Any:
        """No tool argument declares a provider check (Consiliency/pmcp#487)."""
        if declares_auth_check(data):
            raise argument_error(AUTH_CHECK_ARGUMENT)
        return data


class TraceContextInfo(GatewayArguments):
    """OpenTelemetry-style trace context accepted by PMCP-owned surfaces."""

    traceparent: str | None = Field(
        default=None, description="W3C traceparent header value"
    )
    tracestate: str | None = Field(
        default=None, description="W3C tracestate header value"
    )
    baggage: str | None = Field(default=None, description="W3C baggage header value")


class GatewayAuditEvent(BaseModel):
    """Redacted structured audit event for gateway action boundaries."""

    timestamp: float
    method: str
    action: str
    outcome: Literal["success", "failure", "refused"]
    latency_ms: int
    server_name: str | None = None
    tool_id: str | None = None
    resource_id: str | None = None
    prompt_id: str | None = None
    task_id: str | None = None
    protocol_version: str | None = None
    auth_state: AuthState = "none"
    auth_event: AuthEventKind | None = None
    error: str | None = None
    trace_present: bool = False
    dropped_meta_key: Literal["io.modelcontextprotocol/files"] | None = None
    dropped_meta_count: int | None = Field(default=None, ge=0)
    result_guard_reason: GuardReason | None = None


class GatewayDiagnosticsInfo(BaseModel):
    """Safe gateway/proxy diagnostics for health, status, and doctor output."""

    transport: str = "stdio"
    audit_enabled: bool = True
    audit_buffer_size: int = 0
    trace_context_supported: bool = True
    trace_context_keys: list[str] = Field(
        default_factory=lambda: ["traceparent", "tracestate", "baggage"]
    )
    protocol_version_visible: bool = True
    header_compatibility: dict[str, str] = Field(default_factory=dict)
    session_compatibility: dict[str, str] = Field(default_factory=dict)
    auth_metadata_present: bool = False
    capabilities: list[str] = Field(default_factory=list)
    policy_digest: str | None = None
    rate_limit_enabled: bool = False
    rate_limit_rpm: int | None = None
    auth_state_semantics: dict[AuthState, AuthStateSemanticsInfo] = Field(
        default_factory=lambda: DEFAULT_AUTH_STATE_SEMANTICS.copy()
    )
    # State of the npm package-identity resolver (Consiliency/pmcp#195). When
    # it refuses for its process lifetime -- an unrecognised `npx-cli.js`, a
    # failed self-test, an `npm_config_*` in the gateway's own environment --
    # every npm/npx server silently loses auto-update and version reporting.
    # That is announced by exactly one WARNING, which is easy to miss in a
    # gateway that runs for days, so it is answerable here on demand.
    npm_identity: str | None = None
    # 1Password secret references (Consiliency/pmcp#487 plan 3.10): token
    # state and source (enums), and -- unless HTTP auth is on -- the names
    # (never values) whose origin keeps a reference write from taking
    # effect. ``capabilities`` lists ``secret_refs`` only when this process
    # can actually resolve. Evaluated per request.
    secret_refs: dict[str, Any] | None = None


class AuthMetadataInfo(BaseModel):
    """Non-secret authorization metadata and discovery hints.

    The URL fields stay ``str | None``. ``transport/http.py`` interpolates
    ``protected_resource_metadata_url`` straight into a ``WWW-Authenticate``
    header, so wrapping them in a richer type would be a silent contract break.

    ``verified_urls`` names the fields whose host PMCP verified as a public IP
    literal. It is a per-field list rather than one object-level flag because
    these five URLs are independent: a single bool cannot be honest when
    ``oidc_issuer_url`` is a literal PMCP classified and
    ``protected_resource_metadata_url`` is a name it never resolved (#211).
    A field absent from the list is **unverified**, so the empty default
    under-claims for every URL rather than vouching for any.
    """

    protected_resource_metadata_url: str | None = None
    authorization_server_metadata_url: str | None = None
    oidc_issuer_url: str | None = None
    oidc_discovery_url: str | None = None
    client_id_metadata_document_url: str | None = None
    declared_scopes: list[str] = Field(default_factory=list)
    granted_scopes: list[str] = Field(default_factory=list)
    missing_scopes: list[str] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)
    verified_urls: list[str] = Field(default_factory=list)

    def url_verified(self, field_name: str) -> bool:
        """Report whether PMCP verified where ``field_name``'s URL points."""
        return field_name in self.verified_urls


class AuthChallengeInfo(BaseModel):
    """Parsed non-secret details from an authorization challenge.

    ``resource_metadata_url`` is relayed from a downstream server's
    ``WWW-Authenticate`` header. ``resource_metadata_url_verified`` reports
    whether PMCP verified its host as a public IP literal; it defaults to False
    because PMCP does not resolve names and must not imply otherwise (#211).
    """

    scheme: str | None = None
    resource_metadata_url: str | None = None
    resource_metadata_url_verified: bool = False
    scope: str | None = None
    missing_scopes: list[str] = Field(default_factory=list)
    error: str | None = None
    error_description: str | None = None


class UrlElicitationInfo(BaseModel):
    """URL-mode elicitation details, carrying how far PMCP checked the URL.

    This used to say the details were "safe to display to users", which claimed
    more than PMCP performs. PMCP validates the URL's form and refuses private,
    loopback, and legacy-numeric address literals — but it does **not** resolve
    host names, so it cannot tell that ``metadata.example.com`` points at a link
    local address (#211).

    ``url_verified`` distinguishes the two cases: True only when PMCP itself
    classified the host as a public IP literal. It defaults to False so that a
    construction which forgets it under-claims rather than vouches.
    """

    elicitation_id: str
    url: str
    url_verified: bool = False
    message: str | None = None
    next_step: str | None = None


# === Config Types ===


class _DictLikeModel(BaseModel):
    """Provide lightweight dict-style compatibility for config models."""

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


class _RefusesAuthCheck(_DictLikeModel):
    """A config-file entry, where an ``auth_check`` is always refused.

    Only whether one was declared is kept (Consiliency/pmcp#487 plan 3.8),
    under either spelling; the declaration itself never is.
    """

    auth_check_declared: bool = Field(
        default=False, exclude=True, validation_alias=DECLARATION_KEYS[0]
    )

    @model_validator(mode="before")
    @classmethod
    def _note_auth_check(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        kept = {
            key: value for key, value in data.items() if key not in DECLARATION_KEYS
        }
        if declares_auth_check(data):
            kept[DECLARATION_KEYS[0]] = True
        return kept

    #: The raw ``modern`` block of this entry: an operator's opt-in to the
    #: modern downstream adapter (``pmcp.config.modern``). Any shape is kept
    #: so a malformed block refuses only the opt-in, never the whole file;
    #: the loader honours it only from an operator source. Not serialized.
    modern: Any = Field(default=None, exclude=True, repr=False)


class LocalMcpServerConfig(_RefusesAuthCheck):
    """Local process-backed MCP server configuration."""

    model_config = ConfigDict(extra="ignore")

    trust_tool_hints: bool = Field(default=False, strict=True)

    type: Literal["local"] = "local"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    cwd: str | None = None
    env: dict[str, str] | None = None
    #: Opt in to pmcp resolving this server's own ``op://`` env values
    #: (Consiliency/pmcp#487 plan 3.2.4). Honoured only from an operator
    #: source (user-scope config, ``-c``); a project ``.mcp.json`` setting it
    #: is ignored. Not serialized.
    resolve_secret_refs: bool = Field(
        default=False,
        exclude=True,
        validation_alias=AliasChoices("resolve_secret_refs", "resolveSecretRefs"),
    )


class RemoteMcpServerConfig(_RefusesAuthCheck):
    """Remote MCP server configuration."""

    model_config = ConfigDict(extra="ignore")

    trust_tool_hints: bool = Field(default=False, strict=True)

    type: Literal["remote", "sse", "http", "streamable-http"] = "remote"
    url: str
    headers: dict[str, str] | None = None
    protected_resource_metadata_url: str | None = None
    authorization_server_metadata_url: str | None = None
    oidc_issuer_url: str | None = None
    oidc_discovery_url: str | None = None
    client_id_metadata_document_url: str | None = None
    declared_scopes: list[str] = Field(default_factory=list)
    supports_url_elicitation: bool = False
    #: What else than ``type``, ``url``, ``headers`` and ``trust_tool_hints``
    #: the entry in the config file has, in words that can be shown. It may be
    #: a key or another way to sign in, also where pmcp does not use it. Set by
    #: the loader. Not serialized.
    other_fields: list[str] = Field(default_factory=list, exclude=True)


McpServerConfig = Annotated[
    LocalMcpServerConfig | RemoteMcpServerConfig,
    Field(discriminator="type"),
]


class McpConfigFile(BaseModel):
    """Structure of .mcp.json files."""

    model_config = ConfigDict(extra="ignore")

    mcpServers: dict[str, McpServerConfig] = Field(default_factory=dict)
    autoStart: list[str] = Field(default_factory=list)
    disableAutoStart: list[str] = Field(default_factory=list)
    #: The ``op`` executable for secret references (Consiliency/pmcp#487 plan
    #: 3.4). Honoured only from a user-scope or ``-c`` config.
    op_path: str | None = Field(
        default=None,
        exclude=True,
        validation_alias=AliasChoices("op_path", "opPath"),
    )
    #: The entries that are not in ``mcpServers`` because pmcp cannot use them:
    #: what is wrong with each, by name, in fixed words. Set by the loader.
    _unusable: dict[str, str] = PrivateAttr(default_factory=dict)

    def model_post_init(self, context: Any, /) -> None:
        # From the validation context: a key of the file cannot set it.
        self._unusable = dict((context or {}).get("unusable", {}))

    @property
    def unusable_entries(self) -> dict[str, str]:
        return self._unusable


ConfigSourceName = Literal["project", "user", "custom"]
#: Where a start takes a server from. ``auto_start``: only the list names it.
StartupSource = (
    ConfigSourceName | Literal["configured", "manifest", "auto_start", "provisioned"]
)


@dataclass(frozen=True)
class ModernPeerConfig:
    """The effective operator definition of the one modern downstream peer.

    Immutable. Built only by ``pmcp.config.modern`` from an operator source
    (user-scope config or ``-c``), never from a project file, manifest, peer
    or incoming request. The first five fields are the IF-M2 freeze;
    ``server_name`` and ``endpoint`` bind it to its configured entry.
    ``credential_ref`` names the operator environment variable holding the
    downstream credential, never the value. ``definition_id`` is a digest of
    every other field, so any change to the definition changes it.
    """

    origin: str
    revision: str
    route_allowlist: frozenset[str]
    credential_ref: str | None
    definition_id: str
    server_name: str
    #: The configured ``url``. Left out of ``repr``: a query string can carry
    #: a token.
    endpoint: str = dataclass_field(repr=False)


class ConfigSourceInfo(BaseModel):
    """Source metadata for a discovered MCP config file."""

    source: ConfigSourceName
    path: str
    exists: bool = False
    error: str | None = None


class EffectiveConfigEntry(BaseModel):
    """Effective per-server configuration and startup status."""

    name: str
    status: str
    startup_policy: Literal["eager", "lazy", "skipped", "unknown"]
    startup_source: str | None = None
    source: StartupSource | Literal["discovered"] | None = None
    source_path: str | None = None
    startup_skip_reason: str | None = None
    startup_env_var: str | None = None
    missing_env_vars: list[str] = Field(default_factory=list)
    auth_state: AuthState = "none"
    credential_reason: str | None = None
    configured: bool = False
    manifest: bool = False
    provisioned: bool = False
    discovered: bool = False
    diagnostics: list[str] = Field(default_factory=list)


class ConfigStatusOutput(BaseModel):
    """Output for effective configuration administration status."""

    entries: list[EffectiveConfigEntry]
    sources: list[ConfigSourceInfo] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)


class StartupPolicyDiagnostic(BaseModel):
    """Non-secret diagnostic for startup policy administration."""

    code: str
    message: str
    source: ConfigSourceName | None = None
    path: str | None = None
    server_name: str | None = None


class StartupPolicySource(BaseModel):
    """Persisted startup policy lists from one config source."""

    source: ConfigSourceName
    path: str
    exists: bool
    autoStart: list[str] = Field(default_factory=list)
    disableAutoStart: list[str] = Field(default_factory=list)
    error: str | None = None


class StartupPolicyOperation(GatewayArguments):
    """Input for previewing or applying autoStart mutations."""

    operation: Literal["add", "remove", "set"] = Field(
        description="Mutation to apply to the autoStart list"
    )
    names: list[str] = Field(
        default_factory=list, description="Server names the operation applies to"
    )
    source: ConfigSourceName | None = Field(
        default=None, description="Config source to edit (project, user, or custom)"
    )
    path: str | None = Field(
        default=None, description="Explicit config file path (overrides source)"
    )
    dry_run: bool = Field(default=True, description="Preview without writing")
    apply: bool = Field(
        default=False, description="Write the change (requires dry_run=false)"
    )


class StartupPolicyPreview(BaseModel):
    """Preview/apply result for a startup policy mutation."""

    ok: bool
    source: ConfigSourceName | None = None
    path: str | None = None
    changed: bool = False
    dry_run: bool = True
    before_autoStart: list[str] = Field(default_factory=list)
    after_autoStart: list[str] = Field(default_factory=list)
    diagnostics: list[StartupPolicyDiagnostic] = Field(default_factory=list)
    message: str
    #: True when a prior operator trust approval of the pre-write ``.mcp.json``
    #: was carried forward onto the exact bytes just written (#253). False when
    #: nothing was written, when the file was not previously approved, or when a
    #: checkout-resident store blocked the re-record (see the
    #: ``approval_not_carried_forward`` diagnostic).
    approval_carried_forward: bool = False
    next_step: str | None = None


class StartupPolicyOutput(BaseModel):
    """Read-only persisted startup policy output."""

    sources: list[StartupPolicySource]
    diagnostics: list[StartupPolicyDiagnostic] = Field(default_factory=list)


@dataclass(frozen=True)
class CredentialLookup:
    """How pmcp looked up the credential of a resolved server: names only.

    Recorded when the definition is resolved, so that a later start can look
    the credential up again without reading a definition again.
    """

    #: The store keys, in the order they were tried
    #: (``manifest.loader.credential_lookup_keys``).
    keys: tuple[str, ...]
    #: A tool call does not start the server without it.
    required: bool = False
    #: The provider check for a credential this lookup finds.
    auth_check: AuthCheck | None = None
    #: The child's variables that get the value, first the one the server
    #: reads. Empty: that variable is the last of ``keys``.
    env_vars: tuple[str, ...] = ()
    #: The npm package of a server that an agent found. Then each of
    #: ``env_vars`` gets the value stored for this package, and is needed.
    package: str | None = None

    @property
    def fills(self) -> tuple[str, ...]:
        return self.env_vars or self.keys[-1:]


@dataclass(frozen=True)
class CredentialFallback:
    """The operator's own overlay value for the variable a credential lookup
    fills: what the server gets once the lookup finds nothing.

    It may be a secret, so it is masked wherever it could be shown.
    """

    value: SecretStr
    #: The overlay that set it (``secret_refs.SOURCE_KINDS``).
    source: str


#: What a catalog server can do that its user may not expect. ``computer`` is
#: wide access to the files or the system of the computer pmcp runs on, to real
#: devices, or to a browser that can use the user's own logins.
RiskKind = Literal["send", "spend", "delete", "computer"]
RISK_KINDS: tuple[str, ...] = get_args(RiskKind)


@dataclass(frozen=True)
class ServerRisk:
    """The ``risk`` decision of one entry of pmcp's shipped manifest.

    An empty ``can`` is a decision too: somebody looked, and found nothing.
    """

    can: list[RiskKind]
    #: One sentence for the user. It starts with "It".
    why: str


class ResolvedServerConfig(BaseModel):
    """A server config resolved from a config file."""

    name: str
    source: Literal["project", "user", "custom", "manifest"]
    config: McpServerConfig
    #: Set when the server's credential lookup gave a typed failure
    #: (``credential_unavailable``; the value is the reason, e.g.
    #: ``store_unreadable``). Such an entry is kept so status, health and
    #: ``connect_server`` can report it, and is never started
    #: (Consiliency/pmcp#487, #342). Not serialized.
    credential_unavailable: str | None = Field(default=None, exclude=True)
    #: The provider check for the credential pmcp's own lookup gave this
    #: server (Consiliency/pmcp#487 plan 3.8): from pmcp's shipped manifest
    #: only, never from a config file. Not serialized.
    auth_check: AuthCheck | None = Field(default=None, exclude=True)
    #: Why an ``auth_check`` in this entry's config file was refused (always
    #: ``auth_check_not_allowed_here``). Not serialized.
    auth_check_refused: str | None = Field(default=None, exclude=True)
    #: What pmcp's shipped catalog says this server can do. ``None`` when the
    #: definition is not the catalog's own. `pmcp.provision_gate` refuses a
    #: start because of it until the user allows the server. It is not part of
    #: what makes two configs the same spawn. Not serialized.
    risk: ServerRisk | None = Field(default=None, exclude=True)
    #: Where each env value pmcp may resolve came from (plan 3.2.3):
    #: ``env key -> source kind`` (``secret_refs.SOURCE_KINDS``). A credential
    #: lookup's key always has an entry; an opted-in server's own-env keys do
    #: too. A key with no entry is never resolved (passed through verbatim);
    #: a reference whose source is not trusted is refused. Not serialized.
    credential_sources: dict[str, str] = Field(default_factory=dict, exclude=True)
    #: The lookup behind the credential, also when it found nothing. ``None``
    #: when pmcp looks up none for this server. Not serialized.
    credential_lookup: CredentialLookup | None = Field(default=None, exclude=True)
    #: What a stored credential took the place of. Not serialized or shown.
    credential_fallback: CredentialFallback | None = Field(
        default=None, exclude=True, repr=False
    )
    #: The server opted in to own-env resolution from an operator source
    #: (plan 3.2.4). Not serialized.
    resolve_secret_refs: bool = Field(default=False, exclude=True)
    #: Variables the child does not inherit from pmcp's environment, because
    #: their generic name may hold another service's key
    #: (``manifest.loader.withheld_env_vars``). A value in ``config.env`` is
    #: passed all the same. Not serialized.
    withheld_env: tuple[str, ...] = Field(default=(), exclude=True)
    #: The further variables that the catalog's entry lists for this server, which
    #: get their values in ``config.env`` (``config.loader.fill_further_vars``).
    #: ``True``: the server does not start without it. ``None``: the entry runs
    #: another program, which gets only what is exported. Not serialized.
    further_vars: dict[str, bool | None] = Field(default_factory=dict, exclude=True)
    #: A project's file says more about this server than its name, so the user's
    #: stored values of ``further_vars`` are not for it. Not serialized.
    project_decides: bool = Field(default=False, exclude=True)
    #: The user has arguments or variables of their own for it
    #: (``config.loader.has_own_settings``). Not serialized.
    own_settings: bool = Field(default=False, exclude=True)
    #: Which of its variables the user's own overlay sets. They count as stored if
    #: a project decides (``manifest.loader.users_overlay_vars``). Not serialized.
    overlay_vars: frozenset[str] = Field(default=frozenset(), exclude=True)
    #: The ``further_vars`` that have a value which this server does not get, and
    #: why (never the value). Not serialized.
    unused_vars: dict[str, str] = Field(default_factory=dict, exclude=True)
    #: An agent found and registered this server: its process inherits no key
    #: (``env_store.sanitized_subprocess_env``). Not serialized.
    found: bool = Field(default=False, exclude=True)

    @property
    def of_project(self) -> bool:
        """Does a project's ``.mcp.json`` or overlay say what this server runs?"""
        return self.source == "project" or self.project_decides

    #: The variable of the server's own key when an argument is ``${NAME}`` of it:
    #: the spawn puts the value there (``manifest.installer.spawn_argv``), and
    #: ``config.args`` keeps the name. Not serialized.
    key_argument: str | None = Field(default=None, exclude=True)
    # Loader-derived authority bound to this effective operator definition.
    trust_tool_hints: bool = Field(default=False, exclude=True, strict=True)
    #: This entry's modern-peer opt-in, parsed by the loader from an operator
    #: source only (``pmcp.config.modern``). Not serialized.
    modern_definition: ModernPeerConfig | None = Field(default=None, exclude=True)
    #: The fixed reason an operator source's ``modern`` block on this entry
    #: was refused. A refused block still counts as an opt-in claim, so it
    #: can never leave a sibling definition enabled. Not serialized.
    modern_refusal: str | None = Field(default=None, exclude=True)


# === Registry Types ===


class RiskHint(str, Enum):
    """Risk level hint for tools."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


class ServerStatusEnum(str, Enum):
    """Server connection status."""

    ONLINE = "online"
    OFFLINE = "offline"
    CONNECTING = "connecting"
    ERROR = "error"
    LAZY = "lazy"  # Registered but not yet connected (on-demand)


class RequestState(str, Enum):
    """State of a pending request."""

    PENDING = "pending"  # Awaiting response
    ACTIVE = "active"  # Received partial output (heartbeat)
    STALLED = "stalled"  # No heartbeat for threshold period
    COMPLETED = "completed"  # Successfully resolved
    CANCELLED = "cancelled"  # User cancelled
    TIMEOUT = "timeout"  # Hard timeout reached


TaskSupportMode = Literal["forbidden", "optional", "required"]
McpTaskStatus = Literal[
    "working",
    "input_required",
    "completed",
    "failed",
    "cancelled",
]


class ToolInfo(BaseModel):
    """Internal tool information."""

    tool_id: str  # Normalized: server_name::tool_name
    server_name: str
    tool_name: str
    title: str | None = None
    description: str
    short_description: str  # Truncated for catalog
    input_schema: dict[str, Any]
    icons: list[dict[str, Any]] | None = None
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] | None = None
    execution: dict[str, Any] | None = None
    schema_dialect: str = "https://json-schema.org/draft/2020-12/schema"
    raw_metadata: dict[str, Any] | None = None
    tags: list[str]
    risk_hint: RiskHint  # Raw inference; flooring happens only at discovery.
    risk_hint_source: Literal["server", "heuristic", "unknown"] = "unknown"
    risk_hint_trusted: bool = False
    risk_hint_basis: Literal["server", "heuristic", "operator"] = "heuristic"


class ResourceInfo(BaseModel):
    """Internal resource information."""

    resource_id: str  # Normalized: server_name::uri
    server_name: str
    uri: str
    name: str | None = None
    title: str | None = None
    description: str | None = None
    mime_type: str | None = None
    # The size in bytes the server declared, when it declared a usable one
    # (a nonnegative integer). Never computed or defaulted here.
    size: int | None = None
    icons: list[dict[str, Any]] | None = None
    annotations: dict[str, Any] | None = None
    raw_metadata: dict[str, Any] | None = None


class PromptArgumentInfo(BaseModel):
    """Prompt argument information."""

    name: str
    title: str | None = None
    description: str | None = None
    required: bool = False
    raw_metadata: dict[str, Any] | None = None


class PromptInfo(BaseModel):
    """Internal prompt information."""

    prompt_id: str  # Normalized: server_name::name
    server_name: str
    name: str
    title: str | None = None
    description: str | None = None
    arguments: list[PromptArgumentInfo] | None = None
    icons: list[dict[str, Any]] | None = None
    annotations: dict[str, Any] | None = None
    raw_metadata: dict[str, Any] | None = None


#: The steps of starting a local server.
StartupPhase = Literal["spawn", "initialize", "list"]


class ServerStatus(BaseModel):
    """Status of a connected server."""

    name: str
    status: ServerStatusEnum
    tool_count: int
    resource_count: int = 0
    prompt_count: int = 0
    protocol_version: str | None = None
    server_capabilities: dict[str, Any] | None = None
    last_error: str | None = None
    #: Where the last start of a local server failed; None when it did not, or
    #: was refused before it began (Consiliency/pmcp#302).
    startup_phase: StartupPhase | None = None
    #: What to do when a remote server refused the connection, or pmcp a start. pmcp's
    #: own words, set only where it raises `ConnectionRefused` or gets `NpxStartError`.
    refusal_advice: str | None = None
    #: That refusal was HTTP 401 or 403: it asks for another login.
    login_refused: bool = False
    #: It was started without exported keys that pmcp's catalog does not list for it.
    keys_left_out: bool = False
    last_connected_at: float | None = None
    # Health monitoring fields
    pending_request_count: int = 0  # Number of in-flight requests
    last_activity_at: float | None = None  # Last heartbeat from server
    avg_response_time_ms: float | None = None  # Rolling average response time


_INT64_MAX = 2**63 - 1

#: Stands in for a downstream task value pmcp cannot use. The downstream
#: parser also passes it for a hint the downstream sent as JSON `null`.
UNUSABLE_TASK_VALUE: Any = object()
_UNUSABLE = UNUSABLE_TASK_VALUE


def _usable_wire_task_ttl(value: Any) -> Any:
    """A downstream ``ttl`` in milliseconds: a non-bool integer in [0, int64],
    or a finite whole-number float there (``300000.0``: JSON Schema calls it an
    integer too)."""
    if type(value) is float and math.isfinite(value) and value.is_integer():
        value = int(value)
    if type(value) is int and 0 <= value <= _INT64_MAX:
        return value
    return _UNUSABLE


def _usable_task_ttl(value: Any) -> Any:
    """A ``ttl`` in seconds, as pmcp holds it: a non-bool, finite number in
    [0, int64 / 1000] -- any value the wire check above accepts, divided by
    1000 (Consiliency/pmcp#330)."""
    if type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError:
            return _UNUSABLE
        if math.isfinite(number) and 0 <= number <= _INT64_MAX / MS_PER_SECOND:
            return number
    return _UNUSABLE


def _usable_poll_interval(value: Any) -> Any:
    """A non-bool, finite number greater than 0."""
    if type(value) in (int, float):
        try:
            number = float(value)
        except OverflowError:
            return _UNUSABLE
        if math.isfinite(number) and number > 0:
            return number
    return _UNUSABLE


def _usable_task_timestamp(value: Any) -> Any:
    """Epoch seconds from a finite number, a numeric string or an ISO 8601
    string; a datetime as is."""
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, bool):
        return _UNUSABLE
    if isinstance(value, int | float):
        try:
            number = float(value)
        except OverflowError:
            return _UNUSABLE
        return number if math.isfinite(number) else _UNUSABLE
    if isinstance(value, str):
        candidate = value.strip()
        if not candidate:
            # sent, but empty: unusable, not "not sent" (Consiliency/pmcp#298)
            return _UNUSABLE
        try:
            number = float(candidate)
        except ValueError:
            pass
        else:
            return number if math.isfinite(number) else _UNUSABLE
        if candidate.endswith("Z"):
            candidate = f"{candidate[:-1]}+00:00"
        try:
            # Through the parse helper (Consiliency/pmcp#297): its failure
            # is value-free; the value itself is dropped, as main drops it.
            return parse_timestamp(candidate, source="task timestamp").timestamp()
        except (ValueError, OverflowError, OSError):
            return _UNUSABLE
    return _UNUSABLE


def _usable_task_status(value: Any) -> Any:
    """Any non-blank string: unknown future statuses are kept (the tenant
    contract); a blank one says nothing and is unusable."""
    return value if isinstance(value, str) and value.strip() else _UNUSABLE


_TASK_HINT_CHECKS: dict[str, Any] = {
    "status": _usable_task_status,
    "created_at": _usable_task_timestamp,
    "updated_at": _usable_task_timestamp,
    "ttl": _usable_task_ttl,
    "poll_interval": _usable_poll_interval,
}


#: The checks a downstream value gets AS SENT, before any conversion: the
#: durations are checked in the wire's milliseconds (Consiliency/pmcp#330).
_WIRE_TASK_HINT_CHECKS: dict[str, Any] = {
    **_TASK_HINT_CHECKS,
    "ttl": _usable_wire_task_ttl,
}


#: Task fields MCP carries in milliseconds and pmcp holds in seconds.
_TASK_DURATIONS = frozenset({"ttl", "poll_interval"})


def _wire_duration_seconds(name: str, value: Any) -> Any:
    """A downstream duration in milliseconds as seconds, or ``None`` (not sent)
    or ``_UNUSABLE``. Checked twice: in milliseconds as sent (the
    Consiliency/pmcp#298 rule), then in seconds after division, so a value
    that underflows to 0 s is unusable here, not later (Consiliency/pmcp#330)."""
    if value is None:
        return None
    usable = _WIRE_TASK_HINT_CHECKS[name](value)
    if usable is _UNUSABLE:
        return _UNUSABLE
    return _TASK_HINT_CHECKS[name](usable / MS_PER_SECOND)


def task_hint_is_usable(name: str, value: Any) -> bool:
    """Whether wire value ``value`` passes the check for task field ``name`` --
    for the downstream parser choosing among a field's wire aliases. A duration
    is judged as pmcp will hold it, in seconds after conversion, so an alias
    that underflows to 0 s does not hide a usable one (Consiliency/pmcp#330)."""
    if value is None:
        return False
    if name in _TASK_DURATIONS:
        seconds = _wire_duration_seconds(name, value)
        return seconds is not None and seconds is not _UNUSABLE
    return _WIRE_TASK_HINT_CHECKS[name](value) is not _UNUSABLE


def task_seconds_to_wire(seconds: int | float) -> int | float:
    """The one outbound conversion (Consiliency/pmcp#330): a caller's
    ``task.ttl`` / ``task.poll_interval`` in seconds, as the milliseconds MCP
    2025-11-25 puts on the wire. Exact for an integer ``ttl``; the caller-side
    bound (``MAX_TASK_SECONDS``) keeps the result within I-JSON."""
    return seconds * MS_PER_SECOND


def task_duration_from_wire(name: str, value: Any) -> Any:
    """The one inbound conversion (Consiliency/pmcp#330): a downstream
    ``ttl`` / ``pollInterval`` / ``poll_interval`` in milliseconds, checked in
    milliseconds (the Consiliency/pmcp#298 rule), as float seconds.

    ``None`` (not sent; for ``ttl`` also a sent ``null``, MCP's "unlimited")
    stays ``None``. A value the wire check refuses, one that divides to a value
    the seconds check refuses, and the parser's ``UNUSABLE_TASK_VALUE`` come
    back as ``UNUSABLE_TASK_VALUE`` for the model to report as unusable."""
    return _wire_duration_seconds(name, value)


class McpTaskInfo(BaseModel):
    """Public view of a downstream MCP task.

    A downstream value pmcp cannot use is reported as ``None`` and its field
    is named in ``unusable_fields`` (Consiliency/pmcp#298). So a ``None``
    ``ttl`` not named there keeps the MCP meaning "unlimited", and one named
    there means the downstream sent something pmcp could not read. Nothing is
    refused: refusing would fail a call whose task the downstream had already
    created, and pmcp only reports these values.
    """

    task_id: str
    status: McpTaskStatus | str | None = None
    status_message: str | None = None
    created_at: float | None = None
    updated_at: float | None = None
    #: Seconds. The downstream sends milliseconds; ``raw`` keeps them as sent
    #: (Consiliency/pmcp#330).
    ttl: float | None = None
    #: Seconds, as ``ttl``.
    poll_interval: float | None = None
    unusable_fields: list[str] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _drop_unusable_hints(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        unusable = out.get("unusable_fields")
        dropped = (
            {name for name in unusable if isinstance(name, str)}
            if isinstance(unusable, list)
            else set()
        )
        for name, check in _TASK_HINT_CHECKS.items():
            value = out.get(name)
            if value is None:
                continue
            usable = check(value)
            if usable is _UNUSABLE:
                out[name] = None
                dropped.add(name)
            else:
                out[name] = usable
        if dropped or "unusable_fields" in out:
            # Only the known field names, in table order: value-free by
            # construction, whatever a caller of the model passed in.
            out["unusable_fields"] = [n for n in _TASK_HINT_CHECKS if n in dropped]
        return out


class McpTaskRecord(McpTaskInfo):
    """Transient task registry record tracked by PMCP."""

    server_name: str
    tool_id: str | None = None
    local_request_id: str | None = None
    requestor_context: dict[str, Any] | None = None
    #: The order in which pmcp last recorded this task (not public): the
    #: eviction key. pmcp's own sequence, so neither a downstream's clock nor
    #: pmcp's wall clock can reorder it (Consiliency/pmcp#298, R3-N4).
    _recorded_order: int = PrivateAttr(default=0)
    #: The `ManagedClient.connection_id` of the connection this record came
    #: from (not public). A task request derived from the record is sent only
    #: on that same connection (Consiliency/pmcp#338, rev 5). None for a
    #: record no connection made (tests that seed the registry directly).
    _connection_id: int | None = PrivateAttr(default=None)


class TaskMetadataInput(GatewayArguments):
    """Task metadata for task-augmented tool invocation."""

    enabled: bool = Field(
        default=True,
        description=(
            "Run as an MCP task. The call fails if the tool or server does not "
            "support tasks; false, or no `task`, is a normal call"
        ),
    )
    metadata: dict[str, Any] | None = Field(
        default=None, description="Opaque task metadata forwarded downstream"
    )
    ttl: int | None = Field(
        default=None,
        # [1, 2**53 - 1] (Consiliency/pmcp#298): a zero or negative retention is
        # meaningless, and the value is forwarded downstream as the MCP
        # `TaskMetadata.ttl` integer, which a JavaScript peer reads as a double
        # -- above 2**53 - 1 it is no longer the integer the caller sent. The
        # bound also keeps the gate and the model agreeing on floats outside
        # int64 (Consiliency/pmcp#236). Seconds, sent downstream as
        # milliseconds, so the bound is 2**53 - 1 ms (Consiliency/pmcp#330).
        ge=1,
        le=MAX_TASK_SECONDS,
        description=(
            "Requested task TTL in seconds (sent to the downstream server in "
            "milliseconds)"
        ),
    )
    poll_interval: float | None = Field(
        default=None,
        # finite and positive, both sides bounded (Consiliency/pmcp#298): NaN and
        # +-Infinity are not JSON numbers, and an unbounded float lets a JSON
        # integer of |n| >= 2**1024 - 2**970 past the gate to a model that
        # cannot hold it. `allow_inf_nan` is not projected into the schema;
        # the gate's validator refuses non-finite numbers itself.
        # Seconds, sent downstream as milliseconds (Consiliency/pmcp#330).
        gt=0,
        le=MAX_TASK_SECONDS,
        allow_inf_nan=False,
        description=(
            "Seconds between task status polls (sent to the downstream server "
            "in milliseconds)"
        ),
    )
    requestor_context: dict[str, Any] | None = Field(
        default=None, description="Opaque requestor context forwarded downstream"
    )


class TasksListInput(GatewayArguments):
    """Input for gateway.tasks_list."""

    server_name: str | None = Field(default=None, description="Optional server filter")
    cursor: str | None = Field(
        default=None,
        description="Downstream pagination cursor; use it together with server_name",
    )
    requestor_context: dict[str, Any] | None = Field(
        default=None, description="Opaque requestor context forwarded downstream"
    )


class TasksListOutput(BaseModel):
    """Output for gateway.tasks_list."""

    ok: bool
    tasks: list[McpTaskInfo] = Field(default_factory=list)
    next_cursor: str | None = None
    errors: list[str] | None = None


class TasksGetInput(GatewayArguments):
    """Input for gateway.tasks_get."""

    server_name: str = Field(min_length=1, description="Server that owns the task")
    task_id: str = Field(min_length=1, description="Opaque downstream task ID")
    requestor_context: dict[str, Any] | None = Field(
        default=None, description="Opaque requestor context forwarded downstream"
    )


class TasksGetOutput(BaseModel):
    """Output for gateway.tasks_get."""

    ok: bool
    task: McpTaskInfo | None = None
    errors: list[str] | None = None


class TasksResultInput(GatewayArguments):
    """Input for gateway.tasks_result."""

    server_name: str = Field(min_length=1, description="Server that owns the task")
    task_id: str = Field(min_length=1, description="Opaque downstream task ID")
    options: InvokeOptions | None = Field(
        default=None,
        description=(
            "Output redaction and truncation options; timeout_ms is ignored here"
        ),
    )
    requestor_context: dict[str, Any] | None = Field(
        default=None, description="Opaque requestor context forwarded downstream"
    )


class TasksResultOutput(BaseModel):
    """Output for gateway.tasks_result."""

    ok: bool
    task: McpTaskInfo | None = None
    result: Any | None = None
    truncated: bool = False
    summary: str | None = None
    raw_size_estimate: int = 0
    errors: list[str] | None = None


class TasksCancelInput(GatewayArguments):
    """Input for gateway.tasks_cancel."""

    server_name: str = Field(min_length=1, description="Server that owns the task")
    task_id: str = Field(min_length=1, description="Opaque downstream task ID")
    force: bool = Field(
        default=False,
        description=(
            "Passed as force in the downstream tasks/cancel request; PMCP "
            "applies no health check of its own"
        ),
    )
    requestor_context: dict[str, Any] | None = Field(
        default=None, description="Opaque requestor context forwarded downstream"
    )


class TasksCancelOutput(BaseModel):
    """Output for gateway.tasks_cancel."""

    ok: bool
    task: McpTaskInfo | None = None
    status: str
    message: str
    errors: list[str] | None = None


# === Gateway Tool Input/Output Types ===


class CatalogFilters(GatewayArguments):
    """Filters for catalog search."""

    server: str | None = Field(
        default=None, description="Filter to tools from a specific server"
    )
    tags: list[str] | None = Field(
        default=None, description="Filter to tools with any of these tags"
    )
    risk_max: Literal["low", "medium", "high"] | None = Field(
        default=None,
        description=(
            "Maximum risk level to include; tools of unknown risk are left out "
            "whenever this is set"
        ),
    )


class CatalogSearchInput(GatewayArguments):
    """Input for gateway.catalog_search."""

    query: str | None = Field(
        default=None,
        description="Search query to match against tool names, descriptions, and tags",
    )
    filters: CatalogFilters | None = Field(
        default=None, description="Narrow results by server, tags, or risk level"
    )
    limit: int = Field(
        default=20, ge=1, le=100, description="Maximum number of results to return"
    )
    include_offline: bool = Field(
        default=False,
        description=(
            "Also include cached tools of offline servers and, with a query, "
            "manifest servers never started (manifest_candidates)"
        ),
    )


class CapabilityCard(BaseModel):
    """Compact tool representation for catalog results."""

    tool_id: str
    server: str
    tool_name: str
    title: str | None = None
    short_description: str
    tags: list[str]
    availability: Literal["online", "offline"]
    risk_hint: str
    risk_hint_source: Literal["server", "heuristic", "unknown"] = "unknown"
    risk_hint_trusted: bool = False
    risk_hint_basis: Literal["server", "heuristic", "operator"] = "heuristic"
    icons: list[dict[str, Any]] | None = None
    execution: dict[str, Any] | None = None
    schema_dialect: str | None = None
    code_hint: str | None = (
        None  # L1: Ultra-terse code pattern hint (e.g., "loop", "filter")
    )


class CLIHint(BaseModel):
    """Compact CLI discovery hint."""

    name: str
    description: str
    available: bool
    path: str | None = None
    check_command: list[str] = Field(default_factory=list)
    help_command: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    prefer_mcp_for: list[str] = Field(default_factory=list)
    reason: str | None = None


class CatalogSearchOutput(BaseModel):
    """Output for gateway.catalog_search."""

    results: list[CapabilityCard]
    total_available: int
    truncated: bool
    cli_hints: list[CLIHint] = Field(default_factory=list)
    registry_candidates: list[CapabilityCandidate] = Field(default_factory=list)
    # Manifest-provisionable servers that match the query but have never been
    # started (no cached tools). Surfaced when include_offline=True so agents can
    # provision the exact server instead of falling back to web search (#78).
    manifest_candidates: list[CapabilityCandidate] = Field(default_factory=list)


class DescribeInput(GatewayArguments):
    """Input for gateway.describe."""

    tool_id: str = Field(
        min_length=1, description='The tool ID in format "server_name::tool_name"'
    )


class ArgInfo(BaseModel):
    """Argument information for schema card."""

    name: str
    type: str
    required: bool
    short_description: str
    examples: list[Any] | None = None
    # Compact one-level summary of a nested array item / object shape, when the
    # arg is an array or object (None for scalars). For an array-of-objects:
    # {"type": "object", "required": [...], "properties": {name: type, ...}};
    # for an object: {"required": [...], "properties": {name: type, ...}};
    # for an array-of-scalars: {"type": "<item type>"}. Not full JSON Schema.
    item_schema: dict[str, Any] | None = None


class InvokeTemplate(BaseModel):
    """Template for invoking a tool via gateway.invoke."""

    tool_id: str
    arguments: dict[str, str]  # arg_name -> description placeholder


class SchemaCard(BaseModel):
    """Detailed tool information for describe output."""

    risk_hint: str = "unknown"
    risk_hint_source: Literal["server", "heuristic", "unknown"] = "unknown"
    risk_hint_trusted: bool = False
    risk_hint_basis: Literal["server", "heuristic", "operator"] = "heuristic"

    server: str
    tool_name: str
    title: str | None = None
    description: str
    icons: list[dict[str, Any]] | None = None
    args: list[ArgInfo]
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] | None = None
    execution: dict[str, Any] | None = None
    schema_dialect: str | None = None
    constraints: list[str] | None = None
    safety_notes: list[str] | None = None
    # Direct invocation template
    invoke_as: str = "gateway.invoke"
    invoke_template: InvokeTemplate | None = None
    # L2: Minimal code example (3-4 lines, opt-in via guidance config)
    code_snippet: str | None = None
    feedback_hint: str | None = None


class InvokeOptions(GatewayArguments):
    """Options for tool invocation."""

    timeout_ms: int = Field(
        default=30000,
        ge=1000,
        le=300000,
        description=(
            "How long the server may stay silent, in milliseconds; not a limit "
            "on the whole call"
        ),
    )
    max_output_chars: int | None = Field(
        default=None,
        ge=100,
        le=100000,
        description=(
            "Limit the result to 4 times this many UTF-8 bytes. "
            "The policy's max_output_bytes ceiling still applies."
        ),
    )
    redact_secrets: bool | None = Field(
        default=None,
        description=(
            "Redact text that looks like a secret. Left out, task results are "
            "redacted and plain results are not; false turns it off for a task "
            "result too. Values pmcp resolved from 1Password references are "
            "always redacted; other keys are not"
        ),
    )


class InvokeInput(GatewayArguments):
    """Input for gateway.invoke.

    Trace context is read from four spellings, together, by
    ``GatewayTools._extract_trace_context``: ``_meta``, ``meta``,
    ``trace_context`` and ``traceContext``. Each is a field, so each is
    accepted here and advertised.
    """

    tool_id: str = Field(
        min_length=1, description='The tool ID in format "server_name::tool_name"'
    )
    arguments: dict[str, Any] = Field(
        default_factory=dict,
        description="Arguments to pass to the tool (must match tool schema)",
    )
    task: TaskMetadataInput | None = Field(
        default=None, description="Run as an MCP task (long-running invocation)"
    )
    options: InvokeOptions | None = Field(
        default=None, description="Timeout, output truncation, and redaction options"
    )
    trace_context: TraceContextInfo | None = Field(
        default=None, description="Trace context forwarded to the downstream server"
    )
    request_meta: dict[str, Any] | None = Field(
        default=None,
        alias="_meta",
        description="Request metadata; trace context keys are forwarded downstream",
    )
    meta: dict[str, Any] | None = Field(
        default=None, description="Another spelling of _meta"
    )
    trace_context_camel: dict[str, Any] | None = Field(
        default=None,
        alias="traceContext",
        description="Another spelling of trace_context",
    )
    run_correlation_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description=(
            "Scoped-advisor run correlation ID; send all three correlation "
            "fields or none (letters, digits and ._:- only)"
        ),
    )
    seat_correlation_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description=(
            "Scoped-advisor seat correlation ID; same rules as run_correlation_id"
        ),
    )
    evidence_label_digest: str | None = Field(
        default=None,
        # the lengths pin what the pattern means in both regex dialects: the
        # gate's Python `$` also matches before a final newline, pydantic's
        # Rust `$` does not (Consiliency/pmcp#236, board round 3)
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description=(
            "SHA-256 digest of the caller evidence label; required with the two "
            "correlation IDs"
        ),
    )

    @field_validator("run_correlation_id", "seat_correlation_id")
    @classmethod
    def _validate_correlation_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value) is None:
            raise argument_error(CORRELATION_ID_CHARSET)
        return value

    @model_validator(mode="after")
    def _reject_partial_scoped_correlation(self) -> "InvokeInput":
        values = (
            self.run_correlation_id,
            self.seat_correlation_id,
            self.evidence_label_digest,
        )
        if any(value is not None for value in values) and not all(
            value is not None for value in values
        ):
            raise argument_error(SCOPED_CORRELATION_INCOMPLETE)
        return self


class InvokeOutput(BaseModel):
    """Output for gateway.invoke."""

    tool_id: str
    ok: bool
    result: Any | None = None
    task: McpTaskInfo | None = None
    truncated: bool
    summary: str | None = None
    raw_size_estimate: int
    errors: list[str] | None = None
    feedback_hint: str | None = None
    missing_env_vars: list[str] = Field(default_factory=list)
    auth_state: AuthState = "none"
    next_step: str | None = None
    #: ``server_not_allowed``: the user has not turned this server on. Only they
    #: may run ``approve_command``.
    refusal_reason: str | None = None
    approve_command: str | None = None
    auth_methods: list[str] | None = None
    auth_metadata: AuthMetadataInfo | None = None
    auth_challenge: AuthChallengeInfo | None = None
    url_elicitations: list[UrlElicitationInfo] | None = None


class RefreshInput(GatewayArguments):
    """Input for gateway.refresh."""

    source: Literal["claude_config", "custom"] | None = Field(
        default=None,
        description="Ignored; every config source is always reloaded",
    )
    reason: str | None = Field(
        default=None, description="Reason for refresh (for logging)"
    )
    force: bool = Field(
        default=False,
        description="Cancel pending requests and active MCP tasks before refreshing",
    )


class RefreshOutput(BaseModel):
    """Output for gateway.refresh."""

    ok: bool
    servers_seen: int
    servers_online: int
    tools_indexed: int
    revision_id: str
    errors: list[str] | None = None
    pending_requests_seen: int = 0
    pending_requests_cancelled: int = 0
    pending_requests_refused: int = 0
    pending_requests_remaining: int = 0
    mcp_tasks_seen: int = 0
    mcp_tasks_cancelled: int = 0
    mcp_tasks_refused: int = 0
    mcp_tasks_remaining: int = 0


class ConnectServerInput(GatewayArguments):
    """Input for gateway.connect_server."""

    server_name: str = Field(min_length=1, description="Name of the server to connect")


class DisconnectServerInput(GatewayArguments):
    """Input for gateway.disconnect_server."""

    server_name: str = Field(
        min_length=1, description="Name of the server to disconnect"
    )
    force: bool = Field(
        default=False,
        description=(
            "Cancel this server's pending requests and active MCP tasks before "
            "disconnecting"
        ),
    )


class RestartServerInput(GatewayArguments):
    """Input for gateway.restart_server."""

    server_name: str = Field(min_length=1, description="Name of the server to restart")
    force: bool = Field(
        default=False,
        description=(
            "Cancel this server's pending requests and active MCP tasks before "
            "restarting"
        ),
    )


class LifecycleServerOutput(BaseModel):
    """Output for gateway server lifecycle controls."""

    ok: bool
    server: str
    action: Literal["connect", "disconnect", "restart"]
    prior_status: str
    new_status: str
    cancelled_request_count: int = 0
    active_task_count: int = 0
    # Active MCP tasks the server confirmed cancelled, and those pmcp let go
    # without that (Consiliency/pmcp#349). An empty answer to the cancel, or one
    # without a readable task, confirms nothing: the task counts as skipped.
    cancelled_task_count: int = 0
    skipped_task_count: int = 0
    message: str
    errors: list[str] | None = None
    missing_env_vars: list[str] = Field(default_factory=list)
    auth_state: AuthState = "none"
    credential_reason: str | None = None
    next_step: str | None = None
    #: ``server_not_allowed``: the user has not turned this server on. Only they
    #: may run ``approve_command``.
    refusal_reason: str | None = None
    approve_command: str | None = None
    auth_methods: list[str] | None = None
    auth_metadata: AuthMetadataInfo | None = None
    auth_challenge: AuthChallengeInfo | None = None
    url_elicitations: list[UrlElicitationInfo] | None = None


class ServerHealthInfo(BaseModel):
    """Server info in health output."""

    name: str
    status: str
    tool_count: int
    protocol_version: str | None = None
    server_capabilities: dict[str, Any] | None = None
    error: str | None = None
    startup_policy: Literal["eager", "lazy", "skipped", "unknown"] | None = None
    startup_source: str | None = None
    startup_skip_reason: str | None = None
    startup_env_var: str | None = None
    missing_env_vars: list[str] = Field(default_factory=list)
    auth_state: AuthState = "none"
    credential_reason: str | None = None
    next_step: str | None = None
    auth_methods: list[str] | None = None
    auth_metadata: AuthMetadataInfo | None = None
    auth_challenge: AuthChallengeInfo | None = None
    url_elicitations: list[UrlElicitationInfo] | None = None


class HealthOutput(BaseModel):
    """Output for gateway.health."""

    revision_id: str
    servers: list[ServerHealthInfo]
    last_refresh_ts: float
    gateway_diagnostics: GatewayDiagnosticsInfo | None = None
    audit_events: list[GatewayAuditEvent] | None = None


# === Pending Request Monitoring Types ===


class ListPendingInput(GatewayArguments):
    """Input for gateway.list_pending."""

    server: str | None = Field(
        default=None,
        description="Filter to pending requests on a specific server (optional)",
    )


class PendingRequestInfo(BaseModel):
    """Public view of a pending request."""

    request_id: str  # Global unique ID (server::local_id)
    server_name: str
    tool_id: str
    started_at_iso: str  # ISO timestamp
    elapsed_seconds: float
    timeout_ms: int
    state: str  # RequestState value
    last_heartbeat_seconds_ago: float
    task_id: str | None = None
    task_status: str | None = None


class ListPendingOutput(BaseModel):
    """Output for gateway.list_pending."""

    requests: list[PendingRequestInfo]
    total_pending: int


class CancelInput(GatewayArguments):
    """Input for gateway.cancel."""

    request_id: str = Field(
        min_length=1,
        description='Request ID in format "server_name::local_id" from gateway.list_pending',
    )
    force: bool = Field(
        default=False,
        description="Force cancel even if request is healthy (has recent heartbeat)",
    )


class CancelOutput(BaseModel):
    """Output for gateway.cancel."""

    #: The id cancelled, or null when it was rejected for its format
    #: (Consiliency/pmcp#297): a rejected value is not copied back.
    request_id: str | None
    status: str  # "cancelled", "not_found", "already_complete", "refused"
    message: str
    was_stalled: bool  # True if request had no recent heartbeat
    elapsed_seconds: float | None = None


# === Policy Types ===


class ServerPolicy(BaseModel):
    """Server allow/deny policy."""

    allowlist: list[str] = Field(default_factory=list)
    denylist: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid")


class ToolPolicy(BaseModel):
    """Tool allow/deny policy."""

    allowlist: list[str] = Field(default_factory=list)  # Glob patterns
    denylist: list[str] = Field(default_factory=list)  # Glob patterns

    model_config = ConfigDict(extra="forbid")


class ResourcePolicy(BaseModel):
    """Resource allow/deny policy."""

    allowlist: list[str] = Field(default_factory=list)  # Glob patterns (server::uri)
    denylist: list[str] = Field(default_factory=list)  # Glob patterns

    model_config = ConfigDict(extra="forbid")


class PromptPolicy(BaseModel):
    """Prompt allow/deny policy."""

    allowlist: list[str] = Field(default_factory=list)  # Glob patterns (server::name)
    denylist: list[str] = Field(default_factory=list)  # Glob patterns

    model_config = ConfigDict(extra="forbid")


def _reject_version(entry: str) -> str:
    if version_separator_index(entry) != -1 or re.search(r"[<>=;]", entry):
        # Fixed text: the entry is the operator's own value, and the error's
        # path names it by its place in the list (Consiliency/pmcp#297 rev 20).
        raise argument_error(PACKAGE_PATTERN_VERSIONED)
    return entry


#: A glob that is matched against a package's name.
_PackagePattern = Annotated[str, AfterValidator(_reject_version)]


class PackagePolicy(BaseModel):
    """Package allow/deny policy, matched against a resolved package NAME.

    Unlike the other sections this one is tri-state (see
    `PolicyManager.evaluate_package_policy`): an allowlist match grants, a
    denylist match denies, and a package in neither list is *unspecified* --
    which a caller must treat as not approved, never as allowed.

    Entries are name globs (`@acme/*`, `*-mcp`). A version-qualified entry such
    as `pkg@1.2.3` or `pkg==1.2.3` is rejected rather than accepted: globs match the name alone,
    so it would match nothing, and a denylist entry that silently never matches
    is a denial that fails open.
    """

    allowlist: list[_PackagePattern] = Field(default_factory=list)
    denylist: list[_PackagePattern] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid")


class LimitsPolicy(BaseModel):
    """Resource limits policy.

    **`max_tools_per_server` is bounded at `ge=1`, and could not be until
    #202.** A zero limit indexes no tools, and #175 item 3 first proposed
    rejecting it here -- then withdrew the proposal as a security regression.
    At the time `PolicyManager._load_policy(..., fatal=False)` -- the
    auto-discovery path -- discarded any validation failure and left the default
    allow-all `GatewayPolicy` in place, so a bound here would have made a policy
    file containing `max_tools_per_server: 0` schema-invalid and silently thrown
    away **the whole file** -- allowlist, denylist, limits and redaction all
    reverting to permissive. #202 made a discovered policy that parses but fails
    validation terminate startup, so a bound can no longer quietly unrestrict
    anything, and #207 added this one.

    That history is kept because the hazard is not obvious from the code: any
    future tightening of this schema is safe only for as long as #202's
    fail-closed behaviour holds. Note also that `ClientManager.__init__`'s
    `max_tools_per_server` parameter is a separate, deliberately unbounded axis
    -- see its `< 1` guard in `pmcp.client.manager`.
    """

    max_tools_per_server: int = Field(default=100, ge=1)
    max_output_bytes: int = 50000  # 50KB
    max_output_tokens: int = 4000

    model_config = ConfigDict(extra="forbid")


class RedactionPolicy(BaseModel):
    """Secret redaction policy."""

    patterns: list[str] = Field(default_factory=list)  # Regex patterns

    model_config = ConfigDict(extra="forbid")


class GatewayPolicy(BaseModel):
    """Complete gateway policy."""

    servers: ServerPolicy = Field(default_factory=ServerPolicy)
    gateway_tools: ToolPolicy = Field(default_factory=ToolPolicy)
    tools: ToolPolicy = Field(default_factory=ToolPolicy)
    resources: ResourcePolicy = Field(default_factory=ResourcePolicy)
    prompts: PromptPolicy = Field(default_factory=PromptPolicy)
    packages: PackagePolicy = Field(default_factory=PackagePolicy)
    limits: LimitsPolicy = Field(default_factory=LimitsPolicy)
    redaction: RedactionPolicy = Field(default_factory=RedactionPolicy)

    model_config = ConfigDict(extra="forbid")


# === Capability Request Types ===


class CapabilityRequestInput(GatewayArguments):
    """Input for gateway.request_capability."""

    query: str = Field(
        min_length=1,
        description="Natural language description of the capability needed (e.g., 'I need to scrape a website', 'browser automation')",
    )
    available_clis: list[str] | None = Field(
        default=None,
        description="Optional: CLIs known to be available in the environment",
    )


class CLIResolution(BaseModel):
    """CLI alternative resolution details."""

    name: str
    path: str | None = None
    description: str | None = None
    available: bool | None = None
    check_command: list[str] | None = None
    help_command: list[str] | None = None
    help_output: str | None = None
    examples: list[str] | None = None
    prefer_mcp_for: list[str] | None = None
    reason: str | None = None


class CapabilityCandidate(BaseModel):
    """A single capability candidate from the capability matcher."""

    name: str
    candidate_type: Literal["cli", "server"]
    relevance_score: float = Field(ge=0.0, le=1.0)
    reasoning: str
    requires_api_key: bool = False
    api_key_available: bool = False  # True if key found in .env
    env_var: str | None = None
    env_instructions: str | None = None
    # Status hints
    is_installed: bool = False  # True if CLI is installed or server is running
    is_running: bool = False  # True if server is already connected
    # The server is off until its user runs approve_command in a terminal
    needs_user_approval: bool = False
    approve_command: str | None = None
    source: Literal["manifest", "configured", "registry"] | None = None
    transport: str | None = None
    url: str | None = None
    remote_headers: list[str] = Field(default_factory=list)
    package: str | None = None
    registry_type: str | None = None  # Which registry has `package`, if known
    server_card_url: str | None = None
    protected_resource_metadata_url: str | None = None
    authorization_server_metadata_url: str | None = None
    declared_scopes: list[str] = Field(default_factory=list)
    declared_capabilities: list[str] = Field(default_factory=list)
    # Machine-readable next-action metadata (issue #78). Lets an agent act on a
    # candidate without knowing the gateway's magic tool names. Defaults keep
    # existing consumers (e.g. registry/category candidates) unchanged.
    provisionable: bool = False  # True if gateway.provision can install/start it
    provision_tool: str | None = None  # e.g. "gateway.provision"
    request_capability_tool: str | None = None  # e.g. "gateway.request_capability"
    auth_tool: str | None = None  # e.g. "gateway.auth_connect"


class CapabilityMatchResponse(BaseModel):
    """Response from gateway.request_capability with ranked candidates."""

    candidates: list[CapabilityCandidate]
    recommendation: str
    # Convenience: top candidate details
    top_candidate: CapabilityCandidate | None = None


class CapabilityResolution(BaseModel):
    """Result of capability resolution (legacy single-result mode)."""

    status: Literal[
        "use_cli",  # CLI available - use via Bash
        "available",  # MCP server already running with matching tools
        "provisioned",  # MCP server was installed and started
        "needs_api_key",  # MCP server exists but needs API key
        "not_available",  # No matching capability found
        "candidates",  # Single explicit match - call gateway.provision
        "pick_from_category",  # Multiple options in a category - caller should choose
    ]
    message: str

    # For candidates / pick_from_category status
    candidates: list[CapabilityCandidate] | None = None
    recommendation: str | None = None
    category_name: str | None = None  # Set when status="pick_from_category"

    # For use_cli status
    cli: CLIResolution | None = None

    # For available/provisioned status
    server: str | None = None
    new_tools: list[CapabilityCard] | None = None

    # For needs_api_key status
    env_var: str | None = None
    env_path: str | None = None
    env_instructions: str | None = None

    # For not_available status
    logged_for_discovery: bool = False
    search_guidance: str | None = None


class SearchRegistryPackage(BaseModel):
    """One package a registry entry lists, and the registry that has it."""

    package: str
    registry_type: str | None = None


class SearchRegistryResult(BaseModel):
    """A single result from the MCP registry search."""

    name: str
    package: str
    # Which registry has `package`: npm, pypi, oci and so on. None for a remote
    # server, and for a package whose type the MCP Registry does not give; "npm
    # on another server" for an npm package that npmjs.org does not serve.
    registry_type: str | None = None
    # Every package of the entry; `package` is its first npm one, if any.
    packages: list[SearchRegistryPackage] = Field(default_factory=list)
    description: str
    transport: str | None = None
    env_vars: list[str] = Field(default_factory=list)
    url: str | None = None
    remotes: list[dict[str, Any]] = Field(default_factory=list)
    remote_headers: list[str] = Field(default_factory=list)
    registry_status: str | None = None
    is_latest: bool | None = None
    server_card_url: str | None = None
    protected_resource_metadata_url: str | None = None
    authorization_server_metadata_url: str | None = None
    declared_scopes: list[str] = Field(default_factory=list)
    declared_capabilities: list[str] = Field(default_factory=list)
    diagnostics: list[str] = Field(default_factory=list)


class SearchRegistryInput(GatewayArguments):
    """Input for gateway.search_registry."""

    query: str = Field(
        min_length=1,
        description=(
            "One to five words that a server's name can contain, for example "
            "'weather'. They are sent to the MCP Registry"
        ),
    )
    limit: int = Field(
        default=5, ge=1, le=20, description="Maximum number of results to return"
    )


class SearchRegistryOutput(BaseModel):
    """Output for gateway.search_registry."""

    query: str
    results: list[SearchRegistryResult]
    # The words of `query` chosen for the search and sent to the registry.
    searched_words: list[str] = Field(default_factory=list)
    # True if a limit cut the results or not all of `query` was searched for;
    # `note` says which, and also when the registry could not be read.
    truncated: bool = False
    note: str | None = None
    next_step: str


class RegisterDiscoveredServerInput(GatewayArguments):
    """Input for gateway.register_discovered_server."""

    package: str = Field(
        min_length=1,
        description="npm package identifier (e.g. '@modelcontextprotocol/server-github')",
    )
    registry_type: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "The registry_type of the search result the package comes from. "
            "Only 'npm' can be registered"
        ),
    )
    server_name: str = Field(
        min_length=1,
        description="Logical name for this server (e.g. 'github') used with gateway.connect_server",
    )
    env_vars: list[Annotated[str, Field(max_length=100)]] = Field(
        default_factory=list,
        max_length=20,
        description=(
            "Required credential variable names (e.g. "
            "['GITHUB_PERSONAL_ACCESS_TOKEN']). Each must end in _TOKEN, _KEY, "
            "_SECRET(S), _PASSWORD, _CREDENTIAL(S), _PAT, _DSN or _AUTH; any "
            "other name refuses the registration. Names starting with NODE_, "
            "NPM_CONFIG_, YARN_, PNPM_, BUN_, COREPACK_ or PMCP_ are refused too. "
            "The user approves these names, at most 20. The server starts only when a value "
            "for each of them is stored for this package; keys stored for other "
            "servers do not count"
        ),
    )
    description: str = Field(
        default="", description="Short description of the server's purpose"
    )

    @field_validator("package")
    @classmethod
    def _validate_package(cls, value: str) -> str:
        if not is_valid_package_name(value):
            raise argument_error(PACKAGE_NAME_INVALID)
        return value


class RegisterDiscoveredServerOutput(BaseModel):
    """Output for gateway.register_discovered_server."""

    ok: bool
    server_name: str
    registered: bool
    message: str
    # Exact list-argv command that starting the server will execute, so the
    # caller can confirm it first.
    install_command: list[str] | None = None
    next_step: str | None = None


class ProvisionInput(GatewayArguments):
    """Input for gateway.provision - install and start a specific server."""

    server_name: str = Field(
        min_length=1,
        description="Name of the server to provision (from the manifest or your config)",
    )


class ProvisionOutput(BaseModel):
    """Output from gateway.provision."""

    ok: bool
    server: str
    message: str
    # Job tracking for async installs
    job_id: str | None = None
    status: Literal["already_running", "started", "complete", "failed"] = "complete"
    # Tools (only populated when status is already_running or complete)
    new_tools: list[CapabilityCard] | None = None
    # If provisioning failed due to API key requirement
    needs_api_key: bool = False
    env_var: str | None = None
    env_instructions: str | None = None
    auth_required: bool = False
    auth_mode: Literal["api_key", "url_elicitation", "unknown"] | None = None
    auth_methods: list[str] | None = None
    alternative_env_vars: list[str] | None = None
    missing_env_vars: list[str] = Field(default_factory=list)
    auth_state: AuthState = "none"
    credential_reason: str | None = None
    next_step: str | None = None
    #: ``server_not_allowed``: the user has not turned this server on. Only they
    #: may run ``approve_command``.
    refusal_reason: str | None = None
    approve_command: str | None = None
    auth_metadata: AuthMetadataInfo | None = None
    auth_challenge: AuthChallengeInfo | None = None
    url_elicitations: list[UrlElicitationInfo] | None = None
    feedback_hint: str | None = None


FeedbackSubmissionOutcome = Literal[
    "created", "refused", "not_dispatched", "dispatched_unconfirmed"
]


class SubmitFeedbackInput(GatewayArguments):
    """Input for gateway.submit_feedback."""

    title: str = Field(min_length=8, max_length=160, description="Issue title")
    description: str = Field(
        min_length=1, description="Issue details (technical data only)"
    )
    issue_type: Literal["bug", "feature_request"] = Field(
        default="bug", description="Kind of issue to file"
    )
    subordinate_server: str | None = Field(
        default=None, description="Subordinate MCP server involved (if known)"
    )
    failed_tool_call: str | None = Field(
        default=None, description="Specific failed tool call (if known)"
    )
    confirm_submission: bool = Field(
        default=False, description="Set true only after user confirms submission"
    )


class SubmitFeedbackOutput(BaseModel):
    """Output for gateway.submit_feedback."""

    ok: bool
    submitted: bool
    repository: str
    repository_visibility: Literal["public", "private", "unknown"] = "unknown"
    issue_title: str
    issue_body: str
    issue_url: str | None = None
    issue_number: int | None = None
    authenticated: bool = False
    warning: str | None = None
    message: str
    # What became of an attempted submission, when one was attempted. `None`
    # means none was: a preview, or a refusal before any network call. The
    # distinction `submitted` cannot carry is `dispatched_unconfirmed` -- the
    # request left, the response never arrived, so the issue may exist.
    submission_outcome: FeedbackSubmissionOutcome | None = None


class UpdateServerInput(GatewayArguments):
    """Input for gateway.update_server."""

    server_name: str = Field(min_length=1, description="Name of server to update")
    force: bool = Field(
        default=False,
        description=(
            "Restart the server even if it has pending requests or active MCP "
            "tasks, cancelling them. Mirrors gateway.restart_server's force flag."
        ),
    )


class UpdateServerOutput(BaseModel):
    """Output for gateway.update_server."""

    ok: bool
    server: str
    package_type: Literal["npm", "pypi", "cargo", "docker", "unknown"]
    package_name: str | None = None
    refreshed: bool = False
    # Whether the server was actually restarted onto the new package. Distinct
    # from `refreshed`: gateway.refresh()'s diff-based reconcile deliberately
    # leaves a server whose command/args are unchanged connected and running
    # (see _refresh_config_unchanged), so a version-only update never
    # respawns the process through refresh() alone -- only an explicit
    # restart does.
    restarted: bool = False
    latest_version: str | None = None
    cancelled_request_count: int = 0
    cancelled_task_count: int = 0
    skipped_task_count: int = 0
    message: str
    #: ``server_not_allowed``: the user has not turned this server on. Only they
    #: may run ``approve_command``.
    refusal_reason: str | None = None
    approve_command: str | None = None
    # Set only when the server's manifest entry carries a version pin that
    # pmcp itself materialised into the argv that runs (Consiliency/pmcp#294
    # piece 1): the validated exact version, so `pmcp update` can say
    # [PINNED] instead of [FAILED]. None for every other refusal.
    pinned_version: str | None = None


class AuthConnectInput(GatewayArguments):
    """Input for gateway.auth_connect - save auth credentials for a server."""

    server_name: str = Field(
        min_length=1, description="Server name that needs authentication"
    )
    credential: str | None = Field(
        default=None,
        min_length=1,
        description="API key, token, or subscription credential to store",
    )
    env_var: str | None = Field(
        default=None,
        description=(
            "Environment variable to store it under. Needed only when the server "
            "declares none, or was registered with more than one; a different name "
            "is refused"
        ),
    )
    scope: Literal["user", "project"] = Field(
        default="user", description="Where to store the credential"
    )
    auth_mode: Literal["api_key", "url_elicitation"] = Field(
        default="api_key",
        description="API-key storage or URL-mode elicitation acknowledgement",
    )
    elicitation_id: str | None = Field(
        default=None, description="URL-mode elicitation identifier"
    )
    elicitation_url: str | None = Field(
        default=None, description="Sanitized URL-mode elicitation URL"
    )
    consent_acknowledged: bool = Field(
        default=False,
        description="Acknowledge that the out-of-band URL flow was completed",
    )


class AuthConnectOutput(BaseModel):
    """Output from gateway.auth_connect."""

    ok: bool
    server: str
    message: str
    env_var: str | None = None
    env_path: str | None = None
    next_step: str | None = None
    #: Set while the user has not turned the server on. Only they may run it.
    approve_command: str | None = None
    auth_state: AuthState = "none"
    url_elicitation: UrlElicitationInfo | None = None


class ProvisionStatusInput(GatewayArguments):
    """Input for gateway.provision_status - check job progress."""

    job_id: str = Field(
        min_length=1, description="Job ID from gateway.provision response"
    )


class ProvisionJobStatus(BaseModel):
    """Output from gateway.provision_status."""

    job_id: str
    server: str
    status: Literal[
        "pending",
        "installing",
        "server_ready",
        "complete",
        "failed",
        "timeout",
        "not_found",
    ]
    progress: int = Field(ge=0, le=100, description="Progress percentage 0-100")
    message: str
    output_tail: list[str] = Field(
        default_factory=list, description="Last 5 lines of output"
    )
    elapsed_seconds: float = 0.0
    # Only populated when status is complete
    new_tools: list[CapabilityCard] | None = None
    error: str | None = None


class SyncEnvironmentInput(GatewayArguments):
    """Input for gateway.sync_environment."""

    platform: Literal["mac", "wsl", "linux", "windows"] | None = Field(
        default=None, description="Override detected platform (optional)"
    )
    detected_clis: list[str] | None = Field(
        default=None, description="Override detected CLIs (optional)"
    )


class SyncEnvironmentOutput(BaseModel):
    """Output for gateway.sync_environment."""

    platform: str
    detected_clis: list[str]
    message: str


# === Pre-built Descriptions Types ===


class PrebuiltToolInfo(BaseModel):
    """Serializable tool info for description cache."""

    name: str
    description: str
    short_description: str
    tags: list[str]
    risk_hint: str  # Raw "low", "medium", "high"; never persist a strict floor.
    risk_hint_source: Literal["server", "heuristic", "unknown"] = "unknown"

    @field_validator("risk_hint_source", mode="before")
    @classmethod
    def _inference_source_only(cls, value: Any) -> str:
        # Cache files cannot manufacture operator authority. Old/forged sources
        # remain usable as unverified inference instead of dropping the cache.
        return value if value in ("server", "heuristic") else "unknown"


class GeneratedServerDescriptions(BaseModel):
    """Pre-generated descriptions for a single server."""

    package: str  # e.g., "@playwright/mcp"
    # Ecosystem the package name belongs to, e.g. "npm". A bare name cannot
    # express package identity -- npm `foo` and pypi `foo` are different
    # packages that both produce orderable release versions -- so the identity
    # gate needs the type. `None` means the entry never recorded one (every
    # cache written before this field existed), which reads as unknown and
    # therefore forces a refresh.
    package_type: str | None = None
    version: str  # Package version when generated
    generated_at: str  # ISO timestamp
    capability_summary: str  # L1: For MCP instructions
    tools: list[PrebuiltToolInfo]  # L2: Tool cards


class DescriptionsCache(BaseModel):
    """Structure of .mcp-gateway/descriptions.yaml cache file."""

    generated_at: str  # ISO timestamp
    gateway_version: str
    servers: dict[str, GeneratedServerDescriptions]
