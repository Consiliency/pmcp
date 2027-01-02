# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 9.0.x   | ✅ Active  |
| 8.2.x   | ❌ No longer supported; upgrade to 9.0.x |
| 8.1.x   | ❌ No longer supported; upgrade to 9.0.x |
| 8.0.x   | ❌ No longer supported; upgrade to 9.0.x |
| 7.1.x   | ❌ No longer supported; upgrade to 9.0.x |
| 7.0.x   | ❌ No longer supported; upgrade to 9.0.x |
| 6.0.x   | ❌ No longer supported; upgrade to 9.0.x |
| 5.0.x   | ❌ No longer supported; upgrade to 9.0.x |
| 4.0.x   | ❌ No longer supported; upgrade to 9.0.x |
| 3.0.x – 3.1.x | ❌ No longer supported; upgrade to 9.0.x |
| 2.0.x – 2.7.x | ❌ No longer supported; upgrade to 9.0.x |
| 1.22.x  | ✅ Security fixes only |
| < 1.22  | ❌ No longer supported |

3.0.0 is the release that implements the v13 trust boundary described below.
Several things 2.7.x accepted are refused from 3.0.0 on, among them unapproved
project configuration files, unapproved discovered packages and non-canonical
auth URLs; the CHANGELOG's *Upgrade notes* for 3.0.0 list them all.

2.0.0 is a breaking release: `GET /mcp` is retired (405) and the
`PMCP_KEEPALIVE_MAX_SECONDS` lifetime cap is removed with no replacement by
design. See the CHANGELOG before upgrading. 1.22.x receives security fixes
only; it is the last 1.x line and is pinned to `mcp` 1.x, which no longer
receives upstream releases.

To upgrade from 8.x to 9.0, follow [MIGRATING.md](MIGRATING.md): it covers who
is affected and how to roll back to 8.2.0. From 9.0.0 on, a server that runs a
package of pmcp's catalog inherits only the exported keys that the catalog lists
for it or that the `env` of its entry names. The
[README](README.md#exported-keys-and-the-servers-of-the-catalog) says which servers
these are. Every other server still inherits what you export, within the limits below.

To upgrade from 8.1 to 8.2, follow the
[8.1 → 8.2 guide](MIGRATING.md#upgrading-from-81-to-82) in the same file: it covers who
is affected and how to roll back to 8.1.0. From 8.2.0 on, an exported variable
whose name ends in `_HEADERS`, `_PW` or `_CREDS` looks like a key too. So the two
kinds of servers that do not inherit such variables start without it, within the
[same limits](README.md#exported-keys-beside-a-projects-address) as before: one
whose address may come from a project's `.env` files, and one that an agent
registered. In 8.2, every other server still inherits it.

To upgrade from 8.0 to 8.1, follow the
[8.0 → 8.1 guide](MIGRATING.md#upgrading-from-80-to-81) in the same file: it covers who
is affected and how to roll back to 8.0.0. From 8.1.0 on, a server whose address
may come from a project's `.env` files does not inherit exported variables that
look like a key, apart from those that its catalog entry names and those of the
package managers, such as `NPM_TOKEN`; a server without a `cwd` that npm is told
to fetch, with `-y` or by a version, takes no npm settings, packages or programs
from the directory pmcp runs in; and no program inherits pmcp's own tokens. The
[README](README.md#exported-keys-beside-a-projects-address) has the exact limits
of the first, and [what npm reads](README.md#adding-custom-servers).

To upgrade from 7.x to 8.0, follow the
[7.x → 8.0 guide](MIGRATING.md#upgrading-from-7x-to-80) in the same file: it covers each
breaking change, how to verify the fix, and how to roll back to 7.1.0. 8.0.0
needs Python 3.12 or newer; on an older Python, the upgrade commands stay on the
last 7.x, which gets no more fixes. From 8.0.0 on, a project's `.env` files give
a server for which the user has settings or an exported key of their own its key
and nothing else.

To upgrade from 7.0 to 7.1, follow the
[7.0 → 7.1 guide](MIGRATING.md#upgrading-from-70-to-71) in the same file: it covers who
is affected and how to roll back to 7.0.0. From 7.1.0 on, a server that a
project configures gets no variable that only the user's own manifest overlay
sets, and a project's overlay changes nothing about a server in the user's own
config files. The upgrade is recommended if you use project files.

To upgrade from 6.x to 7.0, follow the
[6.x → 7.0 guide](MIGRATING.md#upgrading-from-6x-to-70) in the same file: it
covers each breaking change, how to verify the fix, and how to roll back to 6.0.0. From
7.0.0 on, a local server that a project configures gets its key from that
project or from the environment, not from the user's own store. The upgrade is
recommended if you use project files.

To upgrade from 5.x to 6.0, follow the
[5.x → 6.0 guide](MIGRATING.md#upgrading-from-5x-to-60) in the same file: it
covers each breaking change and how to roll back to 5.0.0.

To upgrade from 4.x to 5.0, follow the
[4.x → 5.0 guide](MIGRATING.md#upgrading-from-4x-to-50) in the same file: it
covers each breaking change and how to roll back to 4.0.1. From
5.0.0 on, catalog servers that can send, spend, delete or reach widely into the
computer stay off until the user allows them, and a gateway over HTTP without a
login serves only the computer it runs on.

To upgrade from 3.x to 4.0, follow the archived
[3.x → 4.0 guide](docs/migrating-3.x-to-4.0.md): it covers each breaking
change, how to verify the fix, and how to roll back to 3.1.0. 4.0.0
binds each resource-server HTTP session to one verified principal and refuses
tokens without the selected principal claim (`--principal-claim`, default
`sub`).

To upgrade from 2.x to 3.0, follow the archived
[2.x → 3.0 guide](docs/migrating-2.x-to-3.0.md): it covers each breaking
change, how to verify the fix, and how to roll back to 2.7.3.

## Threat Model

PMCP is a local-first MCP gateway. Its default security posture assumes:

- **Bind address**: `127.0.0.1` (loopback only). The HTTP port is not exposed to external
  networks unless you explicitly bind to `0.0.0.0` or place it behind a reverse proxy.
- **Requests without a login**: a gateway without an auth mode serves `/mcp` only for
  requests addressed to this computer (`localhost`, `127.0.0.0/8`, `[::1]`) or to a host the
  operator lists with `--allowed-origin`. This is not a login: whoever can reach the port
  can address a request that way. Set an auth mode before you let others reach it.
- **Trust boundary**: processes running on the same host as PMCP are trusted. Remote clients
  (via reverse proxy) are untrusted and must present a valid Bearer token when
  `shared-secret` or `resource-server` auth is configured.
- **TLS**: PMCP does not terminate TLS. For any network exposure, terminate TLS at a reverse
  proxy (nginx, Caddy) and proxy to `127.0.0.1:3344`. See the README for example configs.

### What PMCP protects against (when correctly configured)

- Resource origin confusion: a resource URI resolves to exactly one downstream
  server. A URI several servers list is read only through its qualified
  `pmcp://resource/<server>/<uri>` form and never by first match; a downstream
  URI in the gateway's own `pmcp:` scheme is listed and read only wrapped as
  the listing server's URI, so a server cannot redirect a read to another
  server or to the gateway's guidance resource; returned content is stamped
  with the server that served it. Both the `servers` and the `resources`
  policy are checked on the resolved origin before any read is dispatched,
  and a read never starts or reconnects a server. `resources/list` omits
  every resource of a server the `servers` policy denies. A URI that exactly
  one server lists, outside the `pmcp:` scheme, is listed and returned on its
  content unchanged, so clients that hold such a URI keep working.
- Registered secrets in binary resources: a blob is forwarded byte-identical
  or the whole response is refused with a fixed reason code, after a bounded
  scan that runs off the event loop. The limits are constants: 64 content
  items, 8 MiB of base64 text, 6 MiB of decoded bytes, 64 MiB of scan work,
  4096 registered secret forms and 1 MiB of them. The largest response the
  size limits admit costs 15 MiB of scan work, so the work limit is a
  backstop. A transport limit applies before these: a stdio
  response line over `PMCP_STDIO_READ_LIMIT` (10 MiB by default), or a remote
  server's event over `PMCP_MAX_SSE_EVENT_SIZE_BYTES` (1 MiB by default),
  fails as a transport error. pmcp applies the second limit only to
  streamable HTTP. The opt-in modern downstream peer
  has its own fixed limits (1 MiB per event or JSON body, 4 MiB per response).
  Elsewhere only a limit of the SDK or its HTTP library, if any, applies. The `Resource read refused:
  <reason>` text carries no URI, content or secret value.
- File-transfer metadata on resources: the
  `_meta["io.modelcontextprotocol/files"]` entry is removed from listed
  resources, read results and content items before redaction, logging or
  forwarding. Any other `_meta` entry is forwarded as given or withheld
  whole, never rewritten.
- Unauthenticated tool invocations via Bearer token guard on `/mcp`, once a
  token or an auth mode is configured (without one, HTTP auth is off, and only requests
  addressed to this computer or a listed host are served)
- Running without the operator's policy by mistake: a user-scoped or explicitly named
  policy file that cannot be read or parsed stops the start, and a running gateway keeps
  the policy it started with
- AS-issued access tokens in `resource-server` mode via JWKS signature,
  issuer, expiry, not-before, and audience validation. The audience is bound to
  the operator-configured canonical resource URI (`resource_server_audience`,
  per RFC 8707) and is never derived from the request Host header. Signatures
  are only accepted for `RS256` and `ES256` (an application that embeds PMCP
  can pass another list); the token's own `alg` header is never trusted. The mode
  fails closed at startup without an issuer, JWKS URL, and audience, and the
  JWKS URL must be `https` and is rejected when its host is a non-public IP
  literal or a loopback name (`localhost`, any `*.localhost`, `localhost6`,
  `ip6-localhost`), when the host is not in canonical form
  (for example a trailing dot, non-ASCII characters, a legacy numeric address
  or an IPv6 zone id), or when the URL contains a backslash or a
  non-printable character (see the DNS-name limitation below). JWKS is fetched asynchronously and
  cached so validation never blocks the event loop; an unreachable JWKS endpoint,
  or a key set with no usable keys, returns `503` while an invalid or
  wrong-audience token returns `401`. The fetch is bounded by a total timeout,
  and a failed refresh is shared across the requests waiting on it through a
  short backoff, so the last of them waits about one timeout, not one per
  request. Refreshes forced by an unknown `kid` are limited to one per 10 s,
  so an unauthenticated caller cannot cause one outbound JWKS fetch per request. The
  protected-resource metadata `resource` is likewise operator-configured
  (`resource_server_audience`, else `/mcp` on the configured metadata URL's origin) and
  never derived from the request Host header. The metadata URL itself, when
  derived in resource-server mode, comes from the configured audience only and
  must pass the public auth URL rule; the issuers it advertises must equal the
  validating issuer exactly (v14 C4).
- Timing oracle attacks on token comparison (`hmac.compare_digest`)
- Request floods via per-source-IP sliding-window rate limiting on `/mcp`,
  when `--rate-limit` / `PMCP_RATE_LIMIT` is set (default 0, unlimited). The
  limit counts requests that passed the login, so use a long random token.
- Oversized payloads causing OOM (a body over 10 MiB gets `413`, by its
  `Content-Length` or counted as it is read)
- Hanging downstream tools consuming connections indefinitely. Every `/mcp`
  POST **except** `subscriptions/listen` is bounded by two timers, and they are
  different numbers:
  - The **control timeout** (`--request-timeout` / `PMCP_REQUEST_TIMEOUT`,
    default 60 s) bounds reading the request body and then, timed from the end
    of that read, the wait for the request to start being served. A request
    that has not started by then gets `504`. It does **not** end a request that
    has started.
  - The **absolute cap** bounds a request that has started: the larger of
    `PMCP_REQUEST_CEILING_MS` (default 600 s) and the control timeout, timed
    from the end of the body read. 5 s after the cap the request's handler is
    cancelled and the request is answered with a JSON-RPC error; 5 s after
    that the gateway closes the connection if the request is still open; and
    it waits at most 5 s more for work that ignores its cancellation before
    it stops waiting for it.

  With the defaults one request therefore holds its connection for at most
  60 s of body read plus 600 + 5 + 5 + 5 = 615 s, where it used to be 60 s
  plus 60 s. Two cases are held for that longer time and used to end at 60 s:
  a request whose answer never reaches it (for example a handshake-era request
  whose JSON-RPC id a later request on the same session reuses while it is in
  flight) and a client that stops reading its response. A handshake-era
  request answered over SSE counts as started at once, because its response
  headers are sent before it is dispatched, so the control timeout never ends
  one. An operator who needs a tight bound on how long a request can hold a
  connection lowers `PMCP_REQUEST_CEILING_MS`; the cap is never lower than
  `--request-timeout`. `subscriptions/listen` is a long-lived stream by
  design; see "Known limitations" below for what bounds it instead.
- Unbounded long-lived streams on `/mcp` (`PMCP_MAX_LISTEN_STREAMS`, default
  64, bounds concurrent `subscriptions/listen` subscriptions; retired GET's
  pre-session keep-alive concurrency cap is this guard's one-for-one
  predecessor)
- Multiple gateway instances fighting over resources (singleton lock: `fcntl`,
  or `msvcrt` on Windows)
- Reconnect storms from crashing downstream servers (per-server reconnect flag)
- **Unilateral credential relaxation**: a manifest server's `requires_api_key`
  can only be relaxed by a variable the entry itself names in
  `api_key_optional_when` — an overlay's `server_env` can supply that variable's
  value, but cannot make a credential optional unless the entry already
  declared it relaxable. An overlay's `servers:` entry replaces the whole
  entry, its credential rules included. A remote (`url`) server is never
  relaxed. A server also cannot name its own
  credential as its relaxer. Every unset, malformed, self-referencing, or
  placeholder (`${VAR}`) relaxer value fails closed and the credential stays
  required (Consiliency/pmcp#114).
- **Mutable CI dependencies**: every GitHub Action this repository runs — in
  `.github/workflows/` and in the local composite action under
  `.github/actions/` — is pinned to a full commit SHA with the release named in
  a trailing comment (`owner/action@<sha> # vX.Y.Z`). A tag or branch is
  mutable: whoever controls the action's repository controls what runs with
  the job's permissions, and the release workflow holds `id-token: write` for
  PyPI trusted publishing. `scripts/check_workflows.py` fails CI on any remote
  `uses:` that is not in that form, and on any change to the release
  workflow's exact action set; Dependabot maintains the pins, including a
  dedicated entry for the composite action's directory
  ([#217](https://github.com/Consiliency/pmcp/issues/217)).

### Known limitations

- **Binary resource contents**: a `resources/read` blob, and binary data in a
  prompt (image, audio or an embedded resource's blob), is scanned for the
  registered secret values (the service-account token and every value an
  `op://` reference resolved to) in two representations, its base64 text and
  its decoded bytes, against the UTF-8 encoding of each value and of its
  JSON-escaped forms. A value in any other encoding (base64 of the value
  inside the blob, a different escaping, compressed or encrypted content, a
  value split across items) is **not** detected. Pattern-based redaction is
  not applied to blobs at all. Binary data returned by a *tool call* (image
  and other content inside `gateway.invoke` output) is not scanned in decoded
  form; it gets only the string redaction (see "Redaction" below) and truncation
  of tool output.
- **Unlisted resources can be read**: a server-qualified URI is authorized by
  policy, not by `resources/list`. With the default policy (empty `servers`
  and `resources` lists) it can name any URI at any known server that is
  online, listed or not, so a resource missing from the listing is not
  protected from being read. Deny the server, or allowlist exact
  `server::uri` IDs, to restrict reads. A `resources` deny pattern that could
  match a server also refuses every unlisted read of that server.
- **Resource policy matches URI text**: `resources` allow and deny patterns
  are globs over the `server::uri` text as the read spells it. URIs are not
  normalized. A deny pattern therefore also refuses every read of a resource
  the server does not list, on each server the pattern could match, so another
  spelling of a denied resource (`file:///./x`, `file:////x`,
  `file://localhost/x`, a percent-encoded character) is refused unless the
  server lists that spelling itself. Allow patterns get no such protection: a
  `*` in an allowlist entry also matches `..` segments, so
  `A::file:///public/*` admits `file:///public/../private.txt` through a
  qualified URI. Denying the server, or allowlisting exact IDs without a
  wildcard, are the strictest controls.
- **Resource text** gets exact-value redaction of registered secrets, the
  output size cap and the patterns the policy's `redaction.patterns` lists.
  The built-in redaction rules of tool output (the default patterns and the
  fixed credential rules) are not applied to it: with no pattern configured,
  a secret that is not a registered value passes through a text resource
  unchanged. Text is not delivered byte-exact, and resource directory methods
  are not provided.
- **Prompts**: a prompt with an embedded resource that the `resources` policy
  would refuse in `resources/read`, listed or not, is refused as a whole, and
  the error does not name the resource. A resource link is passed on, so it can
  show the name and URI of a resource that `resources/list` hides; reading it is
  checked. Prompt text gets exact-value redaction of registered secrets and the
  patterns the policy's `redaction.patterns` lists, and, like resource text, not
  the built-in rules. The patterns are not applied to URIs, MIME types,
  annotations or `_meta`. Prompt text is not cut at the output size cap.
- **Tool results**: an embedded resource in the `content` of a tool result, or of
  a task's result, that the `resources` policy would refuse in `resources/read`
  is replaced by a text without its URI or content. The call itself does not
  fail. The policy looks where a tool result can be: in the answer, in its
  `result` or `task`, also as JSON text. It also looks at a single object as
  `content` and at a list as the result, but not at other malformed shapes, such
  as one content item in place of the result.
  `structuredContent`, and text in which a tool repeats a resource, are
  **not** covered: the gateway cannot tell which resource they come from. A
  resource link is passed on, as in a prompt. Deny the tool or the server to
  keep such content from clients.
- **`Unknown resource: <uri>`** repeats the URI the caller sent. It is the one
  resource failure pmcp words itself that carries a URI, and that URI is the
  caller's own. A server's own error message is passed on to a handshake-era
  client, with registered secrets redacted, and may name a URI.
- **Resource metadata** (`_meta`, `icons`, `annotations`, `size`) is forwarded
  as the server declared it, apart from the removed Files entry and `_meta`
  entries withheld whole (a registered value occurs in one, it holds the
  Files key at any level, it is nested too deep to check, or it is not plain
  JSON data). The gateway does not validate what a host does with it (for
  example a UI resource's content-security metadata).

- **1Password secret references** (Consiliency/pmcp#487): the service-account
  token is read from a file with descriptor, owner and mode checks and is
  given only to pmcp's own `op` process; resolved values reach only the child
  they were resolved for, and that server's own provider when pmcp's shipped
  manifest declares an `auth_check` for it (next item). This protects against secrets being inherited,
  logged or returned, and against repository or agent inputs choosing vault
  items. It is **not** a sandbox against a hostile process running as the
  same user, which can read the token file directly. Exact-value redaction
  covers raw and JSON-escaped forms only; a value a downstream server
  transforms (base64, split across messages) is not redacted. Windows is
  unsupported (`platform_unsupported`). A reference in a remote header is
  refused, not resolved. An agent-registered (discovered) server never
  receives a resolved reference, whatever store holds it; it receives only
  plain values that are stored for its npm package (C-47). Whether it may start at all is decided by
  the policy's `servers` and `packages` rules and by the controls that C-01,
  C-02 and C-05 below describe.
  `pmcp secrets migrate-op` and `pmcp secrets set NAME op://...` ask the gateway
  URL's `/health` whether the gateway resolves references, and do not
  authenticate the answer: another process on that port can answer it
  (Consiliency/pmcp#501). They send it no credential, and name the URL they asked
  in their results and refusals. A wrong answer can make a name unusable until it is
  restored; it does not disclose a value. While HTTP auth is off, `/health` also
  lists, to requests addressed to this computer or a listed host, credential
  variable names (never values): those remote servers use in headers, stored ones
  that arrived from the environment, and ones the environment or `~/.env` answers
  instead of the store. `migrate-op --backup` leaves a 0600
  copy of the plain values for you to delete. The user store's writer lock
  excludes pmcp's own writers only: an editor or another program that does not
  take it is not covered, and a process of the same user can hold it (writers
  then refuse with `store_locked`). On Windows there is no such lock.

- **Provider credential checks** (Consiliency/pmcp#487): for a server whose
  shipped manifest entry declares an `auth_check` (Bright Data), pmcp sends the
  credential that server was started with to the pinned HTTPS host and path, in
  a header, after the spawn. Only pmcp's shipped manifest can declare one: an
  overlay, a config file, an agent registration and a tool argument are refused
  (`auth_check_not_allowed_here`). The request is a direct connection with the
  certificate and host name verified against `certifi`'s roots; redirects are
  not followed, and proxy, CA and key-log environment variables are not read.
  Only the response's status is used, and no credential, header or response
  body is logged or reported. A plain checked value is not registered for
  exact-value redaction (only resolved references and the token are), so a
  value from a repository file cannot rewrite another server's output. At most
  four preparation threads (name lookups) exist at once. Name resolution is
  the host's own: a resolver that lies gets a connection, and TLS verification
  stops it there. An operator who edits the installed package's own files is
  outside this boundary.

- **The auth-URL host check filters IP literals only**: a public auth metadata
  or JWKS URL is rejected when its host is a non-public IP literal — private,
  CGNAT, link-local, loopback, multicast, site-local or unspecified, including
  IPv4 addresses embedded in IPv6 literals (RFC 4291 mapped and compatible,
  RFC 6052 NAT64 including the local-use `64:ff9b:1::/48`, the IPv4-translated
  `::ffff:0:0:0/96`, RFC 3056 6to4, RFC 4380 Teredo, RFC 5214 ISATAP), and an
  IPv6 host must itself be public as well. Legacy numeric forms such as
  `2852039166` or `0177.0.0.1` are refused outright as non-canonical, whatever
  address they name. **A DNS name is accepted
  without being resolved**, so a name pointing at an internal address is not
  caught. PMCP does not resolve names deliberately: a lookup is
  TOCTOU-vulnerable and is not SSRF defence without connection-time IP pinning.
  What it does instead is stop claiming otherwise — **a server-supplied URL is
  relayed unverified and presented as such**, via
  `UrlElicitationInfo.url_verified`, `AuthMetadataInfo.verified_urls` (it names
  the URL fields that were verified), and `AuthChallengeInfo.resource_metadata_url_verified`, all
  defaulting to unverified, with the caveat carried in the `next_step` string an
  agent follows and in `pmcp auth` output. The only auth URL PMCP
  fetches itself is the operator's JWKS URL. That one may also be a DNS name
  that is not resolved, so configure a host you trust; redirects are not
  followed. A URL from a downstream server's payload may not be loopback `http://`
  ([#211](https://github.com/Consiliency/pmcp/issues/211)).
- **No mTLS**: clients are not authenticated by certificate; only Bearer token.
- **No per-tool ACL on HTTP**: any valid token can invoke any tool. Tool-level policy is
  enforced at the MCP layer, not the HTTP layer.
- **Rate-limit source IPs may be shared**: localhost clients usually share the
  same observed source IP, and reverse-proxied clients may share one bucket
  unless the proxy preserves distinct client IPs for PMCP.
- **`/health` and `/metrics` are unauthenticated by design**: load balancers and Prometheus
  scrapers typically cannot present Bearer tokens. Bearer auth for `/mcp` does
  not protect these endpoints. Do not expose them on a public interface without
  separate network-layer control (firewall rule, IP allowlist, or reverse-proxy
  policy).
- **Principal-bound sessions are session binding, not tenant isolation**:
  Resource-server sessions are bound to the verified issuer and selected principal claim. Tokens without a usable selected claim are refused. `--principal-claim` (default `sub`) selects one claim for all tokens. Rotation preserving identity works; authorization is checked on every request. This is session binding, not tenant isolation or shared-service deployment policy.
  A different principal's token sees a session exactly as an unknown one. Each
  user of a deployment is distinguished only by the claim the operator selects,
  so a claim the Authorization Server reuses across users, or lets users
  choose, joins those users in one principal. Shared-secret mode has one
  identity for every holder of the secret and `none` mode binds nothing.
- **Resource Server, not Authorization Server**: PMCP can validate
  Authorization Server issued access tokens in `resource-server` mode, but it
  does not provide an Authorization Server, DCR, SSO, RBAC, billing, or a
  complete multi-tenant identity service.
- **Authorization discovery is diagnostic**: PMCP can surface protected-resource,
  authorization-server, OIDC discovery, Client ID Metadata Document, scope, and
  URL-mode elicitation hints, but it does not store third-party OAuth refresh
  tokens.
- **URL-mode elicitation is out of band**: never paste OAuth codes, third-party
  passwords, or provider refresh tokens into gateway tools. `gateway.auth_connect`
  accepts API-key credentials only for local env-store flows; URL-mode flows only
  accept an elicitation identifier and consent acknowledgement.
  An elicitation URL may accompany them; a credential is refused.
- **Redaction is best-effort defense in depth**: exact-value redaction of the
  1Password token and of every value resolved from `op://` applies to every
  gateway output. Pattern redaction (bearer tokens, API keys, bare provider
  tokens (`sk-`, `ghp_`, `github_pat_`), common secrets, URL userinfo,
  authorization codes, and auth-bearing query parameters) always applies to
  status/doctor diagnostics, feedback payloads, HTTP diagnostics, and task
  `status_message` and raw fields. For a tool's result the caller decides with
  `options.redact_secrets`, for `gateway.invoke` and `gateway.tasks_result`
  alike. Left out, a task's result is pattern-redacted and a plain
  `gateway.invoke` result is not, whatever else is in `options`.
  Truncation summaries are built from the text these rules leave. On top of
  those keyword rules, additive shape-based rules run over their output and can
  only replace more of it: vendor token shapes (AWS, Slack, Google, prefixed tokens such as `glpat-`), JWTs, PEM
  private-key blocks, high-entropy runs, values under a wider set of secret
  keys, URL userinfo, fragments and secret-keyed query values (judged after
  percent-decoding), and the text glued to the end of an existing marker
  (up to a delimiter; see the residuals). Every
  piece the keyword rules remove stays removed, markers are kept as
  written, and a JSON document stays valid. The residual classes (for
  example a tail after `,`, `;`, `&` or `#`, the tail of a value under a
  whitespace-separated `--password` flag, and a bare all-hexadecimal key) are
  listed under Residuals in
  `.consiliency/plans/detailed-234-redactor-shape-based-20260923-0921.md`.
  Treat all logs as operational data and avoid adding secrets to server names,
  tool names, or free-form descriptions.
- **Credential isolation is scoped, not identity-complete**: user-scope env-store files are owned by
  the local OS account, project-scope env-store files are owned by the project
  directory, and remote header placeholders resolve from those stores plus
  process environment. The gateway has no tenants: its connections never read a
  tenant file. An application that embeds PMCP can call
  `pmcp.remote_auth.resolve_remote_headers_for_tenant`, which reads the named
  tenant's file and no other tenant's. By default it also uses the operator's
  credentials, and the process environment and user store win over the tenant's
  file; pass `include_process_env=False` to read that file alone. PMCP does not
  provide cross-user identity or authorization isolation by itself. Project-scope
  and tenant files are read only through a walk confined to the project root, so
  a link that leaves the project contributes nothing. pmcp does not load values from such a file into its
  environment: only credential lookups see them, never for a variable pmcp
  itself reads, and a child gets one only as a credential its own configuration
  names (Consiliency/pmcp#367). After `gateway.auth_connect` with
  `scope: "project"` the running gateway also holds the value it stored, and
  withholds it from other servers.
- **Tenant code-mode hosting keeps execution outside PMCP**: the host contract
  in `specs/tenant-code-mode-host-contract.md` treats PMCP as the broker and
  the companion tenant server as the sandbox execution authority. The contract
  does not add PMCP-owned sandbox isolation, tenant auth, or durable execution
  logs. PMCP policy can allow or deny `tenant-code-mode` and
  `tenant-code-mode::*`, apply output caps, and redact returned diagnostics, but
  production multi-tenant isolation still requires companion-server and
  deployment controls.
- **No durable audit log**: the per-call log line (`tool_call tool=... ok=...`)
  goes to stderr and to `.pmcp/logs/gateway.log` under the gateway's working
  directory (1 MiB, 5 older files kept), and structured
  `gateway.health.audit_events` are bounded in memory. The opt-in
  `--audit-jsonl` file (`PMCP_AUDIT_JSONL`) needs the exact scoped-advisor
  policy and a path that does not exist yet. It records scoped-advisor calls,
  `tools/call` gate rejections and first-party Skills decisions, but has no
  rotation and no tamper evidence. There is no database.
- **Trace context is metadata, not identity**: PMCP preserves accepted
  `traceparent`, `tracestate`, and `baggage` strings only through explicit
  PMCP-owned fields or request metadata. Do not put bearer tokens, API keys,
  auth codes, user identifiers, or other secrets in trace baggage.
- **MCP task records are transient**: task IDs are downstream server identifiers
  held in gateway memory for visibility and cancellation. pmcp keeps at most
  100 per server and 1000 in total. A server past its own cap gives up its own
  records; only past the total does the server holding the most give one up.
  A forced disconnect cancels only the tasks still tracked when it starts. A
  remote server's task evicted before then keeps running after the
  disconnect. They are not durable audit records and do not provide cross-user
  authorization isolation on unauthenticated local transports.
- **Two protocol eras are served on one endpoint, through the same policy
  gate**: the `MCP-Protocol-Version: 2026-07-28` header plus a `params._meta`
  envelope route a request to the modern era instead of the
  `initialize`-negotiated handshake era (`2024-11-05`–`2025-11-25`) — see
  README's protocol-negotiation section. Both eras dispatch through the same
  registered handlers, so the same policy, audit, and input-schema validation
  applies regardless of which era selected the request; the modern era is not
  a lower-trust bypass. Unsupported draft extensions beyond the six proxied
  operations, `server/discover`, `subscriptions/listen` and the opt-in
  first-party `skills/list` and `skills/get` remain out of scope until PMCP explicitly claims them.
- **`subscriptions/listen` has no absolute-lifetime cap, deliberately**: it is
  exempt from both timers that bound every other `/mcp` POST once its body is
  read (the control timeout and the absolute cap described under "Hanging
  downstream tools" above; its body read is still bounded by
  `--request-timeout`). When one `request_timeout` wrapper covered every POST
  it silently truncated every subscription stream at `request_timeout` seconds
  (60s by default) with no graceful close frame — the defect this exemption
  fixes, not a property worth preserving for a connection that is long-lived
  by design. What bounds exposure instead:
  `PMCP_MAX_LISTEN_STREAMS` caps concurrent subscriptions (default 64, same
  as the retired pre-session keep-alive's concurrency cap), the SDK's own
  per-stream event-backlog cap bounds a single subscription's memory, and
  `/mcp` auth applies to `subscriptions/listen` exactly as to every other
  method whenever `auth_mode` is configured. There is no configurable
  replacement for the retired `PMCP_KEEPALIVE_MAX_SECONDS` absolute-lifetime
  bound; an operator who needs one must enforce it at a reverse proxy or load
  balancer in front of PMCP.

## The v13 trust boundary

<!-- TRUST-MODEL-CLAIMS: BEGIN -->
### The v13 trust model

#### Identity, not labels

- A discovered server is provisioned only after its package is resolved to a concrete registry entry, pinned to an exact version, and either approved by identity or named in the operator policy's `packages.allowlist`, never by the name its configuration gives it [C-01].
- Default-deny holds for a discovered server across `provision`, `connect`, `restart` and `update`, while an unmarked manifest-backed server provisions unchanged [C-02].
- A `packages.denylist` entry outranks an operator approval, so a package the operator trusted is still refused when policy denies it [C-03].
- An approved pin still refuses an unpinned argv, so an approved server whose command is a bare `npx -y pkg` cannot re-resolve a floating version at spawn [C-04].
- An agent-supplied package-manager variable is part of a package's identity and is refused at registration and at `auth_connect` for a discovered server [C-05].
- A discovered server receives a declared key only from the user's store and only if it was stored for the npm package the server runs, so a key of another server, of another package, of `~/.env`, of a project or of the shell is neither used nor passed on under a declared name, during installation and at every start; `auth_connect` for such a server neither reads nor writes the plain name [C-47]. An approval records the names of the keys the package asks for, and a registration that asks for another one is refused until the user approves it [C-47].
- The install argv is logged before the spawn with credentials redacted and the package identity left intact [C-06].
- A denylisted manifest package is refused at every spawning door, `autoStart` at launch and at `gateway.refresh` and the description refresh included, and so is one named only by its install argv, selected by an `npx` option, or run by `uvx` or `uv tool run` [C-07].
- A catalog server that the shipped manifest marks as able to send, spend, delete or reach widely into the computer starts at no spawning door until the user has allowed it with `pmcp trust approve-server`, and a denylist outranks that answer; a server that the operator's own configuration or an approved project file defines is not a catalog server in this sense and is on [C-43].
- No policy allowlist, `autoStart` entry, provisioning record, unapproved project file, or overlay patch stands in for that answer, nor does a `packages.allowlist` match for a registered server whose package the shipped manifest lists for a marked one; an approval of that exact package version does [C-44].
- An approval file that is unreadable, malformed, in a checkout, or owned or writable by another user allows nothing [C-45].

#### Consent for repository-supplied configuration

- The project sources `.pmcp/manifest.yaml`, `.mcp.json` and `.mcp-gateway-policy.yaml` are ignored until an operator approves them, so an unapproved source never replaces a shipped command and an unapproved project policy is never read [C-08].
- Approval is keyed to a source's content, so an approved source edited afterwards is refused again [C-09].
- Each loader reads a source exactly once and the bytes that were gated are the bytes that are used, closing the window between the check and the use at every loader [C-10].
- A refused source hands back no bytes and fails closed on a store error or an unreadable file rather than raising [C-11].
- A refusal names the absolute-path `pmcp trust approve` command that would grant it and reaches the operator as exactly one warning [C-12].
- A local server for which a project's `.mcp.json` or manifest overlay says more than its name gets its own key only from the environment pmcp was started with or from that project's `.env` files, also after the file was approved, and is not started while the only key is in the user store, `~/.env` or the user's own manifest overlay ([details](README.md#a-server-that-a-project-configures)) [C-49].
- Before it records an approval, `pmcp trust approve` prints for each server that the file sets up, starts or changes the program or the host of its address, the names of the variables the file sets, and which of the user's keys the server gets, as the loaders themselves read the file at that path; of arguments it prints only packages, flag names and the hosts of addresses, and a file it cannot list is not approved; `--dry-run` prints this and approves nothing [C-50].
- An approved project policy can only narrow the operator's policy: it cannot widen what the operator allows and cannot drop the default redaction patterns [C-13].
- An unapproved overlay that adds a new server is not applied, and the added name is not treated as manifest-backed at `provision` or `connect` [C-14].
- The approval store is content-keyed and user-scoped, and a store resident in any checkout (found by walking up to the filesystem root, through and above the home directory; neither the home directory itself nor a filesystem root is ever one) enclosing the served project, the directory pmcp was launched in (captured once), the file being approved, or the project its reader was bound to when built -- or in that directory itself when no checkout encloses it, unless it is the operator's own -- by file identity the home directory, one of its physical ancestors, or the default store's own real `.config` / `.config/pmcp`, AND its spelling passes the same rules as HOME's -- is refused [C-15]. The home directory is the operator's only while HOME is a plain absolute path (no `.` or `..` component) the system resolves, no symlink met while resolving it -- in its spelling or inside any link's target, at any depth -- is held by a directory in a checkout (judged where the holder physically is; a Windows junction or other reparse point counts as a link), the system agrees where it lands, and no physical ancestor of the directory it names is a checkout (a filesystem or drive root never is; markers: `.git`, `.mcp.json`, `package.json`, `pyproject.toml`, `.pmcp/manifest.yaml`); HOME is never taken from a file pmcp loads, and while it is not the operator's -- judged again on every access, so a location pinned earlier in the process (the user store's) is refused too -- pmcp reads, writes, creates and removes none of the operator's home-scoped files (and the singleton lock file is never removed at all: a lock dies with the gateway holding it) (user config, user manifest overlay, base policy, guidance, user store, trust and approval stores, provisioned registry, lock), and an approval recorded in such a store grants nothing [C-15]. Trust and approval decisions fail closed on such a HOME; the trust store is located as its writer locates it (the kernel's verdict on the whole path, then the final link chain), never by a lexical `..` collapse (see Consiliency/pmcp#374) [C-15]. A home directory that is itself a checkout (a dotfiles repository at HOME) is the operator's choice and is accepted; its trust and approval stores are then the operator's, so anything committed to or pulled into that repository is trusted as the operator's [C-15]. For teams that share a configuration repository: a store or lock folder linked into another repository is that repository's to write, and pmcp refuses it only while that repository is being judged -- served, or the directory pmcp was started in [C-15].
- A record marked denied is never treated as approved, and an absent record refuses [C-16].
- A checkout-set `PMCP_MANIFEST_PATH`, `PMCP_CONFIG` or `PMCP_POLICY` is refused by provenance at both the startup and runtime doors, while an override the operator exported into their own shell still applies [C-17].
- Keys that a `.env` load introduced, and credentials pmcp itself put into its environment, are stripped from every spawned server wherever the gateway runs; a name a project store merely lists strips nothing, so the operator's own exported value survives; and a server's own declared credential still resolves [C-18].
- A fresh operator with no approval store and no project files provisions, connects and restarts an unmarked manifest-backed server unchanged, consults no consent gate, and sees no new startup warning [C-19].
- Every refusal across the consent, provision and feedback gates carries a non-empty remedy that is runnable as printed, names only `pmcp` verbs the CLI dispatches, and renders a path holding a space or shell metacharacters inert [C-20].
- Setting the startup policy carries an operator's prior content-keyed approval of the project `.mcp.json` forward onto the exact bytes the edit writes, keyed on the opened descriptor's verified identity — the resolved key is accepted only when it names the same file (`st_dev`, `st_ino`) the descriptor holds open — and never records an approval for a file that was not already approved [C-28].

- Risk hints describe discovery, not authorization [C-39]. Inferred LOW is unverified by default, whether inferred from server annotations or prose [C-39]. Strict mode defaults off [C-39]. Export `PMCP_STRICT_TOOL_HINTS=1` to floor untrusted LOW to MEDIUM for search and describe; export `0` or unset it to restore default filtering [C-39]. These settings do not change tool authorization or grant permissions [C-39].
- PMCP honors only an operator-exported process value for `PMCP_STRICT_TOOL_HINTS`, accepting exactly `0` or `1`; PMCP-loaded stores and dotenv files cannot set it [C-40]. Invalid operator values fail with a value-free setting error [C-40].
- An operator may set `trust_tool_hints=true` on a user/custom server definition; project overrides do not inherit that trust [C-41]. A manifest-only server can regain LOW under strict mode only through an operator definition [C-41]. Trust is derived from the effective definition, not a server-name allowlist, and is refreshed with the configuration [C-41]. Cached provenance and server-supplied “operator” labels confer no authority [C-41]. Destructive annotations still escalate to HIGH [C-41].

#### Outbound actions

- Outbound feedback submission is off unless an operator both turns it on and passes an explicit per-call confirmation, and a gateway with no guidance configuration refuses to submit [C-21].
- Authorisation to submit is decided by a token's provenance rather than its presence, so an ambient `GITHUB_TOKEN` attempts no request and spawns no `gh`, and only an operator-supplied token is honoured [C-22].
- A checkout-supplied token or repository override is refused and a malformed or hostile override is rendered inert, so the destination stays the packaged repository [C-23].
- No egress door survives in the handler beyond the gated path, and a dispatched post is reported as submitted only when its creation is observed, never when the outcome is unconfirmed [C-24].
- Feedback provenance is tracked by a registry that records what the gateway wrote at runtime; that record, not a store's list of names, is what strips such a key from other servers' environments [C-25].
- `gateway.search_registry` sends up to five words of its query, as the agent typed them but in lower case, to the MCP Registry or to the private registry the operator configured; apart from those words the request carries nothing from the operator, no key, path or user name, and no other tool sends its query there [C-42]. pmcp takes ordinary words only and stops at the first path, assignment or address in the query, but it cannot tell a secret that is an ordinary word from another word [C-42]. While a private registry is switched on without a usable address, nothing goes to the public one [C-42].
- The credential store is written atomically, through a temporary file that is synced and then renamed over the store, so an interrupted write leaves the previous store intact [C-35].

#### Limitations

- **Limitation.** The approval stores reserve a denied decision that nothing shipped writes: the CLI dispatches `approve`, `list`, `revoke`, `approve-package`, `list-packages`, `revoke-package`, `approve-server`, `list-servers` and `revoke-server`, and no verb records a denial [C-26].
- **Limitation.** An agent that has a shell of its own under the user's account can run `pmcp trust approve-server` or edit the approval file, so the mark on catalog servers stops an agent that works through the gateway and not one that also controls the account; one answer counts for every client of a gateway under that account, and a program that embeds `ClientManager` without the gateway tools has no such check [C-46]. A server the user allowed that can write the user's files or run scripts can write the approval file too, and so allow the others [C-46]. The check knows a server by its catalog name, and by the addresses and package names in the shipped manifest, so the same software under another package name is not recognised, and 12 marked servers are hosted and list no package [C-46].
- **Limitation.** An operator approval binds no integrity digest, because the CLI records it as none, so the pin is a name and a version and not the bytes the registry serves [C-27].
- **Limitation.** For a server name in neither the manifest nor the discovered table, `auth_connect` admits a credential-shaped override whose value is written to a gateway-managed store and inherited by no spawned server, though the gateway process itself holds it [C-29].
- **Limitation.** No per-socket timeout bounds a whole request, so a feedback worker abandoned by a cancelled handler can outlive it, although it is forbidden to send by then [C-30].
- **Limitation.** A credential store written and removed out of band, that this process never read, is invisible to every provenance source [C-31].
- **Limitation.** Secrets the operator exports into the shell that starts the gateway are still inherited by spawned servers, deliberately and out of scope, with four exceptions: a local server that runs a package of pmcp's own catalog, which does not inherit variables that look like a key or hold a URL with a login, apart from those that its catalog entry names or lists under `also_reads`, those that the `env` of its entry or an overlay names, and the settings of the package managers and the others named for the third exception; a discovered server, within the limits below; a local server for which pmcp takes a value that may be an address from a project's `.env` or `.env.pmcp`, which does not inherit variables that look like a key or hold a URL with a login, apart from those that its catalog entry names, those of the package managers (`UV_*`, `PIP_*`, `NPM_*`, `CARGO_*`, `DOCKER_*` and `NODE_AUTH_TOKEN`), proxy settings, `GOOGLE_APPLICATION_CREDENTIALS` and `SSH_AUTH_SOCK`; and pmcp's own `PMCP_AUTH_TOKEN` and `PMCP_FEEDBACK_TOKEN`, which no program inherits [C-32]. A line `"A": "${A}"` in the `env` of an entry or an overlay passes on the exported `A` to a server of the catalog that would not inherit it without the line, and lifts no other of these limits [C-32]. A server is recognised by the package that its command line names with `npx`, also after `env NAME=value`, `npm exec`, `bunx`, `uvx` or `uv tool run`; one that is started in another way, such as an installed program, a container or a script, inherits as before [C-32]. npm's own `npx` gets the withheld variables that only the login lines (`//host/:_authToken=${A}`) of the user's own npm settings name, and passes them to no process that it starts, also if npm's global settings name one; for a server that a project configures it gets them only if an approved `.mcp.json` entry is a plain `npx -y` with a package of the catalog and sets only variables that the catalog lists for it [C-32]. This concerns what a process inherits, and is no sandbox: a program of the same user may read the memory or environment of another [C-32].
- **Limitation.** What a discovered server inherits is filtered by name and shape: variables that look like a key, hold a URL with a login, start with `PMCP_`, are the name of a catalog server's key, or have the value that `~/.env` or a project's file sets for them are withheld, and a secret that none of this recognises is not, such as one under an ordinary name [C-48]. This is no sandbox: the server runs under the user's account and can read the user's files, the credential store included [C-48]. An approval recorded before the names were kept, or rewritten by an earlier release, covers every name, and the policy's `packages.allowlist` always does; the value still has to be stored for the package [C-48]. An agent can register a package again and replace the key stored for it through `auth_connect` [C-48].
- **Limitation.** A project entry that only names a local catalog server gets the user's stored key, also if a project's `autoStart` alone names it, and a hosted entry is sent every value that its headers name, wherever the entry is; the approval shows both [C-51].
- **Limitation.** A store resident in the served checkout is genuinely refused, but the refusal is raised per read and surfaces through the consent gate's not-approved message naming `pmcp trust approve`, rather than as a distinct abort at startup [C-33].
- **Limitation.** The MCP registry identity (the README `mcp-name` comment and the `name` in `server.json`) still uses the pre-rename namespace, tracked as a follow-up rather than as a trust-boundary property [C-34].
- **Limitation.** The `pmcp trust approve` verb now also refuses a store resident in the checkout containing the file being approved -- closing the case where approve wrote into a checkout-resident store that `pmcp --project` then refused, and aligning nested and sibling checkout layouts of that shape through the shared enclosing-checkout walk -- leaving a narrow residual only because serve treats the served root itself as a boundary verbatim while approve keys on the checkout enclosing the approved path, so the two are not guaranteed identical for a served root that is not itself a marked checkout [C-36].
- **Limitation.** PMCP spawns a child process for every downstream server, and although a project configuration entry is gated by consent and a discovered package is bound to an approved identity, a server an operator approves still runs, so configure only servers you trust [C-37]. The `packages` lists do not apply to a server defined in `.mcp.json`, so deny one of those by name under `servers` [C-37].
- **Limitation.** The carry-forward closes the byte-content and path-identity races — a target swapped or unlinked between the open and the resolve is refused because the resolved key is verified against the opened descriptor's inode, and on POSIX a symlinked project `.mcp.json` is refused up front — leaving only the accepted, not-fail-safe residual that a swap racing the atomic write itself, or a symlinked final component where `O_NOFOLLOW` is unavailable, could still bind a file whose bytes equal those written [C-38].

<!-- CLAIM-LEDGER: BEGIN -->
| Claim | Kind | Proof |
|---|---|---|
| C-01 | guarantee | `tests/test_package_identity.py::test_an_exact_pin_resolves_to_that_version`, `tests/test_package_identity.py::test_an_invalid_package_name_is_refused_before_any_fetch`, `tests/test_package_approvals.py::test_an_approval_names_one_registry_name_and_resolved_version`, `tests/test_package_identity_gate.py::test_an_approved_pinned_discovered_server_still_connects`, `tests/test_trust_boundaries_e2e.py::test_s01_provision_refuses_an_arbitrary_package_under_an_allowlisted_name`, `tests/test_package_identity_gate.py::test_policy_package_allowlist_permits_provision_without_a_recorded_approval` |
| C-02 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s01_provision_refuses_an_arbitrary_package_under_an_allowlisted_name`, `tests/test_trust_boundaries_e2e.py::test_s01_connect_server_refuses_the_same_registration`, `tests/test_trust_boundaries_e2e.py::test_s01_restart_server_refuses_the_same_registration`, `tests/test_trust_boundaries_e2e.py::test_s01_update_server_refuses_a_discovered_server_before_any_probe`, `tests/test_package_identity_gate.py::test_a_manifest_backed_server_provisions_unchanged` |
| C-03 | guarantee | `tests/test_trust_boundaries_composition.py::test_a_denylisted_package_outranks_an_operator_approval`, `tests/test_policy_package_identifiers.py::test_evaluate_package_policy_denylist_beats_allowlist`, `tests/test_policy_package_identifiers.py::test_a_project_denied_package_is_denied_even_when_the_user_allows_it` |
| C-04 | guarantee | `tests/test_trust_boundaries_composition.py::test_an_approved_pin_still_refuses_an_unpinned_argv`, `tests/test_package_identity_gate.py::test_a_configured_server_with_unpinned_argv_is_refused`, `tests/test_pkgid_manifest_npx_selectors.py::test_a_selected_or_positional_package_is_still_refused` |
| C-05 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s01_a_package_manager_variable_is_refused_at_registration`, `tests/test_trust_boundaries_e2e.py::test_s01_auth_connect_refuses_a_package_manager_variable_for_a_discovered_server` |
| C-06 | guarantee | `tests/test_install_argv_logging.py::test_a_credential_bearing_argument_is_redacted_but_the_package_identity_is_not`, `tests/test_install_argv_logging.py::test_start_install_logs_rendered_argv_at_warning`, `tests/test_pkgid_spawn_logging.py::test_the_stdio_spawn_of_a_package_runner_logs_its_argv_before_spawning`, `tests/test_pkgid_spawn_logging.py::test_the_update_probe_redacts_a_credential_but_not_a_pinned_package` |
| C-07 | guarantee | `tests/test_pkgid_panel_fixes.py::test_a_denylisted_manifest_package_is_refused_by_every_spawning_door`, `tests/test_pkgid_panel_fixes.py::test_a_manifest_package_named_only_by_its_install_argv_is_refused`, `tests/test_pkgid_manifest_npx_selectors.py::test_a_denylisted_package_named_by_a_selector_is_refused`, `tests/test_policy_at_automatic_start.py::test_launch_does_not_auto_start_a_denylisted_manifest_package`, `tests/test_policy_at_automatic_start.py::test_refresh_does_not_auto_start_a_denylisted_manifest_package`, `tests/test_policy_at_automatic_start.py::test_refresh_stops_a_denied_server_whose_command_did_not_change`, `tests/test_policy_at_automatic_start.py::test_a_failing_package_check_refuses_that_server_only_at_launch`, `tests/test_policy_at_automatic_start.py::test_a_failing_package_check_refuses_that_server_only_at_refresh`, `tests/test_policy_at_automatic_start.py::test_pmcp_refresh_starts_only_what_the_policy_allows`, `tests/test_policy_at_automatic_start.py::test_description_caching_passes_the_gateways_policy`, `tests/test_policy_at_automatic_start.py::test_refresh_stops_a_denied_server_that_is_still_starting`, `tests/test_policy_at_automatic_start.py::test_a_config_swapped_in_while_a_refresh_works_is_judged`, `tests/test_policy_at_automatic_start.py::test_a_first_use_during_a_refresh_starts_no_denied_replacement`, `tests/test_policy_at_automatic_start.py::test_an_entry_denied_while_a_start_is_prepared_is_refused_by_policy`, `tests/test_policy_at_automatic_start.py::test_every_other_start_asks_the_policy_too`, `tests/test_policy_at_automatic_start.py::test_a_refresh_ends_the_reconnect_of_a_server_it_refuses_or_removes`, `tests/test_python_packages_in_policy.py::test_provision_connect_restart_and_update`, `tests/test_python_packages_in_policy.py::test_auto_start_at_launch_and_the_first_description_refresh`, `tests/test_python_packages_in_policy.py::test_gateway_refresh_starts_none_and_stops_a_running_one`, `tests/test_python_packages_in_policy.py::test_the_first_call_and_a_reconnect`, `tests/test_python_packages_in_policy.py::test_pmcp_refresh`, `tests/test_python_packages_in_policy.py::test_every_catalog_uvx_server_is_stopped_by_its_package` |
| C-08 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s03_an_unapproved_overlay_does_not_replace_a_shipped_command`, `tests/test_trust_boundaries_e2e.py::test_s03_an_unapproved_project_mcp_json_is_not_applied`, `tests/test_trust_boundaries_e2e.py::test_s11_an_unapproved_project_policy_is_not_read_at_all`, `tests/test_project_consent_gate.py::test_an_unrecorded_path_is_refused`, `tests/test_project_source_consent_manifest.py::test_approved_overlay_is_applied`, `tests/test_project_source_consent_config.py::test_approved_project_mcp_json_is_applied` |
| C-09 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s03_an_approved_source_edited_afterwards_is_refused_again`, `tests/test_trust_cli.py::test_approve_replaces_the_record_when_the_file_changes`, `tests/test_trust_cli.py::test_approve_records_the_file_and_makes_its_content_approved` |
| C-10 | guarantee | `tests/test_project_consent_gate.py::test_read_and_gate_opens_the_path_exactly_once`, `tests/test_trust_boundaries_e2e.py::test_s03_the_parsed_bytes_are_the_gated_bytes_at_every_loader` |
| C-11 | guarantee | `tests/test_project_consent_gate.py::test_read_and_gate_returns_none_bytes_when_refused`, `tests/test_project_consent_gate.py::test_a_store_error_is_refused_not_raised`, `tests/test_project_consent_gate.py::test_an_unreadable_source_is_refused_not_raised` |
| C-12 | guarantee | `tests/test_project_consent_gate.py::test_remediation_is_the_absolute_path_trust_approve_command`, `tests/test_project_consent_gate.py::test_log_refusal_emits_one_warning_naming_the_remediation`, `tests/test_refusal_remedies.py::test_a_consent_refusal_reaches_the_operator_as_one_warning_naming_its_remedy` |
| C-13 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s11_an_approved_project_policy_cannot_widen_the_user_policy`, `tests/test_trust_boundaries_e2e.py::test_s11_an_approved_project_policy_cannot_drop_the_default_redaction_patterns`, `tests/test_project_source_consent_policy.py::test_project_redaction_patterns_extend_rather_than_replace_defaults` |
| C-14 | guarantee | `tests/test_trust_boundaries_composition.py::test_an_unapproved_overlay_that_adds_a_server_is_not_applied`, `tests/test_trust_boundaries_composition.py::test_an_added_server_is_not_manifest_backed_at_provision`, `tests/test_trust_boundaries_composition.py::test_an_added_server_is_not_manifest_backed_at_connect` |
| C-15 | guarantee | `tests/test_trust_store.py::test_is_approved_judges_supplied_bytes_not_the_path`, `tests/test_trust_store.py::test_a_store_directory_pmcp_creates_is_not_group_or_world_accessible`, `tests/test_trust_boundaries_composition.py::test_a_trust_store_shipped_inside_the_checkout_is_refused`, `tests/test_trust_boundaries_composition.py::test_a_checkout_resident_store_is_refused_through_a_symlink`, `tests/test_trust_boundaries_composition.py::test_an_approval_in_a_checkout_resident_store_grants_nothing`, `tests/test_trust_store_residency_root.py::test_serving_a_project_refuses_its_checkout_resident_store_from_elsewhere`, `tests/test_trust_store_residency_root.py::test_serving_one_project_still_refuses_a_store_resident_in_the_launch_checkout`, `tests/test_trust_store_residency_root.py::test_serving_still_loads_an_operator_store_outside_the_checkout`, `tests/test_trust_store_residency_root.py::test_serving_a_subdirectory_refuses_a_store_resident_in_the_enclosing_checkout`, `tests/test_trust_store_residency_root.py::test_a_bare_serve_from_a_subdirectory_refuses_a_store_in_the_enclosing_checkout` |
| C-16 | guarantee | `tests/test_trust_store.py::test_a_denied_record_is_not_approved`, `tests/test_trust_cli.py::test_revoke_removes_the_record_so_the_content_is_no_longer_approved` |
| C-17 | guarantee | `tests/test_env_overlay_provenance.py::test_predicate_true_for_a_shell_exported_var`, `tests/test_env_overlay_provenance.py::test_predicate_false_when_dotenv_sourced`, `tests/test_env_overlay_provenance.py::test_predicate_false_when_pmcp_introduced`, `tests/test_env_overlay_provenance.py::test_startup_door_does_not_apply_the_injected_overlay`, `tests/test_env_overlay_provenance.py::test_runtime_door_does_not_apply_the_injected_overlay`, `tests/test_env_overlay_provenance.py::test_operator_exported_manifest_path_still_applies`, `tests/test_env_overlay_provenance.py::test_operator_exported_config_still_a_source`, `tests/test_env_overlay_provenance.py::test_operator_exported_policy_still_adopted` |
| C-18 | guarantee | `tests/test_env_leak_229.py::test_a_startup_env_secret_never_reaches_a_spawned_server`, `tests/test_env_leak_229.py::test_only_the_declared_key_is_injected`, `tests/test_env_leak_229.py::test_the_servers_own_credential_still_resolves`, `tests/test_install_child_env_project_root.py::test_an_install_spawn_does_not_inherit_a_project_scoped_credential_when_the_cwd_differs`, `tests/test_install_child_env_project_root.py::test_the_production_install_path_passes_the_gateways_project_root`, `tests/test_install_child_env_project_root.py::test_a_project_scoped_credential_is_stripped_when_the_cwd_is_the_project_root`, `tests/test_install_child_env_project_root.py::test_the_strip_is_by_provenance_whatever_the_root_or_working_directory`, `tests/test_spawn_env_sites.py::test_grok_r10_f001_a_checkout_cannot_strip_operator_ambient`, `tests/test_install_child_env_project_root.py::test_no_production_call_site_omits_the_project_root`, `tests/test_trust_boundaries_composition.py::test_an_install_spawn_strips_the_credentials_pmcp_stores_hold`, `tests/test_trust_boundaries_composition.py::test_the_install_spawn_strip_uses_the_gateways_project_root_not_the_working_directory` |
| C-19 | guarantee | `tests/test_fresh_operator_baseline.py::test_a_fresh_home_holds_no_trust_store_and_no_package_approvals`, `tests/test_fresh_operator_baseline.py::test_a_manifest_backed_server_provisions_with_no_trust_store`, `tests/test_fresh_operator_baseline.py::test_a_manifest_backed_server_connects_with_no_trust_store`, `tests/test_fresh_operator_baseline.py::test_a_manifest_backed_server_restarts_with_no_trust_store`, `tests/test_fresh_operator_baseline.py::test_no_project_file_means_no_consent_gate_is_consulted`, `tests/test_fresh_operator_baseline.py::test_a_fresh_operator_sees_no_new_startup_warning`, `tests/test_fresh_operator_baseline.py::test_every_shipped_manifest_entry_is_determinable_without_a_denylist` |
| C-20 | guarantee | `tests/test_refusal_remedies.py::test_every_refusal_carries_a_non_empty_remedy`, `tests/test_refusal_remedies.py::test_every_pmcp_command_in_a_remedy_names_a_verb_the_cli_dispatches`, `tests/test_refusal_remedies.py::test_every_remedy_is_runnable_as_printed`, `tests/test_refusal_remedies.py::test_a_path_containing_a_space_yields_a_runnable_approve_command`, `tests/test_refusal_remedies.py::test_a_path_carrying_shell_metacharacters_is_rendered_inert`, `tests/test_refusal_remedies.py::test_every_consent_refusal_reason_is_driven_by_this_audit`, `tests/test_refusal_remedies.py::test_every_provision_refusal_reason_is_driven_by_this_audit`, `tests/test_refusal_remedies.py::test_every_feedback_refusal_reason_is_driven_by_this_audit` |
| C-21 | guarantee | `tests/test_feedback_submission_flag.py::test_feedback_submission_defaults_to_off`, `tests/test_feedback_submission_flag.py::test_the_cli_verb_persists_the_submission_flag`, `tests/test_feedback_egress.py::test_a_gateway_with_no_guidance_config_refuses_to_submit`, `tests/test_refusal_remedies.py::test_a_feedback_refusal_reaches_the_tool_output_with_its_remedy` |
| C-22 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s04_an_ambient_github_token_submits_nothing_and_spawns_no_gh`, `tests/test_feedback_egress.py::test_an_ambient_github_token_attempts_no_request`, `tests/test_feedback_egress_gate.py::test_a_checkout_sourced_token_is_refused`, `tests/test_egress_panel_fixes.py::test_a_missing_store_still_allows_an_operator_exported_token` |
| C-23 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s04_a_checkout_supplied_token_or_repository_is_refused`, `tests/test_feedback_egress.py::test_a_checkout_env_file_cannot_redirect_the_destination`, `tests/test_feedback_egress.py::test_a_checkout_env_file_cannot_supply_the_token`, `tests/test_feedback_egress.py::test_a_hostile_repository_override_is_rendered_inert_in_the_refusal`, `tests/test_feedback_egress_gate.py::test_a_checkout_sourced_repository_override_is_refused`, `tests/test_feedback_egress_gate.py::test_a_malformed_repository_override_is_refused` |
| C-24 | guarantee | `tests/test_trust_boundaries_e2e.py::test_s04_no_egress_door_remains_in_the_handler`, `tests/test_feedback_egress.py::test_a_dispatched_but_unconfirmed_post_is_not_reported_as_submitted`, `tests/test_feedback_egress.py::test_a_creation_observed_before_the_timeout_is_reported_as_submitted`, `tests/test_feedback_egress.py::test_a_failed_submission_opens_no_second_door`, `tests/test_feedback_egress_gate.py::test_a_dispatched_post_with_no_response_is_reported_as_unconfirmed` |
| C-25 | guarantee | `tests/test_feedback_provenance.py::test_a_key_pmcp_wrote_at_runtime_is_recorded`, `tests/test_feedback_provenance.py::test_a_key_pmcp_put_into_its_environment_is_stripped_from_children`, `tests/test_feedback_provenance.py::test_the_strict_lookup_raises_where_the_lenient_one_swallows` |
| C-26 | limitation | — |
| C-27 | limitation | characterizes: `tests/test_package_identity.py::test_a_missing_integrity_is_none_not_a_fabrication`, `tests/test_package_approvals.py::test_an_integrity_that_contradicts_the_record_is_not_approved` |
| C-28 | guarantee | `tests/test_startup_policy_reapproval.py::test_happy_path_carries_the_approval_forward_and_the_next_load_applies_it`, `tests/test_startup_policy_reapproval.py::test_an_unapproved_file_is_not_auto_approved`, `tests/test_startup_policy_reapproval.py::test_a_post_write_byte_substitution_is_not_approved` |
| C-29 | limitation | — |
| C-30 | limitation | characterizes: `tests/test_egress_panel_fixes.py::test_a_cancelled_handler_abandons_the_claim_so_the_worker_never_posts`, `tests/test_egress_panel_fixes.py::test_a_cancelled_handler_re_raises_rather_than_answering` |
| C-31 | limitation | — |
| C-32 | limitation | characterizes: `tests/test_exported_keys_and_project_addresses.py::test_no_exported_password_beside_a_projects_address`, `tests/test_exported_keys_and_project_addresses.py::test_an_address_of_the_users_lifts_the_limit`, `tests/test_exported_keys_of_catalog_servers.py::test_what_each_entry_got_before_and_gets_now`, `tests/test_exported_keys_of_catalog_servers.py::test_every_way_to_start_leaves_them_out`, `tests/test_exported_keys_of_catalog_servers.py::test_only_servers_of_the_catalog_lose_any`, `tests/test_exported_keys_of_catalog_servers.py::test_an_approved_entry_of_a_project_passes_one_on`, `tests/test_exported_keys_of_catalog_servers.py::test_the_line_opens_nothing_beside_a_projects_address`, `tests/test_exported_keys_and_project_addresses.py::test_pmcps_own_tokens_go_to_no_process`, `tests/test_exported_variable_in_env.py::test_the_line_lifts_no_other_limit`, `tests/test_exported_variable_in_env.py::test_no_exported_key_beside_a_projects_address`, `tests/test_npx_start.py::test_real_npx_signs_in_and_its_server_does_not_get_the_login`, `tests/test_npx_start.py::test_no_process_of_npx_gets_the_login`, `tests/test_npx_start.py::test_a_setting_that_npm_passes_on_does_not_have_the_login`, `tests/test_npx_start.py::test_a_start_that_gets_no_login`, `tests/test_npx_start.py::test_a_plain_entry_of_a_project_gets_the_login`, `tests/test_env_leak_229.py::test_a_shell_provided_variable_sharing_a_name_is_not_stripped`, `tests/test_env_overlay_provenance.py::test_predicate_true_for_a_shell_exported_var` |
| C-33 | limitation | — |
| C-34 | limitation | — |
| C-35 | guarantee | `tests/test_env_store_atomic_write.py::test_an_interrupted_write_leaves_the_existing_store_intact`, `tests/test_env_store_atomic_write.py::test_a_successful_write_replaces_content_at_0600_with_no_temp_left` |
| C-36 | limitation | characterizes: `tests/test_trust_store_residency_root.py::test_trust_approve_verb_inside_a_checkout_uses_cwd`, `tests/test_trust_store_residency_root.py::test_trust_approve_verb_still_refuses_a_checkout_resident_store`, `tests/test_trust_store_residency_root.py::test_trust_approve_from_outside_refuses_a_store_in_the_approved_paths_checkout`, `tests/test_trust_store_residency_root.py::test_trust_approve_from_outside_with_a_store_outside_still_approves` |
| C-37 | limitation | — |
| C-38 | limitation | characterizes: `tests/test_startup_policy_reapproval.py::test_a_post_write_symlink_swap_does_not_transfer_and_a_symlink_is_refused`, `tests/test_startup_policy_reapproval.py::test_a_capture_vs_resolve_swap_does_not_transfer_approval`, `tests/test_startup_policy_reapproval.py::test_an_unlink_after_open_is_refused_not_resurrected` |
| C-39 | guarantee | `tests/test_mcp_annotation_trust.py::test_default_filtering_preserved_low_unverified`, `tests/test_mcp_annotation_trust.py::test_strict_floors_live_and_cached_low`, `tests/test_mcp_annotation_trust.py::test_search_describe_agree`, `tests/test_mcp_annotation_trust.py::test_trust_never_overrides_policy_denial` |
| C-40 | guarantee | `tests/test_mcp_annotation_trust.py::test_strict_env_rejects_nonoperator_sources`, `tests/test_mcp_annotation_trust.py::test_strict_env_invalid_operator_input_is_value_free`, `tests/test_mcp_annotation_trust.py::test_strict_env_loaded_files_are_not_operator_exports` |
| C-41 | guarantee | `tests/test_mcp_annotation_trust.py::test_operator_trust_restores_low_only_for_effective_definition`, `tests/test_mcp_annotation_trust.py::test_project_shadow_cannot_inherit_operator_trust`, `tests/test_mcp_annotation_trust.py::test_manifest_and_provisioning_cannot_supply_trust`, `tests/test_mcp_annotation_trust.py::test_cached_operator_spoof_is_not_authority`, `tests/test_mcp_annotation_trust.py::test_destructive_wins` |
| C-42 | guarantee | `tests/test_registry_search.py::test_only_the_words_of_the_query_are_sent`, `tests/test_registry_search.py::test_registration_sends_no_name_and_knows_what_a_search_showed`, `tests/test_registry_search.py::test_the_other_discovery_tools_do_not_send_the_query`, `tests/test_registry_search.py::test_the_words_of_a_query`, `tests/test_registry_search.py::test_an_unusable_private_registry_is_not_replaced_by_the_public_one` |
| C-43 | guarantee | `tests/test_server_approval.py::test_a_start_by_name`, `tests/test_server_approval.py::test_an_update_probe`, `tests/test_server_approval.py::test_the_first_call_a_reconnect_and_an_adoption`, `tests/test_server_approval.py::test_auto_start_at_launch`, `tests/test_server_approval.py::test_gateway_refresh_starts_it_once_allowed_and_stops_it_once_revoked`, `tests/test_server_approval.py::test_pmcp_refresh`, `tests/test_server_approval.py::test_a_denylist_wins_over_an_approval` |
| C-44 | guarantee | `tests/test_server_approval.py::test_no_allowlist_is_an_approval`, `tests/test_server_approval.py::test_auto_start_and_a_provisioned_record_turn_nothing_on`, `tests/test_server_approval.py::test_a_whole_entry_of_a_project_is_on_only_once_the_file_is_approved`, `tests/test_server_approval.py::test_an_entry_in_a_config_file`, `tests/test_server_approval.py::test_a_patch_in_an_overlay_turns_nothing_on`, `tests/test_server_approval.py::test_a_registered_server_with_the_package_of_a_marked_one` |
| C-45 | guarantee | `tests/test_server_approval.py::test_a_malformed_file_turns_nothing_on`, `tests/test_server_approval.py::test_a_file_others_can_write_turns_nothing_on`, `tests/test_server_approval.py::test_a_file_of_another_user_turns_nothing_on`, `tests/test_server_approval.py::test_something_that_is_no_file_turns_nothing_on_and_does_not_hang`, `tests/test_server_approval.py::test_a_file_in_a_checkout_turns_nothing_on` |
| C-46 | limitation | — |
| C-47 | guarantee | `tests/test_found_server_keys.py::test_no_other_key_reaches_the_process`, `tests/test_found_server_keys.py::test_no_other_key_counts_as_the_servers_own`, `tests/test_found_server_keys.py::test_another_package_under_the_same_server_name_does_not_get_the_key`, `tests/test_found_server_keys.py::test_auth_connect_stores_for_the_package_and_leaves_the_plain_name`, `tests/test_found_server_keys.py::test_auth_connect_refuses_and_stores_nothing`, `tests/test_found_server_keys.py::test_the_approval_names_the_keys_and_a_new_one_needs_a_new_approval` |
| C-48 | limitation | characterizes: `tests/test_found_server_keys.py::test_a_record_without_names_stays_valid_and_gives_only_the_packages_keys`, `tests/test_found_server_keys.py::test_what_a_found_server_still_inherits` |
| C-49 | guarantee | `tests/test_project_configured_key.py::test_a_key_stored_for_the_user_does_not_start_it`, `tests/test_project_configured_key.py::test_a_key_in_the_home_file_is_the_users_too`, `tests/test_project_configured_key.py::test_the_projects_key_starts_it`, `tests/test_project_configured_key.py::test_a_restart_looks_the_key_up_in_the_same_places`, `tests/test_project_configured_key.py::test_the_installer_does_not_give_it_the_key` |
| C-50 | guarantee | `tests/test_project_configured_key.py::test_the_approval_shows_what_the_file_sets_up`, `tests/test_project_configured_key.py::test_the_approval_shows_what_an_overlay_sets_up`, `tests/test_project_configured_key.py::test_the_approval_and_the_start_agree`, `tests/test_project_configured_key.py::test_the_approval_prints_only_what_cannot_be_a_key`, `tests/test_project_configured_key.py::test_the_host_that_gets_a_key_is_always_shown`, `tests/test_project_configured_key.py::test_a_file_that_says_two_things_is_not_approved`, `tests/test_project_configured_key.py::test_a_file_that_cannot_be_listed_is_not_approved`, `tests/test_project_configured_key.py::test_a_file_cannot_write_to_the_terminal` |
| C-51 | limitation | characterizes: `tests/test_project_configured_key.py::test_an_entry_that_only_names_the_server_gets_the_users_key`, `tests/test_project_configured_key.py::test_the_approval_names_a_key_of_the_users_overlay`, `tests/test_project_configured_key.py::test_a_header_gets_what_it_names` |
<!-- CLAIM-LEDGER: END -->
<!-- TRUST-MODEL-CLAIMS: END -->

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Report via **GitHub private security advisory**:
[https://github.com/Consiliency/pmcp/security/advisories/new](https://github.com/Consiliency/pmcp/security/advisories/new)

Include:
- A description of the vulnerability and its impact
- Steps to reproduce (proof-of-concept if possible)
- Affected versions
- Any suggested mitigation

**Response timeline**:
- Acknowledgment within **7 days**
- Fix or mitigation plan within **30 days** for critical/high severity
- Coordinated disclosure after patch is available

## Security Hardening Checklist

Before exposing PMCP beyond localhost:

- [ ] Turn on HTTP auth, which is off by default: `--auth-mode resource-server`,
      or a shared secret in `PMCP_AUTH_TOKEN` or `--auth-token-file` (do not use
      `--auth-token`; token visible in `ps aux`)
- [ ] Set `--allowed-origin` to your public origin
- [ ] Terminate TLS at your reverse proxy; proxy to `127.0.0.1:3344`
- [ ] Bind to loopback (`--host 127.0.0.1`, the default)
- [ ] Set `--rate-limit` appropriate for your traffic (e.g. `60` for 1 req/sec per observed source IP)
- [ ] Firewall `/health` and `/metrics` to internal networks only
- [ ] Run as a non-root user (Docker image already uses `appuser`)
- [ ] Review downstream MCP server configs — only trust servers you control
- [ ] For `tenant-code-mode`, keep `${TENANT_CODE_MODE_MCP_TOKEN}` and
      `${TENANT_CODE_MODE_TENANT_ID}` in env stores or process environment, not
      config files or logs
- [ ] For hosted tenant runs, use `gateway.tasks_cancel` with downstream task
      IDs and keep durable logs, artifacts, artifact retention, tenant auth,
      SSO/RBAC, and billing outside PMCP
