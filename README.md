# PMCP - Progressive MCP

<!-- mcp-name: io.github.ViperJuice/pmcp -->

[![PyPI version](https://badge.fury.io/py/pmcp.svg)](https://pypi.org/project/pmcp/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**One MCP gateway for assistants that share tools, server configuration and operator policy.**

PMCP connects clients such as Claude Code and Codex to downstream services.
Clients can search compact tool cards, ask for an argument summary and invoke
an operation by ID. Downstream servers can start on demand.

## Why it exists

The Model Context Protocol (MCP) gives assistants a common way to call tools.
How much of a tool catalog reaches the model depends on the host. A host that
already defers tool definitions can use that feature with PMCP.

## Who it's for

Use PMCP when several clients need a shared set of integrations, startup rules
or output limits. For a single client with a few integrations, a direct MCP
connection may be simpler.

## What you get

- **Discovery on demand** through a searchable catalog and argument summaries.
- **Shared server management** with lazy startup by default and `autoStart` for servers you want ready immediately.
- **Explicit provisioning** for approved servers from the manifest.
- **A stable client interface** as downstream tools change.
- **Operator controls** for tool access, output limits and redaction.
- **Local capability matching** without an API key.

## Quick Start

### Installation

pmcp needs Python 3.12 or newer. With an older one, these commands report no
error and give you an old version of pmcp, except the one for `uvx`: it names a
Python that fits, and uv downloads it if you have none.

```bash
# With uv (recommended)
uv pip install pmcp

# Or run directly without installing
uvx --python 3.12 pmcp

# With pip
pip install pmcp

```

### Upgrading from 8.2

Most people need to do nothing. From 9.0 on, a server that runs a package of pmcp's catalog
inherits only the exported keys that the catalog lists for it, not every key that you export.
It concerns you if such a server uses another key, which is most likely with `dbt`, `kubernetes`,
`serena` and `browser-use`; if you use `google-drive` with `GDRIVE_CREDENTIALS`; if an entry of
yours runs `npx` without `-y` and without a version; or if you use first-party Skills.
`pmcp doctor` names the keys that a server does not get. [MIGRATING.md](MIGRATING.md) shows how
to find out, what to do, and how to roll back to 8.2.0. To stay on 8.x for now, pin `pmcp<9`.

### Upgrading from 8.1

You can install the newest version in one step: do what this section and the
one above say.

Most people need to do nothing. 8.2.0 concerns you if the `env` of a local server has a
line such as `"PGPASSWORD": "${PGPASSWORD}"`, which now passes on the variable that you
exported; if you export a variable whose name ends in `_HEADERS`, `_PW` or `_CREDS` for a
server whose address is in a project's `.env` files, or that an agent registered; or if you
use first-party Skills. The [8.1 → 8.2 guide](MIGRATING.md#upgrading-from-81-to-82) shows how
to find these servers, what to do, and how to roll back to 8.1.0.

### Upgrading from 8.0

You can install the newest version in one step: do what this section and the
two above say.

8.1.0 concerns you if a project's `.env` files have the address of a server and you
export a key or password for that server, or one that your `~/.npmrc` uses; if a
server got npm settings, packages or a Node version from the directory pmcp runs in
or one above it; if an agent or a shell that you run as a server signs in to this
gateway; or if you use first-party Skills.
The [8.0 → 8.1 guide](MIGRATING.md#upgrading-from-80-to-81) shows how to find these
servers, what to do, and how to roll back to 8.0.0.

### Upgrading from 7.x

You can install the newest version in one step: do what this section and the
three above say.

8.0.0 needs Python 3.12 or newer. On an older one, the upgrade commands report no
error and stay on the last 7.x, which gets no more fixes. If you have settings or
an exported key of your own for a server, a project's `.env` files give that
server only its key, and no address or ID.
The [7.x → 8.0 guide](MIGRATING.md#upgrading-from-7x-to-80) shows which Python runs
pmcp, how to find the servers that lose a value, and how to roll back to 7.1.0. To stay on 7.x for now, pin `pmcp<8`.

### Upgrading from 7.0

You can install the newest version in one step: do what this section and the
four above say.

7.1.0 concerns you if you approved a project's `.mcp.json` or
`.pmcp/manifest.yaml`, and your own `~/.pmcp/manifest.yaml`, `~/.mcp.json` or
`-c` file says something about the same server. A server that the project
configures gets no variables or arguments from your own overlay any more, and a
project's overlay changes nothing about a server in your own config files. If you
work with project files, the upgrade is recommended.
The [7.0 → 7.1 guide](MIGRATING.md#upgrading-from-70-to-71) shows how to find these
servers, and how to roll back to 7.0.0.

### Upgrading from 6.x

You can install the newest version in one step: do what this section and the
five above say.

From 7.0.0 on, a server that a project's `.mcp.json` or `.pmcp/manifest.yaml`
configures gets its key from that project or from the environment, no longer from
your own store. For each one you use, run
`pmcp secrets set NAME --scope project` once in the project's directory.
If you approved no such file, this does not concern you.
The [6.x → 7.0 guide](MIGRATING.md#upgrading-from-6x-to-70) shows how to find the
servers that need it, and how to roll back to 6.0.0. To stay on 6.x for now, pin `pmcp<7`.

### Upgrading from 5.x

You can install the newest version in one step: do what this section and the
six above say.

In 6.0.0 a call whose tool failed has `ok: false`, and the MCP result around it
`isError: true`, so programs that read gateway answers may have to change. 27
catalog servers also get further variables that you have stored, and `slack`,
`aws-kb-retrieval`, `plane` and `elasticsearch` do not start without their
second one.
The [5.x → 6.0 guide](MIGRATING.md#upgrading-from-5x-to-60) has a checklist, a
section for each change and how to roll back to 5.0.0. To stay on 5.x for now, pin `pmcp<6`.

### Upgrading from 4.x

You can install the newest version in one step: do what this section and the
seven above say.

5.0.0 refuses some things 4.0.1 accepted. 88 of the 124 servers in the
catalog, `github`, `playwright` and `postgres` among them, stay off until you
allow each one with `pmcp trust approve-server NAME`. A gateway over HTTP
without a login serves only the computer it runs on, a policy file that cannot
be read stops the start, and some catalog servers read a key with another name.
The [4.x → 5.0 guide](MIGRATING.md#upgrading-from-4x-to-50), in the same file, has
a checklist for before and after the upgrade, a section for each change and how
to roll back to 4.0.1. To stay on 4.x for now, pin `pmcp<5`.

### Upgrading from 3.x

First read the archived guide below, then the eight sections above: you can
install the newest version in one step.

4.0.0 refuses some things 3.1.0 accepted. Most affect a gateway serving HTTP
in resource-server mode: an audience that is not a URL now needs
`--protected-resource-metadata-url`, and tokens without a `sub` claim need
`--principal-claim`. Downstream servers must negotiate a supported protocol
version, a resource URI two servers list must be read in qualified form, and
`--request-timeout` no longer ends a started HTTP request.
The archived [3.x → 4.0 guide](docs/migrating-3.x-to-4.0.md) has an upgrade
checklist, a section for each breaking change and how to roll back to 3.1.0. To stay on 3.x for now, pin
`pmcp<4`.

### Upgrading from 2.x

3.0.0 refuses several things 2.7.3 accepted. Most importantly, a repository's
`.mcp.json`, `.pmcp/manifest.yaml` and `.mcp-gateway-policy.yaml` are ignored
until you approve them with `pmcp trust approve <absolute path>`.
The archived [2.x → 3.0 guide](docs/migrating-2.x-to-3.0.md) has an upgrade
checklist, a section for each breaking change (with a check, the fix and how
to verify it), and how to roll back. To stay on 2.x for now, pin `pmcp<3`.

> **Capability matching is built-in** — no API key needed. `gateway.request_capability`
> uses a pure-Python matcher that can return direct CLI guidance for installed
> native tools, MCP server candidates, or registry search guidance.

### Configure with `pmcp setup`

PMCP includes a helper that renders ready-to-use MCP client config for Claude and OpenCode.
The generated config only connects your client to the PMCP gateway. Downstream MCP
servers stay lazy until first use unless you add them to `autoStart` in your
`.mcp.json`.

Use `pmcp setup` to print the generated config (default: `--client claude --mode http`):

```bash
pmcp setup --client claude --mode stdio    # Claude local stdio
pmcp setup --client claude --mode http     # Claude shared-service HTTP
pmcp setup --client opencode --mode stdio  # OpenCode local stdio
pmcp setup --client opencode --mode http   # OpenCode shared-service HTTP
```

Named profiles cover the common modes:

```bash
pmcp setup --profile local-stdio                # stdio
pmcp setup --profile shared-local-http          # HTTP on 127.0.0.1:3344
pmcp setup --profile authenticated-shared-http  # HTTP, sends ${PMCP_AUTH_TOKEN} as the bearer token
pmcp setup --profile ci                         # stdio, log level error
```

Write directly into your client config with `--write`:

```bash
pmcp setup --client claude --mode http --write
```

Without `--write`, `pmcp setup` prints the config so you can paste it into:
- Claude: `~/.mcp.json`
- OpenCode: `~/.config/opencode/opencode.json`

Use shared-service HTTP mode when running one PMCP service for multiple sessions or clients. Use single-process stdio mode for local testing.

#### What Claude Code loads at the start of a session

Claude Code [defers MCP tools](https://code.claude.com/docs/en/mcp#scale-with-mcp-tool-search):
it loads only their names and the server's instructions, and fetches a tool's definition
with its own tool search when it needs it. PMCP
[marks four tools](https://code.claude.com/docs/en/mcp#per-tool-alwaysload) to load at the
start instead, so that finding and calling a downstream tool needs no tool search first:
`gateway.catalog_search`, `gateway.describe`, `gateway.invoke` and
`gateway.request_capability`. You can change this with `alwaysLoad` in your `pmcp` entry:

| `alwaysLoad` | Loaded at the start of every session | Size of the definitions |
|---|---|---|
| not set (default) | the four tools above | about 7 KB |
| `true` | all 26 tools | about 24 KB |
| `false` | none | 0 |

- `true` needs Claude Code 2.1.121 or later. A non-interactive session then also waits up
  to 5 seconds at startup for PMCP to connect, so that the tools are there for its first
  request.
- `false` defers the four marked tools only in Claude Code 2.1.287 or later.
- `pmcp setup` does not write the field. `pmcp setup --write` keeps a `true` or `false`
  that is already there, and removes any other value.
- Do not add the field for other clients: some, such as OpenCode, do not allow unknown
  fields.

### Shared Service Mode (Manual)

If you prefer manual config, point each client to the shared HTTP endpoint:

```json
{
  "mcpServers": {
    "pmcp": {
      "type": "http",
      "url": "http://127.0.0.1:3344/mcp"
    }
  }
}
```

Why this mode: PMCP uses a singleton lock (`~/.pmcp/gateway.lock`), so multiple local launches can conflict. One shared service avoids lock collisions and keeps tool state consistent.

Shared gateway state:

- All clients connected to one PMCP HTTP gateway share downstream server connections, pending requests, provisioned tools, and live lifecycle state.
- `gateway.refresh(force=true)`, `gateway.disconnect_server(force=true)`, and `gateway.restart_server(force=true)` can cancel or interrupt downstream work started by another client using the same gateway.
- `gateway.health` and live `pmcp status --verbose` show startup policy observations for downstream servers without exposing secret values.
- `--rate-limit` / `PMCP_RATE_LIMIT` applies per observed source IP on `/mcp`. Localhost clients share one bucket; so do reverse-proxied clients, unless a proxy on the same host sets `X-Forwarded-For`.

Quick verification:

```bash
systemctl --user is-active pmcp
curl -sS http://127.0.0.1:3344/health
```

`/mcp` accepts only `POST` and `DELETE` as of 2.0.0 — a bare `curl` against it returns
`405 Method Not Allowed` with `Allow: POST, DELETE`, so use `/health` for a
liveness check.

### Security

**HTTP transport is unauthenticated by default.** Without a login, pmcp serves only
requests addressed to this computer (`localhost`, `127.0.0.1` or `[::1]`) or to an
address you list. For any non-localhost exposure,
choose an HTTP auth mode and terminate TLS in front of PMCP.

`shared-secret` mode is the backward-compatible single-tenant guard. It accepts
one static bearer value on `/mcp`:

```bash
# Start with bearer auth from the environment
PMCP_AUTH_TOKEN=mysecrettoken pmcp --transport http
```

Avoid passing production tokens with `--auth-token`; command-line arguments can
be visible in process listings on shared hosts. Use the environment variable or
`--auth-token-file <path>` instead.

Clients must then include `Authorization: Bearer mysecrettoken` on `/mcp` requests.
`/health` and `/metrics` remain unauthenticated by design; protect them with
firewall rules, IP allowlists, or reverse-proxy policy before any non-localhost
exposure.

`resource-server` mode makes PMCP validate Authorization Server issued access
tokens as an OAuth 2.1 Resource Server. Configure the HTTP app with a public
issuer, JWKS URL, resource audience, required scopes, and exact allowed origins:

```python
create_http_app(
    mcp_server,
    auth_mode="resource-server",
    resource_server_issuer="https://issuer.example",
    resource_server_jwks_url="https://issuer.example/.well-known/jwks.json",
    resource_server_audience="https://pmcp.example/mcp",
    resource_server_allowed_algorithms=("RS256", "ES256"),
    required_scopes=["pmcp.invoke"],
    allowed_origins=["https://app.example"],
)
```

PMCP validates token signature, issuer, expiry, not-before, and audience. The
`iss`, `exp`, `nbf` and `aud` claims must all be present: a token without `nbf`
gets `401`. The audience is bound to the configured `resource_server_audience` (the server's
canonical resource URI, per RFC 8707); it is never derived from the request
Host header. `resource-server` mode fails closed at startup if the issuer,
JWKS URL, or audience is missing, and `resource_server_jwks_url` must be an
`https` URL and is rejected when its host is a non-public IP literal or
a loopback name such as `localhost` (the accepted form is below). Token
signatures are only accepted for the operator-configured
`resource_server_allowed_algorithms` allowlist (default `RS256`/`ES256`); the
token's own `alg` header is never trusted. JWKS is fetched
asynchronously and cached, so validation never blocks the event loop; an
unreachable JWKS endpoint, or a key set with no usable keys, returns `503`
while an invalid token returns `401`. Each JWKS fetch has a 5 s total timeout
and refuses redirects and responses over 512 KiB; a failed fetch opens a 5 s
backoff shared by the requests waiting on it. A token with an unknown `kid` forces at most one refresh per 10 s; others in that
window are checked against the cached keys. The protected-resource metadata
document (its path is covered under *Authorization discovery* below) publishes
as `resource` the configured `resource_server_audience`, or,
when that is unset, the origin of the configured
protected-resource metadata URL plus `/mcp`, with a scheme-default port such as
`:443` dropped. A path prefix in the metadata URL is not carried over: PMCP
serves MCP at `/mcp` on the address it listens on, and that is the public URL
only when nothing in front of PMCP rewrites the path. Behind a reverse proxy
that strips a path prefix (for example nginx
`location /pmcp/ { proxy_pass http://127.0.0.1:3344/; }`), MCP's public URL
is `https://<host>/pmcp/mcp`; set `--oauth-audience` to that URL so the token
audience names it. Resource-server mode then publishes protected-resource
metadata derived from that audience (see *Authorization discovery* below).

The metadata URL can also be set explicitly: `--protected-resource-metadata-url`
/ `PMCP_PROTECTED_RESOURCE_METADATA_URL`, or `protected_resource_metadata_url`
for applications that embed PMCP with `create_http_app`. Set
`resource_server_audience` to the public MCP URL as well, so the published
`resource` names it, and pick a metadata URL whose path reaches PMCP
unchanged: PMCP serves the metadata at the URL's literal path, so
`https://<host>/pmcp/.well-known/oauth-protected-resource` behind that proxy
arrives as `/.well-known/oauth-protected-resource` and returns `404` by default
([Consiliency/pmcp#334](https://github.com/Consiliency/pmcp/issues/334)).

An application that embeds PMCP can declare what the proxy strips: with
`protected_resource_metadata_strip_prefix="/pmcp"`, PMCP advertises the same
URL and serves the metadata at `/.well-known/oauth-protected-resource`
instead. The same option covers an application that mounts PMCP under the ASGI
`root_path` `/pmcp`. The prefix comes only from this setting, never from a
request header. PMCP refuses to start with one that is not whole leading
segments of the URL's path, or that leaves `/` or a gateway route. The option
needs an explicit `protected_resource_metadata_url`: a URL derived from the
audience does not start with the prefix. A parent application that mounts PMCP
must also run the mounted app's lifespan, which starts MCP sessions;
Starlette's `Mount` does not run it. The option does not change the published
`resource`, so set `resource_server_audience` too. The `pmcp` command has no
flag for it.

Without the option, use the RFC 9728 form for a resource with a path,
`https://<host>/.well-known/oauth-protected-resource/pmcp/mcp`, and forward
that path to PMCP unchanged. An application that mounts PMCP under a
`root_path` must then route that path to the mounted app as well: mounted at
`/pmcp`, it answers at `/pmcp/.well-known/oauth-protected-resource/pmcp/mcp`,
not at the URL's own path. The `resource` is never taken from the request
`Host`. A forged token, including one whose algorithm does not match the
published key's type, gets `401`, never `500`. In resource-server mode over
HTTP, PMCP refuses to start, with a one-line error, if the JWKS URL
(`--oauth-jwks-url`, `PMCP_OAUTH_JWKS_URL` or `resource_server_jwks_url`) is
not an accepted auth URL, or if a required scope is not a single RFC 6749
scope (printable ASCII with no space, quote or backslash; `--required-scope`
and `PMCP_REQUIRED_SCOPES` alike), so every `401`/`403`/`503` it later sends
can be built. An explicit protected-resource metadata URL
(`--protected-resource-metadata-url`, `PMCP_PROTECTED_RESOURCE_METADATA_URL` or
`protected_resource_metadata_url`) that is not an accepted auth URL gets the
same refusal, in any auth mode; such a URL used to be dropped, with the
metadata route silently omitted.

An auth URL is accepted only if it is an absolute `https://` URL whose port,
if it has one, is a number no greater than 65535, and whose host is in
canonical form -- a DNS name of dot-separated labels of 1 to 63 ASCII
letters, digits and hyphens, each starting and ending with a letter or
digit, the last starting with a letter, so never a number (an IDN in its xn-- form); a
dotted-quad IPv4 address with no leading zeros; or a bracketed IPv6 address
with no zone id -- and is a public address or a name that is not a
loopback name (listed below). An IPv6 address that embeds an IPv4 address (IPv4-mapped,
IPv4-translated, IPv4-compatible, NAT64, ISATAP, 6to4, Teredo) must be
public on the embedded address too; the local-use NAT64 prefix
`64:ff9b:1::/48` is refused. Because ISATAP is recognised by its interface
id, an address whose interface id is ISATAP-shaped and embeds a non-public
IPv4 address is refused even under a global prefix: `[2606:4700::5efe:a00:5]`
(10.0.0.5) is refused, as it was before, while `[2606:4700::5efe:808:808]`
is accepted. A host in any other spelling is refused rather
than rewritten, because the HTTP client and a browser would rewrite it
first: `https://１２７.0.0.1/` (full-width digits), `127。0。0。1`, full-width
`localhost`, `127%2E0%2E0%2E1`, `127.0.0.1.` (trailing dot), legacy numeric
and octal forms such as `2130706433` or `0177.0.0.1`, `127.000.0.1`,
`example.123`, `-a.example.com`, `[v1.fe]` and `[fe80::1%25eth0]` are all
refused, as are `bücher.example` (write `xn--bcher-kva.example`),
underscores and empty labels. PMCP strips leading spaces and C0 control
characters, and trailing tabs, CRs and LFs, and nothing else; any
non-printable character left after that strip is refused (control characters
including C1 and DEL, zero-width and bidirectional marks, U+2028, and every
space except the ordinary one), a backslash is refused anywhere in the URL,
and, for a JWKS or metadata URL, so is an ordinary space, a trailing one
included. A DNS name is not
resolved (see below); the names treated as loopback are `localhost`,
`*.localhost`, `localhost6` and `ip6-localhost`. Port 0 is refused.
Userinfo such as `user:pass@` is accepted and dropped. Everything else is
refused, including plain `http://` to any host, loopback hosts too, and
`https://` to a loopback name or address. (Plain `http://` to
`localhost`, `127.0.0.0/8`, `[::1]` or `[::ffff:127.x.y.z]` is accepted in
one place only: a URL the operator types into `gateway.auth_connect`.) For
example, as a JWKS URL or a metadata URL:

<!-- auth-url-rule:begin -->
| URL | Result |
|---|---|
| `https://auth.example.com/jwks.json` | accepted |
| `https://8.8.8.8/jwks.json` | accepted |
| `https://auth.example.com:8443/jwks.json` | accepted |
| `https://user:pass@auth.example.com/jwks.json` | accepted (userinfo dropped) |
| `http://auth.example.com/jwks.json` | refused: plain http |
| `http://127.0.0.1:8080/jwks.json` | refused: plain http |
| `http://localhost/jwks.json` | refused: plain http |
| `https://localhost/jwks.json` | refused: non-public host |
| `https://app.localhost/jwks.json` | refused: non-public host |
| `https://127.0.0.1/jwks.json` | refused: non-public host |
| `https://10.0.0.5/jwks.json` | refused: non-public host |
| `/.well-known/oauth-protected-resource` | refused: not an absolute http(s) URL |
| `ftp://auth.example.com/jwks.json` | refused: not an absolute http(s) URL |
| `https://auth.example.com:abc/jwks.json` | refused: invalid URL |
| `https://auth.example.com:0/jwks.json` | refused: invalid URL |
| `https://auth.example.com/key set.json` | refused: whitespace |
| `https://xn--bcher-kva.example/jwks.json` | accepted |
| `https://１２７.0.0.1/jwks.json` | refused: host not in canonical form |
| `https://127。0。0。1/jwks.json` | refused: host not in canonical form |
| `https://127.0.0.1./jwks.json` | refused: host not in canonical form |
| `https://2130706433/jwks.json` | refused: host not in canonical form |
| `https://[v1.fe]/jwks.json` | refused: host not in canonical form |
| `https://127.000.0.1/jwks.json` | refused: host not in canonical form |
| `https://example.123/jwks.json` | refused: host not in canonical form |
| `https://-a.example.com/jwks.json` | refused: host not in canonical form |
| `https://[::ffff:0:a9fe:a9fe]/jwks.json` | refused: non-public host |
| `https://127.0.0.1\@auth.example.com/jwks.json` | refused: backslash |
<!-- auth-url-rule:end -->

In public auth metadata URLs it rejects hosts written as non-public **IP
literals** — private, CGNAT, link-local, loopback, multicast, site-local, and
unspecified — including IPv4 addresses embedded in IPv6 literals and legacy
numeric forms such as `2852039166`. This is a filter on literals only: a DNS
name is accepted **without being resolved**, so a name that points at an
internal address still passes. PMCP therefore no longer presents such a URL as
one it checked: a server-supplied URL is **relayed unverified and presented as
such** — `UrlElicitationInfo.url_verified`, `AuthMetadataInfo.verified_urls`,
and `AuthChallengeInfo.resource_metadata_url_verified` all default to
unverified, and the caveat is carried in the `next_step` an agent follows and in
CLI output. PMCP does not fetch metadata URLs that a server supplies. The one auth
URL it fetches is the operator's JWKS URL, under the rule above: a DNS name is
accepted without being resolved
([Consiliency/pmcp#211](https://github.com/Consiliency/pmcp/issues/211)). PMCP is still not an
Authorization Server and does not provide dynamic client registration, SSO,
RBAC, billing, or a complete multi-tenant identity service.

Auth mode and OAuth resource-server parameters are configurable from the CLI or
environment (CLI flags take precedence; env values are read only when the flag
is unset):

| Flag | Env var | Purpose |
| --- | --- | --- |
| `--auth-mode {none,shared-secret,resource-server}` | `PMCP_AUTH_MODE` | Select the HTTP auth mode. When unset, PMCP infers `shared-secret` if a token is present, otherwise `none`. |
| `--oauth-issuer` | `PMCP_OAUTH_ISSUER` | Authorization Server issuer (resource-server mode). |
| `--oauth-jwks-url` | `PMCP_OAUTH_JWKS_URL` | Public `https` JWKS URL (resource-server mode). |
| `--oauth-audience` | `PMCP_OAUTH_AUDIENCE` | Canonical resource audience, RFC 8707 (resource-server mode). |
| `--required-scope` (repeatable) | `PMCP_REQUIRED_SCOPES` (comma-separated) | Scopes every token must present. |
| `--principal-claim` | `PMCP_PRINCIPAL_CLAIM` | The one token claim that names the principal each session is bound to (resource-server mode; default `sub`). |
| `--protected-resource-metadata-url` | `PMCP_PROTECTED_RESOURCE_METADATA_URL` | Public `https` protected-resource metadata URL, advertised in challenges and served at its literal path (default unset: derived from the audience in resource-server mode; required for a non-URL audience). |
| `--authorization-server-issuer` (repeatable) | `PMCP_AUTHORIZATION_SERVER_ISSUERS` (JSON array of strings) | Issuer identities advertised in `authorization_servers` (default unset: the `--oauth-issuer` in resource-server mode, nothing otherwise). |
| `--allowed-origin` (repeatable) | `PMCP_ALLOWED_ORIGINS` (comma-separated) | Origins permitted on `/mcp`, such as `https://pmcp.example.com`; their hosts are accepted in the `Host` header too. [Which requests need it](#security). |

**Authorization discovery (resource-server mode).** Normal resource-server startup publishes protected-resource metadata when explicitly configured or derivable under the public-URL rule. Non-public derived URLs keep startup behavior with one warning and no metadata advertisement; explicit invalid URLs fail startup. `authorization_servers` now contains the validating issuer identity, not its metadata-document URL. The deprecated `authorization_server_metadata_url` parameter remains a document hint. Advertisement and validation issuer sets must agree exactly at startup, including trailing slash.
With `--protected-resource-metadata-url` unset (the default) and an audience
that is an absolute http(s) URL, PMCP derives
`scheme://authority/.well-known/oauth-protected-resource<audience path>` (RFC
9728 section 3.1; the root well-known URL for an empty or `/` path; query and
fragment dropped) from the configured audience only, never from the request's
`Host`, `Forwarded` or `X-Forwarded-*` headers. `--oauth-audience
https://pmcp.example/mcp` therefore publishes
`https://pmcp.example/.well-known/oauth-protected-resource/mcp`. The URL goes
through the same public auth URL rule as every other auth URL: if the derived
URL is refused (a loopback or private IP literal, `localhost`, plain `http://`),
PMCP logs one fixed warning, advertises no metadata and serves no metadata
route, and its challenges name the audience (`resource="..."`) as before; the
rule is not relaxed for such audiences. An explicitly configured URL that is
refused stops startup instead. An audience that is not an absolute http(s) URL
(for example `api://pmcp` or a bare name) cannot be derived from: PMCP refuses
to start in resource-server mode unless `--protected-resource-metadata-url` is
set. The metadata route is served at the URL's literal path, path-scoped forms
and a `;params` suffix included (`{` and `}` are literal characters, not route
parameters), matched against the whole request path. A metadata URL must be
printable ASCII with no quote, backslash or whitespace, and its path must be
non-empty, without `%`, an empty segment (`//`) or a `.`/`..` segment, and not
a gateway route (`/mcp`, `/health`, `/metrics`): an explicit one (an empty value
included) that breaks this stops startup, a derived one gets the same warning
and no advertisement as a non-public one, as does a URL audience with a
whitespace or other non-printable character (a tab, CR or LF included). The URL
advertised is the one checked, as stored (a trailing newline or leading space
removed).
`authorization_servers` lists issuer identities: `--authorization-server-issuer`
(repeatable) / `PMCP_AUTHORIZATION_SERVER_ISSUERS` (a JSON array of strings) /
`authorization_server_issuers`, defaulting in resource-server mode to the
validating issuer (`--oauth-issuer` / `PMCP_OAUTH_ISSUER`); outside
resource-server mode it is published only when that list is set. The issuer
URL syntax and agreement checks below apply only when metadata is published:
without it they are skipped and startup is as before. The variable is read only
for the HTTP transport, where, when set, it must still be a JSON array of
strings whether or not metadata is published: an empty value stops the start.
Each issuer must be an absolute http(s) URL with no whitespace, user information, query or
fragment, and is advertised exactly as written. In resource-server mode the
advertised set must equal the validating issuer exactly -- compared as strings,
so `https://issuer.example` and `https://issuer.example/` differ -- or PMCP
refuses to start when metadata is published; a list that repeats the issuer is accepted, a list that adds
another issuer is not, because PMCP validates tokens from one issuer. The
`create_http_app` parameter `authorization_server_metadata_url` is deprecated:
it is still accepted as a metadata-document hint, logs a fixed deprecation
warning, and no longer populates `authorization_servers` (it used to be
published there); PMCP neither strips suffixes from it to guess an issuer nor
fetches it. Both the `401` for a missing token and the `403` for insufficient
scope carry `resource_metadata` and the configured required scopes in `scope`,
and `scopes_supported` in the metadata lists the same scopes (or
`declared_scopes` when an embedding application sets it); `offline_access` is
never advertised in either, although a token still needs it when it is
required. Shared-secret and `none` modes derive nothing and publish no issuer
by default.

**Principal-bound sessions (resource-server mode).** Resource-server sessions are bound to the verified issuer and selected principal claim. Tokens without a usable selected claim are refused. `--principal-claim` (default `sub`) selects one claim for all tokens. Rotation preserving identity works; authorization is checked on every request. This is session binding, not tenant isolation or shared-service deployment policy.
A session opened with one principal's token answers another principal's
token exactly as an unknown session does (`404 Session not found`), and a new
token for the same issuer and principal value keeps working on the session.
"Without a usable selected claim" means the claim is absent, is not a string,
or is empty or only whitespace; such a token gets `401` with
`error="invalid_token"`, and a token with no `sub` that used to be accepted is
now refused unless `--principal-claim` names a claim it carries. The selected
claim's value is used exactly as the token carries it (surrounding spaces and
Unicode are significant), and the claim name is one top-level claim, read
literally: a dot is part of the name, never a path, and no other claim is
tried when it is missing. Choose a claim that stays the same for one user and
differs between users. PMCP refuses to start if the name is blank, has
surrounding whitespace or a non-printable character, or is one of `iss`, `aud`,
`azp`, `client_id`, `scope`, `scp`, `iat`, `nbf`, `exp`, `jti` or `typ`.
`PMCP_PRINCIPAL_CLAIM` is read only from the gateway's own environment, never
from a project file. Shared-secret mode keeps one identity for every holder of
the secret, and `none` mode binds nothing.

**Origin and Host checks.** pmcp looks at two headers before it serves a
request on `/mcp`, and answers `403` if one does not fit:

- **`Host`, without a login:** the request must be addressed to this computer:
  `localhost`, a name under `localhost`, `127.0.0.0/8` or `[::1]`, with any port.
  Without a login pmcp cannot tell who sends a request, so one from elsewhere needs
  a login, or its address in the list below. The answer says so.
- **`Host`, with a login:** checked only when you set `--allowed-origin`. The host
  must then be loopback, the host of a listed origin, or the gateway's own
  resource host (`--oauth-audience` / protected-resource metadata URL).
- **`Origin`, in every auth mode:** a request that carries this browser header is
  served only if the origin is loopback, the same as the request's `Host`, or
  listed. Clients that are not browsers send none, and pass.

`--allowed-origin` (or `PMCP_ALLOWED_ORIGINS`) is the list for both headers.
Write the address clients use, with `http://` or `https://`; for `Host` its port does not
matter:

```bash
pmcp --transport http --host 192.168.1.5 --allowed-origin http://192.168.1.5:3344
```

The list is not a login: anyone who can reach the port can use a gateway without
one. Prefer `PMCP_AUTH_TOKEN` for every address but this computer's own. These need one of
the two:

- a LAN address or host name, a WSL or virtual machine's address, a container name, or
  `host.docker.internal`. A Docker or WSL port that you reach as `localhost` works as it is;
- `0.0.0.0` as the client's address: use `127.0.0.1` instead;
- a proxy or tunnel that passes a public name on, such as Caddy. List that public
  address.

A gateway without a login that listens beyond this computer (`--host 0.0.0.0`, say)
logs a warning at the start. `/health` and `/metrics` answer at every address.

**Assumptions and trust model:**

- PMCP binds to `127.0.0.1` by default — not safe to expose publicly without
  an HTTP auth mode (`PMCP_AUTH_TOKEN` for `shared-secret`, or
  `resource-server`).
- User-scoped and explicitly configured sources (`~/.mcp.json`, an explicit
  `--config`, an explicit `--policy`) are trusted inputs — treat them like code.
  A project-scoped `.mcp.json`, `.pmcp/manifest.yaml` or
  `.mcp-gateway-policy.yaml` (or `.json`) checked into a repository is **not**
  trusted until you approve it with `pmcp trust approve <absolute path>`; until then it is
  ignored, and approval is keyed to the file's exact bytes, so editing an
  approved file revokes the approval. The command prints what the file sets up,
  and approves no file for which it cannot; with `--dry-run` it only prints. See
  the *v13 trust boundary* section of
  [`SECURITY.md`](SECURITY.md) for the full model.
- Secrets you export in the shell that starts PMCP are inherited by child MCP
  server processes; protect them accordingly. There are four exceptions: a server of PMCP's
  catalog gets only [the keys that are meant for it](#exported-keys-and-the-servers-of-the-catalog), a server does
  not get what looks like a key [beside an address from a project's `.env` files](#exported-keys-beside-a-projects-address),
  nor does one that [an agent registered](#discovered-packages-need-an-operators-approval), and no
  server inherits `PMCP_AUTH_TOKEN` or `PMCP_FEEDBACK_TOKEN`, which are PMCP's own.
  If you run an agent or a shell as a server and it has to sign in to this gateway, write
  the token in the `env` of its entry. Keys that PMCP itself loads from a
  project `.env` or `.env.pmcp` are **not** propagated to spawned servers — only
  a server's own declared credential is — so a repository's `.env` cannot bleed
  into every downstream server.

**Production background service (Linux systemd):**

```ini
# ~/.config/systemd/user/pmcp.service
[Unit]
Description=PMCP MCP Gateway

[Service]
Environment=PMCP_AUTH_TOKEN=replace-with-secret-token
ExecStart=/usr/local/bin/pmcp --transport http
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now pmcp
```

Or with nohup:

```bash
cd ~ && PMCP_AUTH_TOKEN=replace-with-secret-token nohup pmcp --transport http > /dev/null 2> ~/pmcp-stderr.log &
```

The gateway writes its own log to `.pmcp/logs/gateway.log` relative to its
working directory (rotated at 1 MB, 5 backups), so started from `~` as above —
or as a systemd user service, whose working directory is your home — it lands
in `~/.pmcp/logs/gateway.log`. If pmcp refuses to start, for example because of a
broken policy file or a setting that is not a number, the reason is there too. A refusal
before the log is open, such as an option pmcp does not know, goes to stderr only: read
`~/pmcp-stderr.log`, or `journalctl --user -u pmcp` for the service. Don't redirect stderr onto `gateway.log`
itself: every line would be written twice. `~/pmcp-stderr.log` is not rotated; each
start begins it anew.

### TLS / Reverse Proxy

PMCP's HTTP transport is **plaintext**. For any exposure beyond localhost, terminate TLS at a
reverse proxy and forward to `127.0.0.1:3344`. Keep `--host 127.0.0.1` (the default) so PMCP
only listens on the loopback interface.

**Nginx** (`/etc/nginx/sites-available/pmcp`):

```nginx
server {
    listen 443 ssl;
    server_name pmcp.example.com;

    ssl_certificate     /etc/letsencrypt/live/pmcp.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/pmcp.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:3344;
        proxy_set_header Authorization $http_authorization;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
    }
}
```

**Caddy** (`Caddyfile`):

```
pmcp.example.com {
    reverse_proxy 127.0.0.1:3344
}
```

Caddy handles TLS automatically via Let's Encrypt.

Set a login behind a proxy: one that sends its upstream address as `Host`, as this Nginx
example does, counts as this computer, so the `Host` check does not tell its clients apart.

### Other MCP Clients

PMCP works with any MCP-compatible client. Below are configuration examples for popular clients.

#### Codex CLI

Add to `~/.codex/config.toml` (verify in the Codex documentation):

```toml
[mcp_servers.pmcp]
command = "pmcp"
args = []
```

#### Gemini CLI

Add to `~/.gemini/settings.json` (verify in the Gemini CLI documentation):

```json
{
  "mcpServers": {
    "pmcp": {
      "command": "pmcp",
      "args": []
    }
  }
}
```

> **Note**: Configuration paths and formats vary by client. Verify the exact location and format in each client's official documentation.

If a client refuses the gateway's tools because their names contain a dot, see [Tool Names Without Dots](#tool-names-without-dots).

### Your First Interaction

```
You: "Take a screenshot of google.com"

Claude uses: gateway.invoke {
  tool_id: "playwright::browser_navigate",
  arguments: { url: "https://google.com" }
}
// Then: gateway.invoke { tool_id: "playwright::browser_take_screenshot" }

Returns: Screenshot of google.com
```

`playwright` is [off until you allow it](#some-catalog-servers-are-off-until-you-allow-them). The
first call answers with the command: `pmcp trust approve-server playwright`.

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                        Claude Code                          │
│  Only connects to PMCP (single server in config)            │
└────────────────────────────┬────────────────────────────────┘
                             │
                             ▼
┌─────────────────────────────────────────────────────────────┐
│                          PMCP                               │
│  • 26 meta-tools by default (catalog, invoke, tasks, etc.)  │
│  • Compact cards and on-demand argument summaries           │
│  • Policy enforcement (allow/deny lists)                    │
└────────────────────────────┬────────────────────────────────┘
                             │
        ┌────────────────────┼────────────────────┐
        ▼                    ▼                    ▼
┌───────────────┐  ┌─────────────────┐  ┌─────────────────┐
│  Explicit     │  │    Manifest     │  │  Custom Servers │
│  autoStart    │  │   servers on    │  │  (your own MCP  │
│  servers      │  │     demand      │  │  servers)       │
└───────────────┘  └─────────────────┘  └─────────────────┘
```

**Key principle**: Users configure ONLY `pmcp` in Claude Code.
The gateway discovers and manages all other servers.

### Why Single-Gateway?

1. **Compact discovery** - Search downstream tools through one catalog
2. **No restarts** - Provision new servers without restarting Claude Code
3. **Consistent interface** - Call downstream tools through `gateway.invoke`
4. **Policy control** - Centralized allow/deny rules

## Gateway Tools

The default interface defines **26 meta-tools**. Operator policy can narrow the set available to a client.

Tool annotations are preserved as untrusted hints only; policy and safety notes
continue to use PMCP's own risk model. When a tool schema omits `$schema`, PMCP
reports the JSON Schema dialect as `https://json-schema.org/draft/2020-12/schema`.
See [SPEC_COMPLIANCE.md](SPEC_COMPLIANCE.md) for the current MCP specification
compliance matrix and next-revision tracking checklist.

### Tool Names Without Dots

Some hosts refuse or rewrite a tool name that contains a dot. For such a host,
export `PMCP_HOST_SAFE_TOOL_NAMES=1` in the gateway's environment, for example
in the `env` of the host's own entry for pmcp:

```json
{
  "mcpServers": {
    "pmcp": {
      "command": "pmcp",
      "args": [],
      "env": { "PMCP_HOST_SAFE_TOOL_NAMES": "1" }
    }
  }
}
```

The gateway then lists `gateway_invoke` instead of `gateway.invoke`, and so on
for every tool below. Only one set is listed.

- The default stays dotted, and pmcp does not detect the host. The dotted names
  stay, and no removal is planned.
- A call may use either spelling, whichever is listed.
- Tool descriptions, startup instructions, error texts, next steps and the code
  execution guide use the listed names. This README, the command line, the
  first-party Skills files, `/health`, and text that is not pmcp's (your
  `custom_instructions`, downstream descriptions and results) do not change. The
  exception is an error that quotes a downstream server: a gateway tool named in
  the quote is respelled too.
- pmcp decides and records with the dotted name only. Write
  [policy](#policy-file) rules for `gateway.invoke`; they also cover
  `gateway_invoke`. Audit records, audit events and logs say `gateway.invoke`.
- **Permission rules in your host name the tools as listed.** Update them when
  you turn this on: a rule against `gateway.provision` does not match
  `gateway_provision` there.
- The value is `0` (default) or `1`, read when the gateway starts; any other
  value stops it from starting. Like
  `PMCP_STRICT_TOOL_HINTS`, it is ignored when it comes from a dotenv file or a
  pmcp store. A shared HTTP gateway lists the same names to every client.
- Upgrade the `pmcp` command line together with the gateway. An older one looks
  for the dotted names: against a gateway with this setting on, its `pmcp status`
  shows no live data and its `pmcp update` and `pmcp auth connect` fail with
  `Unknown tool`.

### Core Tools

| Tool | Purpose |
|------|---------|
| `gateway.catalog_search` | Search online tools for compact cards with availability, execution hints and schema dialect. A query may also return CLI hints and registry candidates. Set `include_offline=true` to include cached offline cards and, with a query, possible `manifest_candidates` |
| `gateway.describe` | Get an argument summary and available metadata such as output schema, annotations, task support, icons and schema dialect |
| `gateway.invoke` | Call a downstream tool with required argument key checking, including task-augmented execution for task-capable tools |
| `gateway.refresh` | Reload backend configs; unchanged online servers stay connected, and removed, changed or failed ones are stopped or restarted. Refuses while requests or active MCP tasks are pending unless `force=true` |
| `gateway.health` | Get gateway and server health status |
| `gateway.config_status` | Read effective config and startup/auth status with source attribution |
| `gateway.get_startup_policy` | Read persisted `autoStart` and legacy `disableAutoStart` entries by source |
| `gateway.set_startup_policy` | Preview or explicitly apply `autoStart` add/remove/set operations against one selected source |

PMCP checks that required downstream argument keys are present; it does not
fully validate downstream argument or output schemas. Type mismatches are
forwarded to the downstream tool. Gateway-owned arguments (such as `tool_id`
and `options`) still pass the gateway's schema validation. An argument that a
gateway tool does not declare is refused, at the top level and inside objects
such as `options`: the error names the tool and the arguments accepted there,
and does not repeat what was sent. A downstream tool's own arguments, inside
`arguments`, are not checked this way. Gateway schema
derivation only inlines local `#/$defs/` references and rejects other `$ref`
values locally. Downstream schemas containing external references remain data;
PMCP does not fetch them.

The policy's redaction patterns apply to a task's result, and to a plain
`gateway.invoke` result only when the call sets `options.redact_secrets: true`.
Only `options.redact_secrets: false` turns them off for a task's result; other
`options`, such as `max_output_chars`, change nothing about it. Values PMCP
resolved from `op://` references are always removed.

Resources in the `content` of a tool result follow the rules of
[prompts](#prompts), also in a task result and in a task's `raw`:

- A resource link or embedded resource has the URI under which `resources/read`
  finds it at the server that sent it, so it can be a `pmcp://resource/...` URI.
  A web address that no server lists stays as it is. Redaction comes first, so a
  URI with a redacted part cannot be read.
- If a result does not fit the output limit with these URIs, they arrive as
  `[REDACTED]` or empty. This can also happen in a result that is cut and
  redacted. Ask for fewer results, or raise the limit, to get them.
- An embedded resource that `resources/read` would refuse with
  `Resource blocked by policy` is replaced by a short text that says it was
  withheld. The rest of the result is returned, because the tool already ran.
- `structuredContent` and ordinary text have no fixed place for resources, so
  neither rule covers them. A server can repeat a resource there. Deny the tool
  or the server if you must keep its content from clients. In a redacted result
  that arrives as text, because it was cut or is no longer valid JSON, a `uri` in
  `structuredContent` can change like the others.

A server that answers with a `result` that is not a JSON object gives an error at
once: `downstream sent a result that is not a JSON object`.

A failed call says so in two places. Audit records call it `failure`, or `refused` or
`denied` if pmcp did not let it run:

- The answer has `ok: false`. For `gateway.invoke` and `gateway.tasks_result` that
  includes a tool that ran and answered `isError: true`. The tool's own answer is
  then in `result`, under the same output limit and redaction as any other.
- The MCP result of the gateway tool has `isError: true`, for every gateway tool
  whose answer has `ok: false` or is only `{"error": true, "message": ...}`. Its
  text is still the whole JSON answer, with `errors`, `auth_state` and `next_step`.

Some answers report a state and have no `isError: true`, so read their `status`:
`gateway.tasks_get` for a failed task, `gateway.provision_status` for a failed job,
and `gateway.cancel`, also when it answers `refused` or `not_found`.

`task: {"enabled": false}` in `gateway.invoke` means "no task", the same as
leaving `task` out. A tool that requires tasks runs as one either way.

### Lifecycle Tools

| Tool | Purpose |
|------|---------|
| `gateway.connect_server` | Connect or start a known configured, manifest/provisioned, or registered discovered server |
| `gateway.disconnect_server` | Runtime-stop a server without editing `.mcp.json` or changing `autoStart` |
| `gateway.restart_server` | Runtime-stop then reconnect a server without changing persistent config |

### Capability Discovery Tools

| Tool | Purpose |
|------|---------|
| `gateway.request_capability` | Natural language capability matching that can return direct CLI guidance or MCP server candidates |
| `gateway.sync_environment` | Detect platform and available CLIs |
| `gateway.provision` | Install and start MCP servers on-demand |
| `gateway.update_server` | Fetch the latest version of an MCP server package and restart the server. Refuses a version-pinned or discovered server; pending requests need `force=true` |
| `gateway.auth_connect` | Store API-key credentials or acknowledge URL-mode elicitation and retry provisioning |
| `gateway.submit_feedback` | Preview/submit technical PMCP feedback issues to GitHub |
| `gateway.provision_status` | Check installation progress |
| `gateway.search_registry` | Search the MCP Registry for external servers by words that a server's name contains; the words are sent to the registry. Each result names the registry its package is in (`registry_type`), and `truncated` and `note` say when servers can be missing |
| `gateway.register_discovered_server` | Register an npm package from a registry result for provisioning, pinned to its resolved npm version; provisioning needs operator approval (see [Discovered packages](#discovered-packages-need-an-operators-approval)) |

### Monitoring Tools

| Tool | Purpose |
|------|---------|
| `gateway.list_pending` | List pending tool invocations with health status |
| `gateway.cancel` | Cancel a pending tool invocation |
| `gateway.tasks_list` | List brokered downstream MCP tasks by opaque task ID |
| `gateway.tasks_get` | Get current status for one downstream MCP task |
| `gateway.tasks_result` | Fetch and process a downstream MCP task result |
| `gateway.tasks_cancel` | Cancel a downstream MCP task |

`gateway.refresh` is intentionally conservative in shared-service mode. If a
downstream request or active MCP task is in flight, refresh returns `ok=false`
without disconnecting or reconnecting servers. Use `gateway.list_pending` to
inspect active PMCP request IDs and `gateway.tasks_list` to inspect downstream
MCP task IDs, then retry with `force=true` only when cancelling that work is
acceptable.

`gateway.disconnect_server` and `gateway.restart_server` follow the same
shared-service disruption policy for the target server: they refuse while that
server has pending requests or active MCP tasks unless `force=true`. With
`force=true`, only pending requests and active tasks for the named server are
cancelled. These controls are runtime-only; they free local resources and update
live gateway state, but they do not edit `.mcp.json`, remove server definitions,
or change `autoStart`. In HTTP shared service mode, stopping or restarting a
downstream server can affect other clients using the same PMCP gateway.

MCP task IDs are downstream server identifiers and remain distinct from PMCP
pending request IDs such as `server::local_id`. Use `gateway.cancel` only for
PMCP request IDs from `gateway.list_pending`; use `gateway.tasks_cancel` for MCP
task IDs. The number in `server::local_id` is a handle of pmcp's own, not the id
that was sent to the server. `gateway.tasks_cancel` answers `ok: true` only when
the task is over. `ok: false` with `status: "unconfirmed"` means the server did
not confirm the cancel and the task may still be running: check it with
`gateway.tasks_get`, or cancel it again.

Task records are transient in-memory gateway state. PMCP can bind
visibility to the server and requestor context it observes, but unauthenticated
local transports cannot provide cross-user authorization isolation.

### Auth And Elicitation

PMCP reports downstream authorization as structured, non-secret state. Gateway
outputs and health rows may include `auth_state` values of `none`,
`missing_auth`, `credential_unavailable`, `credential_rejected`,
`insufficient_scope`, `elicitation_required`, `policy_denied`, or
`unknown`, plus optional `next_step`, `auth_methods`, scope names, sanitized
metadata URLs, and URL-mode elicitation summaries.

Supported flows:

- Local API-key servers continue to use env-store credentials. When
  `gateway.provision` reports `auth_state="missing_auth"` and
  `auth_mode="api_key"`, call `gateway.auth_connect` with a credential and PMCP
  stores it in the selected user or project env file. User scope writes
  `~/.config/pmcp/pmcp.env`; project scope writes `<project>/.env.pmcp`. Project
  scope is useful for local development and CI workspaces, while user scope is
  better for credentials that should follow one operator across projects. A server
  that a project configures itself
  [gets only the project's key](#a-server-that-a-project-configures).
- Remote bearer headers use env placeholders such as
  `Authorization: Bearer ${REMOTE_API_TOKEN}`. PMCP resolves placeholders from
  the process environment, then the user env store, then the project env store;
  `op://` references are refused there. Status, doctor, health, and feedback
  output only show required or missing env var names, not the resolved header
  value.
- The gateway itself has no tenants: its remote connections never read a tenant
  file, and no config key, flag or env var changes that (see
  [Consiliency/pmcp#353](https://github.com/Consiliency/pmcp/issues/353)). For
  applications that embed PMCP there is
  `pmcp.remote_auth.resolve_remote_headers_for_tenant`, which reads
  `<project>/.pmcp/tenants/<tenant_id>/pmcp.env` and reports missing env var
  names without header values. **By default it also reads the operator's
  credentials**: the process environment and the user store, which both win over
  the tenant's file, then the project's credentials loaded at startup. Pass
  `include_process_env=False` to read the tenant's file alone.
- Remote authorization discovery is diagnostic-only. PMCP can preserve and report
  OAuth Protected Resource Metadata, Authorization Server Metadata, OpenID
  Connect discovery, Client ID Metadata Document URLs, and declared scopes when a
  server or `WWW-Authenticate` challenge provides them.
- URL-mode elicitation is out of band. PMCP returns a sanitized URL and
  `elicitation_id`; complete that URL flow outside PMCP, then acknowledge it with
  `gateway.auth_connect(auth_mode="url_elicitation", elicitation_id=..., consent_acknowledged=true)`.

PMCP is not an authorization server and does not implement enterprise SSO,
Cross-App Access, DPoP, workload identity federation, or third-party refresh
token storage. Do not paste OAuth codes or third-party credentials into
URL-mode gateway calls.

### Subordinate MCP Updates

- `gateway.update_server` is the phase-1 update path for subordinate MCPs.
- `pmcp update <server>` and `pmcp update --all` call the same gateway update workflow.
- Update information is reported on request by `gateway.update_server`; the gateway does not volunteer unprompted "update available" notices. It cannot observe which package version a running server is actually executing, so a volunteered notice could be wrong in either direction (Consiliency/pmcp#150).
- After an update, the message names the newest published version and the one pmcp had on record before, or says that it is unchanged or not known.
- **npm package identity comes from npm's own parser, or not at all.** For an `npx`/`npm` server the gateway asks the host npm's own `nopt`, config definitions and `npm-package-arg` which package that command line would run, and **refuses** rather than guess when anything could redirect resolution — a `cwd` inside a node project, `NODE_OPTIONS` or an `npm_config_*` variable in the server's env or the gateway's own, `PATH`, `HOME`, `NODE_PATH`, `PREFIX` or an `nvm_*` variable in the server's env, or any flag beyond `--yes`/`--package`. A refused server keeps working; it just loses auto-update and version reporting, and refreshes its cached descriptions every cycle. Where node is not installed the gateway falls back to its own flag tables, which is the pre-2.5.2 behaviour (Consiliency/pmcp#195).

**What runs before the restart.** `gateway.update_server` fetches the newest
version first, and asks the policy again right before that.

- **A server with variables of its own** is only downloaded. It is one if its
  entry or your overlay sets a variable, if its catalog entry names one, such as a
  key, or if `uvx` starts it with an env file. For an npm or Python package pmcp
  runs `node --version` or `python --version` with the new package installed, not
  the server. A new version that does not start is noticed at the restart.
- **Any other npm or Python server** is run once with `--help`. If that fails, the
  update ends and the server keeps running as before.

The download gets none of these: what the entry or overlay sets, the key pmcp
looked up, what an `op://` reference stands for, the variables that the server's
catalog entry names, and an exported variable with the same value as one of
them, if that has 8 characters or more. What the download may need stays, also
from the entry: `PATH`, `HOME`, proxies, certificates, and the settings of the
package managers (`UV_*` except `UV_ENV_FILE`, `PIP_*`, `NPM_*`, `CARGO_*`,
`DOCKER_*`, `NODE_AUTH_TOKEN`). Install scripts of the package and its
dependencies can read those, and any other variable that you exported for the
gateway, apart from [the keys that the server does not
get](#exported-keys-and-the-servers-of-the-catalog).

**The environment across the update's probe window.** `gateway.update_server`
probes for a new package version and then re-resolves the server config before
restarting anything. Two different kinds of environment change behave
differently across that window, and they are not one rule:

- A **config-driven** change is **refused**. That means anything resolved into
  the server's `env` — which includes every manifest credential, since a
  manifest credential is resolved into the server config at load time. If it
  changes while the probe is running, `update_server` returns `ok=False` and
  does **not** restart: the package is fetched but not activated, and no version
  is recorded. The guarantee is that *the config restarted onto is the config
  that was probed* (Consiliency/pmcp#151). Your change is not lost — rotate a
  credential mid-update and it applies on the **next** update.
- A **genuinely ambient** variable — one set in the gateway's own environment
  rather than in a server's config — is **live at spawn**. It can never cause a
  refusal (both sides of the check derive from the same base environment, so an
  ambient change affects them equally and cancels out), and the restarted server
  receives the value in force when it is spawned, not the one in force when the
  update began. This is the same behaviour as `gateway.connect_server`,
  `gateway.refresh` and auto-reconnect: every spawn path reads the ambient
  environment at spawn time.

Freezing the ambient environment across an update is deliberately not done
(Consiliency/pmcp#162).

### Feedback Telemetry

- PMCP can emit failure feedback hints and generate GitHub issue payload previews for agents.
- The hint comes only with technical failures. A refusal carries none: a server that is off, a policy, a missing key or sign-in, or an unknown tool or server. Nor does a tool's own error.
- Telemetry is technical-only and warns before submission; payloads include PMCP/tool context.
- Disable permanently with `pmcp guidance --telemetry off`.

**Preview is the default; posting is opt-in.** `gateway.submit_feedback` builds the
exact issue payload and a browser URL an operator can open. PMCP posts nothing
itself unless *both* of the following are true, and it never spawns `gh`:

1. **The operator has allowed it.** `pmcp guidance --feedback-submission on` sets
   `guidance.enable_feedback_submission: true` in `~/.claude/gateway-guidance.yaml`.
   It is off by default, `pmcp guidance --feedback-submission off` turns it back
   off, and `pmcp guidance` shows the current value. `enable_telemetry: false`
   overrides it: with telemetry off nothing is built or sent at all.
   An agent's `confirm_submission=true` is the *user's* consent to the payload, not
   the operator's authority to send it, and is not by itself enough to post.
2. **The operator has exported a token.** `PMCP_FEEDBACK_TOKEN` — a dedicated
   GitHub token with permission to open an issue on the destination repository.
   `GITHUB_TOKEN` and `GH_TOKEN` are not read on this path.

**The token must be exported in the shell that starts pmcp.** PMCP refuses a
`PMCP_FEEDBACK_TOKEN` it introduced into its own environment: one stored through
`gateway.auth_connect`, one loaded at startup from PMCP's own credential stores
(`~/.config/pmcp/pmcp.env`, the project `.env.pmcp`), or one a `.env` in the current
checkout supplied. The credential that authorises an outbound post has to come from
you, not from something the agent or the repository could have written.

**The destination is validated.** The default is `Consiliency/pmcp`, this project's
repository. `PMCP_FEEDBACK_REPO` overrides it, under the same rule: an override a
checkout's `.env` introduced is refused, so is one that is not `owner/repo` shaped,
and a refused destination is never rendered into a URL you are handed to open.

Refusals are loud rather than silent. Each one says what to do — the exact
`pmcp guidance` command, or the variable to export — and the ones that can still be
acted on by hand return the payload and a browser URL. If PMCP sent a request and
never saw the response, it says so (`submission_outcome: "dispatched_unconfirmed"`)
and hands back a *search* URL, because the issue may already exist.

## Progressive Disclosure Workflow

If you know the permitted tool ID and its current arguments, you can go
straight to `gateway.invoke`. Check any task collection and audit requirements
before calling. Otherwise, use `gateway.catalog_search` to find an operation
or `gateway.request_capability` for CLI or server suggestions. The steps below
illustrate one possible route.

### Step 1: Request a Capability

```
You: "I need to look up library documentation"

gateway.request_capability({ query: "library documentation" })
```

PMCP can check for local CLIs and suggest servers without starting those
servers. For example, it can suggest a Git command without executing it.

```
gateway.request_capability({ query: "git commits", available_clis: ["git"] })
```

Returns:
```json
{
  "status": "use_cli",
  "message": "Use Bash/direct CLI with 'git'. PMCP is recommending the native command here; it is not executing the command or provisioning an MCP server for this path.",
  "cli": {
    "name": "git",
    "description": "Git version control CLI",
    "available": true,
    "help_command": ["git", "--help"],
    "examples": ["git status --short", "git log --oneline -5"],
    "reason": "Available on PATH"
  },
  "recommendation": "Run 'git' directly via Bash/direct CLI. Use gateway.request_capability again only if you need an MCP server."
}
```

A `use_cli` response is a suggestion. Check that the command is available
and permitted before running it. For a server candidate, check whether you can use
an existing connection. Provisioning is a separate decision.

The documentation request at the start of this step returns
`status: "pick_from_category"`: every server in the best-matching category that
your policy allows, `context7` among them. A query that names an allowed server
returns `candidates`, unless the name is also an available CLI, as with `git`
above; add "mcp" or "server" to the query to get the server. One that matches nothing returns `not_available` with
`search_guidance`. Even when `is_running` is true, confirm that the server
offers the operation you need.

### Step 2: Search Available Tools

Risk hints describe discovery, not authorization. Inferred LOW is unverified by
default. Export `PMCP_STRICT_TOOL_HINTS=1` to floor untrusted LOW to MEDIUM in
`gateway.catalog_search` (including `filters.risk_max`) and `gateway.describe`.
Strict mode defaults off; unset it or export `PMCP_STRICT_TOOL_HINTS=0` to restore
the default filtering. Only the operator's process export is honored, with
exactly `0` or `1`; values loaded by PMCP from stores or dotenv files are ignored.

An operator may set `"trust_tool_hints": true` on a user/custom server definition;
project overrides do not inherit that trust. A manifest-only server can regain
LOW under strict mode only through an operator definition. Apply definition
changes with `gateway.refresh`. Destructive annotations still produce HIGH.
Search and describe expose `risk_hint_source` (`server`, `heuristic`, or `unknown`),
`risk_hint_trusted`, and `risk_hint_basis` (`server`, `heuristic`, or `operator`).
Operator trust changes the basis without erasing the inference source. Old
caches have unknown, unverified provenance; caches store raw inference, never
operator authority or a strict-mode floor. Describe can use offline cached
summaries when no live tool is available; cached summaries have no argument schema.


```
gateway.catalog_search({ query: "documentation" })
```

CLI recommendations are returned separately from MCP tool cards:

```
gateway.catalog_search({ "query": "git" })
```

Returns:
```json
{
  "results": [{
    "tool_id": "github::list_issues",
    "server": "github",
    "tool_name": "list_issues",
    "short_description": "List issues in a repository",
    "tags": ["github", "git", "search"],
    "availability": "online",
    "risk_hint": "low",
    "risk_hint_source": "server",
    "risk_hint_trusted": false,
    "risk_hint_basis": "server"
  }],
  "total_available": 3,
  "truncated": false,
  "cli_hints": [{
    "name": "git",
    "description": "Git version control CLI",
    "available": true,
    "path": "/usr/bin/git",
    "help_command": ["git", "--help"],
    "examples": ["git status --short", "git log --oneline -5"],
    "reason": "Available on PATH"
  }]
}
```

Treat `cli_hints` as suggestions for a local command. They cannot be passed to
`gateway.describe` or `gateway.invoke`. Verify the operation and permissions
before choosing a CLI or MCP tool.

Registry-backed matches can appear as `registry_candidates` in
`gateway.catalog_search` or as `status="candidates"` from
`gateway.request_capability`. They are read-only discovery metadata from the
MCP Registry and may include package identifiers, transport, remote
(streamable-http/sse) endpoints for hosted servers, server-card URLs,
protected-resource metadata URLs, authorization-server metadata URLs,
declared scopes, and placeholder header names. Candidates are deduplicated to
the latest published version. PMCP does not install, connect, or pass
credentials for a registry result until you explicitly register and provision
the selected server.

These two tools look only at the first five pages of the registry's list.
`gateway.search_registry` searches the whole registry for up to five words of its
query. The registry looks for them in server names, not in descriptions, and pmcp reads
at most five pages of matches per call.

**pmcp sends these words, as the agent typed them but in lower case, to the MCP
Registry** (`registry.modelcontextprotocol.io`, or your
[private registry](#private-registry-debugging-opt-in)), and nothing else about you, your
keys or your project; no other tool sends its query there. A word is letters a-z, digits
and hyphens inside it: at least 3 characters, and at most 32, or 12 if a digit is in it.
Common words such as "server" or "for" are left out. Shorter words, numbers and words with
other letters or an apostrophe are passed over. At the first other thing in the query that
is not an ordinary word, such as a path, `NAME=value`, an address or most keys, pmcp stops
and sends nothing of it or after it. This is no filter for secrets: an ordinary word, such
as a name or a password made of letters, is sent as typed. To switch the search off,
[deny the tool](MIGRATING.md#gatewaysearch_registry-sends-its-search-words-to-the-registry).

### Step 3: Check the Argument Summary if Needed

```
gateway.describe({ tool_id: "context7::query-docs" })
```

Calling `gateway.describe` may connect the server. It summarizes argument
names, types and required flags. Nested constraints and allowed values can
be missing. For example, an array of strings can require a specific format
even if the card shows only the item type. Replace template placeholders
with actual values. If a required choice is unclear, check the current
downstream contract before calling.

### Step 4: Invoke the Tool

The shipped `context7` and `playwright` entries leave the package version
unpinned. Confirm the tool ID and arguments against the version you use.

```
gateway.invoke({
  tool_id: "context7::query-docs",
  arguments: { libraryId: "/facebook/react", query: "useEffect cleanup" }
})
```

### Offline Tool Discovery

`gateway.catalog_search` returns online tool cards by default. Set
`include_offline` to include cached cards for offline servers when available.

```
gateway.catalog_search({
  "query": "browser",
  "include_offline": true
})
```

This uses pre-cached tool descriptions from `.mcp-gateway/descriptions.yaml`,
relative to the gateway's working directory. `pmcp refresh` writes the same file
by default, so run it from the directory the gateway runs in:

```bash
pmcp refresh
```

A cached `gateway.describe` summary lacks the argument schema. An empty
argument list alone cannot tell you whether the tool accepts `{}`.

A query with `include_offline=true` may also return `manifest_candidates`
separately from tool cards. Check `provisionable`, `provision_tool`,
`requires_api_key`, `api_key_available` and `env_var` when evaluating setup.

PMCP fetches the first pages of the MCP Registry live and keeps them in memory for five
minutes; a search is sent each time. PMCP keeps no registry data on disk and does not
read a `registry-cache.json`; you can delete one that is left over. Registry candidates
can coexist with cached offline tool cards without changing `total_available`.

#### Private registry (debugging, opt-in)

By default PMCP discovers only from the public MCP Registry and surfaces
GA-shaped, latest-version entries. Developers debugging their own **private** MCP
servers can opt in with an environment flag (default **off**):

```bash
export PMCP_REGISTRY_ALLOW_PRIVATE=1
export PMCP_REGISTRY_PRIVATE_ENDPOINT=https://registry.internal.example/v0/servers
```

The opt-in can also be set with a top-level `"allowPrivateRegistry": true` in
`.mcp.json` (project if approved, then user, then `--config`; first one that
states it wins). `PMCP_REGISTRY_ALLOW_PRIVATE` overrides the config value only when it is
set. The endpoint must be `https://` (plain `http://` only for `localhost` or a
loopback address) and must not be a link-local, multicast or unspecified address. While it
is missing or not such an address, PMCP asks no registry at all, not the public one either:
`gateway.search_registry` refuses and names the setting, the other tools show no registry
servers, and a registration says that it could not check the package's name.

When enabled, PMCP fetches from the configured private endpoint and tolerates
draft/non-GA `server.json` schema fields, surfacing all versions (including
non-latest entries) for inspection. This is a debugging aid, **not for
production discovery**; with the flag off, behavior is unchanged.

## Dynamic Server Provisioning

PMCP can install and start MCP servers on-demand from a curated manifest.

### Example: Adding GitHub Support

```
You: "I need to manage GitHub issues"

gateway.request_capability({ query: "github issues" })
```

Returns (if not already configured):
```json
{
  "status": "candidates",
  "candidates": [{
    "name": "github",
    "candidate_type": "server",
    "is_running": false,
    "requires_api_key": true,
    "env_var": "GITHUB_PERSONAL_ACCESS_TOKEN",
    "env_instructions": "Create at https://github.com/settings/tokens with repo scope",
    "needs_user_approval": true,
    "approve_command": "pmcp trust approve-server github"
  }]
}
```

`requires_api_key` here reflects the **effective** requirement, not merely
whether the entry declares one — a local server whose manifest entry carries
`api_key_optional_when` and whose own `env` (from `.mcp.json` or a manifest
overlay) sets the named variable reports `requires_api_key: false`
and no `auth_connect` recommendation, even though
the underlying entry still has `requires_api_key: true`. See
[Private manifest overlay](#private-manifest-overlay) below.

### Provisioning

`github` is [off until you allow it](#some-catalog-servers-are-off-until-you-allow-them).
Run this once in your own terminal:

```bash
pmcp trust approve-server github
```

If the operation needs a new server and you have approval to install and
start it, use `gateway.provision` as a separate step.

Set the key if required in the shell that starts PMCP.

```bash
export GITHUB_PERSONAL_ACCESS_TOKEN=ghp_...
```

Then call the gateway tool from your MCP client.

```
gateway.provision({ server_name: "github" })
```

If the result has `status: "started"`, poll `gateway.provision_status` with its
`job_id`. To store the key without restarting PMCP, use `gateway.auth_connect`.

A server that runs with `npx` is ready when it answers pmcp, whether or not it prints a
start message. pmcp stops the installation if there is no answer and no output for 2 minutes,
or no answer after 10 minutes. If a large package was still being downloaded, try again.

## Some Catalog Servers Are Off Until You Allow Them

pmcp's catalog marks the servers that can send something in your name, spend money, change
or delete your data, or reach widely into your computer: for example `playwright`, `github`,
`slack` and `stripe`. Each of them stays off until you allow it once:

```bash
pmcp trust list-servers                       # those you seem to use, and what is on
pmcp trust approve-server playwright github   # one or more names
pmcp trust revoke-server github               # then gateway.refresh, or restart pmcp
```

`approve-server` prints what each server can do. It works at once, without a restart, and for
every version of the server. The other catalog servers, such as `context7`, need no approval.

`list-servers` shows the servers that are off and that you seem to use, with one finished command.
It finds them by what `gateway.provision` installed, by `autoStart`, and by the keys in pmcp's
store, `~/.env` and the environment; it prints names, never values. A key only in the project's
files, or one that could also be for something else, such as `POSTGRES_URL`, is shown apart. It
also shows the project files and packages you approved that let such a server start, with the
command that withdraws each. `--all` lists every server that is off. The log at start and `pmcp
doctor` show the same command.

- **Agents:** when an agent asks for a server that is off, the answer says what the server can
  do and which command turns it on, and tells the agent not to run it. It also has the fields
  `refusal_reason: "server_not_allowed"` and `approve_command`. `gateway.catalog_search` still
  lists the server, with `needs_user_approval: true`.
- **Your own entries are on.** A server with a `command` or `url`, or other settings, in your
  user MCP config or `-c` file, or with a whole entry in your own manifest overlay, needs no
  approval. An empty entry (`{}`), or an overlay that only sets a variable or a version, does
  not turn a server on.
- **Project files** turn a server on only once you approve the file with `pmcp trust approve`,
  which prints the servers of this kind that it finds in the file.
  The list can be incomplete: it knows the packages and addresses in pmcp's catalog. After
  a `pmcp trust revoke` of the file, call `gateway.refresh`: until then its servers can start.
- **What does not turn a server on:** `autoStart`, a `servers.allowlist` or
  `packages.allowlist`, a key that pmcp finds, or a server that was provisioned before. A
  `servers.denylist` or `packages.denylist` wins over an approval.
- **A server that runs,** or that `gateway.provision` still installs, when you revoke it stops
  at the next `gateway.refresh` or restart.
- **What this does not stop.** Whoever can write your files can also write the approval file.
  That is an agent with a shell of its own under your account, and also a server you allowed if
  it can write files or run scripts, such as `filesystem`, `playwright` or `serena`: it could
  allow the others too. pmcp also knows only the names, addresses and packages in its catalog.
  The same software under another package name is not recognised, for example when a
  `packages.allowlist` of yours permits it.

The answers are in `~/.config/pmcp/server_approvals.json`. There is one such file for each
account on the computer, and it counts for every client of a gateway that runs as this account.
If pmcp cannot use the file, because it is damaged, lies in a project checkout, or belongs to
or can be written by another user, all these servers are off, and `pmcp trust list-servers`
says why. In a container or in CI, run the command during setup with the `HOME` the gateway
has. [SECURITY.md](SECURITY.md) lists the limits.

## Optional Eager Startup

Packaged manifest servers do not start automatically. They are lazy by default:
PMCP can discover or provision them from the manifest, then connect on first use.

To eagerly start a server every time PMCP starts, list it in top-level
`autoStart`:

```json
{
  "autoStart": ["playwright", "context7"],
  "mcpServers": {}
}
```

`playwright` also needs your approval, `pmcp trust approve-server playwright`
([why](#some-catalog-servers-are-off-until-you-allow-them)). Without it pmcp skips the server
with the reason `not_allowed`.

Common opt-in choices:

| Server | Description | API Key |
|--------|-------------|---------|
| `playwright` | Browser automation - navigation, screenshots, DOM inspection | Not required |
| `context7` | Library documentation lookup - up-to-date docs for any package | Not required |

Startup policy decisions are visible through `gateway.health` and live
`pmcp status --verbose`. Health rows keep the existing `name`, `status`,
`tool_count`, and `error` fields, and may also include:

| Field | Meaning |
|-------|---------|
| `startup_policy` | `eager`, `lazy`, `skipped`, or `unknown` |
| `startup_source` | Resolver source such as `project`, `user`, `manifest`, `configured`, or `auto_start` |
| `startup_skip_reason` | Machine-readable skip reason such as `policy_denied`, `not_allowed`, `missing_auth`, or `unknown_auto_start` |
| `startup_env_var` | Required environment variable name for missing-auth skips |
| `auth_state` | Machine-readable downstream auth state such as `missing_auth`, `credential_rejected`, `insufficient_scope`, `elicitation_required`, or `policy_denied` |
| `next_step` | Non-secret suggested next action when an auth state needs operator action |

For persistent administration, use the config tools:

```
gateway.config_status({})
gateway.get_startup_policy({})
gateway.set_startup_policy({
  "operation": "add",
  "names": ["context7"],
  "source": "project"
})
```

`gateway.set_startup_policy` is preview-only by default. To write, select exactly
one `source` or `path` and pass both `"apply": true` and `"dry_run": false`.
The writer updates only top-level `autoStart`, preserves unrelated `.mcp.json`
keys and server definitions, writes atomically, and returns a refresh next step
instead of silently reconnecting servers. Diagnostics report stale `autoStart`,
legacy `disableAutoStart` conflicts, policy-denied rows, and missing-auth rows
without printing secret values.

To downstream servers, PMCP advertises its installed package identity (`pmcp`
and `pmcp.__version__`), and it accepts their selection of `2025-11-25`, `2025-06-18`, `2025-03-26`
and `2024-11-05`. Every other selected string now fails with
`UnsupportedProtocolVersion`, before initialized or capability listing;
previously any string was accepted. Missing/non-string selections retain the
requested-version fallback. Structured modern version errors (`-32022`) are
terminal. A legacy `-32602` error that carries a usable supported-version list
retries once at a supported intersection, and is refused when there is none.
When that list is missing or unusable, PMCP retries once at `2024-11-05` only
if the error message reads as a protocol-version error; any other `-32602` is
raised as it is, without a retry. An unstructured legacy version exception
retains that single fallback. New initialization attempts prefer
`2025-11-25`. `gateway.health` and `pmcp status --json` can include the
negotiated `protocol_version` and declared server capabilities.

Tools, resource reads and prompt results fail with `UnsupportedResult` for
unsupported interactive, upload, state-only or tagged task results. Unsupported
operations are not replayed. Disabled `_meta["io.modelcontextprotocol/files"]`
metadata is removed as a whole key, including nested metadata in complete and
legacy task results; unrelated metadata and content are preserved. This does
not enable uploads or file transfers. Guard audit events contain only method,
negotiated version, fixed refusal reason and dropped-key/count markers; clean
results emit no guard event. Supported legacy task tools remain available.

Modern MCP task support is conservative. PMCP forwards task-augmented tool calls
only when a tool advertises `execution.taskSupport` and the downstream server
advertises task capability. Required-task tools fail before dispatch if the
server does not advertise task support. Task records are transient gateway state,
not durable PMCP storage.

The tenant code-mode host contract in
`specs/tenant-code-mode-host-contract.md` freezes the PMCP/companion-server
boundary for future hosted sandbox execution. PMCP remains the broker; the
companion tenant server remains the execution authority.

Gateway observability is local and structured. `gateway.invoke` accepts trace
context through `_meta.traceparent`, `_meta.tracestate`, and `_meta.baggage` and
preserves those string values on PMCP-owned downstream request metadata. The
spellings `meta`, `trace_context` and `traceContext` are accepted too. The
same keys are tolerated on HTTP requests. PMCP does not require or configure an
OpenTelemetry exporter.

`gateway.health` may include `gateway_diagnostics` and recent `audit_events`.
Diagnostics report transport/header compatibility, trace support, audit buffer
readiness, auth metadata presence, and rate-limit configuration without secret
values. Audit events are bounded in memory and include method/action, server or
tool identity, protocol version when known, task ID when present, outcome,
latency, auth state, and redacted error text.

PMCP's Streamable HTTP endpoint serves two protocol eras on the same `/mcp`
route, upstream of clients. A client that negotiates through `initialize` is
served the handshake era — `2024-11-05` through `2025-11-25`. A client that
instead sends an `MCP-Protocol-Version: 2026-07-28` header together with a
`params._meta` envelope carrying `io.modelcontextprotocol/protocolVersion`
and `io.modelcontextprotocol/clientCapabilities` is served the modern era —
`2026-07-28` — for `tools/list`, `tools/call`, `resources/list`,
`resources/read`, `prompts/list`, `prompts/get`, and `server/discover`. The
modern era is not reachable through `initialize`; it is selected per request
by those headers. The modern era has no server-initiated **request**
back-channel, so `sampling/createMessage` and `elicitation/create` do not
exist at `2026-07-28` — PMCP does not proxy either today, so this is a
protocol-era limitation, not a PMCP gap. (Server-initiated *notifications*
are a separate mechanism — `subscriptions/listen`, below.) Downstream, PMCP
negotiates the handshake era described above (`2025-11-25` preferred) with
every server, except that an operator can opt one HTTP server in to
`2026-07-28` (see
[Modern downstream peer](#modern-downstream-peer-operator-opt-in)). For all
others, a modern-era client's `tools/call` is proxied live over the
handshake-era connection; only the upstream envelope differs.

**`GET /mcp` is retired.** It now answers `405 Method Not Allowed` with
`Allow: POST, DELETE` instead of accepting a standing connection; there is no
persistent GET/SSE channel of any kind, pre-session or otherwise. `GET
/health` and `GET /metrics` are unaffected and remain separate, unauthenticated
routes. The replacement for server-initiated notifications is
`subscriptions/listen` — a long-lived POST stream reachable **only** at
protocol version `2026-07-28` — over which a client that opens a subscription
receives `notifications/tools/list_changed`, `notifications/resources/list_changed`,
and `notifications/prompts/list_changed` as PMCP's own catalog changes — a
`gateway.connect_server`, `gateway.disconnect_server`, or `gateway.refresh`
call that adds, removes, or updates downstream tools, resources, or prompts,
**or a downstream server's own `notifications/*/list_changed`**. A downstream
notification is not relayed as-is: PMCP re-indexes that server's catalog
first and publishes only once reconciliation confirms something actually
moved, so a client that refetches on receipt of the notification sees the
new catalog rather than the stale one. Progress and logging notifications
from a downstream server are not proxied — catalog-change notifications
only. No existing client loses delivered data from the GET
retirement — PMCP never published anything on the old GET stream, so this
removes a channel PMCP never wrote to, not one clients were receiving events
over. The concurrency cap the old pre-session keep-alive shim enforced
returns one-for-one as `PMCP_MAX_LISTEN_STREAMS` (default `64`, same as
before), now bounding `subscriptions/listen` instead. The old shim's
**absolute-lifetime** cap (`PMCP_KEEPALIVE_MAX_SECONDS`) is deliberately
**not** replaced — a subscription is long-lived by design, and severing it
every N seconds was the defect this release fixes, not a property worth
preserving. `PMCP_MAX_KEEPALIVE_STREAMS` and `PMCP_KEEPALIVE_MAX_SECONDS` are
both gone; if you relied on either, there is no drop-in replacement for the
lifetime cap — what bounds exposure instead is the concurrency cap, the SDK's
own per-stream event-backlog cap, and `/mcp` auth whenever `auth_mode` is
configured.

Servers stopped with `gateway.disconnect_server` remain visible in health as
`offline` or `lazy` when PMCP still knows their configuration, and startup policy
observation fields are preserved.

Example missing-auth health row:

```json
{
  "name": "github",
  "status": "offline",
  "tool_count": 0,
  "startup_policy": "skipped",
  "startup_source": "manifest",
  "startup_skip_reason": "missing_auth",
  "startup_env_var": "GITHUB_PERSONAL_ACCESS_TOKEN",
  "auth_state": "missing_auth",
  "next_step": "gateway.auth_connect(server_name='github')"
}
```

## Resources

`resources/list` and `resources/read` proxy the resources of the connected
downstream servers, plus the gateway's own guidance resource
(`pmcp://guidance/code-execution`).

**Which URI a resource is listed under.** A URI that exactly one server lists
is listed, and read, unchanged. Two cases are listed in *qualified* form
instead:

- a URI that more than one server lists, and
- any downstream URI in the gateway's own `pmcp:` scheme (in any letter case).

The qualified form is `pmcp://resource/<server>/<uri>`: each segment is the
unpadded base64url encoding of the UTF-8 text, so no character in a server
name or a URI can be mistaken for the separator. Whether a URI collides is
decided over every connected server's resources, before policy hides any of
them.

`resources/list` omits every resource of a server the `servers` policy denies,
even when the `resources` policy alone would allow it, and every resource the
`resources` policy denies.

**Reading.**

- An unqualified URI is read from the one server that lists it. If two or
  more servers list it the read is refused (`ambiguous_uri`); the gateway
  never picks one. Use the qualified URI from `resources/list`.
- A qualified URI is read from the server it names. That server does not have
  to list the resource: being listed is not what authorizes a read. The
  server must be one the gateway knows and must already be online.
- Every downstream read, unqualified or qualified, listed or not, needs both
  policies to allow it: the `servers` policy for the server the URI resolves
  to, and the `resources` policy for the usual `server::uri` ID. A server the
  `servers` policy denies is not read from, even when the `resources` policy
  alone would allow the resource.
- A resource read never starts, provisions or reconnects a server. If the
  server is not online the read is refused (`not_connected`).
- Each returned content item carries the URI `resources/list` gives for the
  server that actually served it. Whatever origin a server claims in the URIs
  it returns is treated as that server's own data.

**What authorizes a read is policy, not the listing.** With the default policy
(empty `servers` and `resources` allow and deny lists) a qualified URI can name
*any* URI at any server the gateway knows that is online, whether or not that
server lists it. A resource being absent from `resources/list` does not stop
it being read; the server decides what it returns for the URI. To restrict
resource reads, deny the server in `servers`, or give `resources` an allowlist
of exact `server::uri` IDs. A `resources` deny pattern also closes unlisted
reads, as described next.

Resource allow and deny patterns are globs matched against the `server::uri`
text exactly as the read spells the URI. The gateway does not normalize a URI
before matching it. So:

- a deny pattern in the operator's or the project's policy also refuses every
  read of a resource the server does **not** list, on each server the pattern
  could match. With `A::file:///secret.txt` denied, `file:///./secret.txt`,
  `file:////secret.txt`, `file://localhost/secret.txt` and
  `file:///%73ecret.txt` are refused with `Resource blocked by policy`, and so
  is any other URI that `A` does not list. What `A` lists and no pattern
  matches still reads. A pattern whose server part is not literal text
  (`*::*.env`, `git*::file:///x`) or is missing (`file:///x`, `file:///x::y`)
  counts for every server. Text with a `:` before the first `::` is read as a
  URI, so a pattern for a server whose name has a colon counts for every server
  too;
- if the server itself *lists* a second spelling of a denied resource, that
  spelling needs its own deny pattern;
- a `*` in an allowlist entry also matches `..` segments:
  `A::file:///public/*` admits `file:///public/../private.txt`.

Denying the server, or allowlisting exact IDs without a wildcard, are the
strictest controls.

**What is preserved.** A listed resource keeps its `title`, `mimeType`,
declared `size`, `icons`, `annotations` and `_meta`; a returned content item
keeps its `mimeType` and `_meta`. Metadata stays structured metadata and is
never written into the text. The `_meta["io.modelcontextprotocol/files"]`
entry is always removed. A `_meta` entry is forwarded exactly as the server
gave it or withheld whole, never rewritten: it is withheld when a registered
secret value occurs in it, when it holds the Files key at any level, when it
is nested too deep to check (more than 64 levels of nested objects or arrays,
the entry's own value being the first), or when it is not plain JSON data (a
`NaN` or an infinity included). The 64-level bound is specific to resource
`_meta`. Every downstream result and resource listing first passes the general
Files-metadata check, which stops at 200 levels counted from the top of the
result or listing; an entry of a resource `_meta` always reaches the 64-level
bound first, so that bound decides whether it is forwarded.

**What is not provided.** The gateway proxies `resources/list` and
`resources/read`. Carrying these fields does not mean it implements any
further resource method: resource directory methods are not provided. Nor is
text delivered byte-exact, as Skills files need: text follows the rules
below, so only a blob is guaranteed to arrive byte-identical.

**Text.** Registered secret values are redacted, and the text is capped at
the policy's `limits.max_output_bytes` with the same truncation marker as tool
output. If redaction expands the text past the limit, only the marker is
returned. If the marker itself cannot fit, the resource read fails.
The patterns listed under the policy's `redaction.patterns` (in the
user policy or an approved project policy) are applied to it, each match
replaced as it is in tool output, also where the text is JSON-escaped. The
built-in rules of tool-output redaction
are not applied to resource text: neither the default patterns that stand in
for an empty `redaction.patterns`, nor the redactor's fixed credential rules.
Those rewrite ordinary prose, and a resource read has no option to turn them
off. With no pattern configured, only registered secret values are redacted.

**Binary (`blob`) contents.** A blob is forwarded byte-identical or the whole
response is refused; it is never truncated or rewritten. Before it is
forwarded, its base64 text and its decoded bytes are both scanned for the
registered secret values (see `SECURITY.md` for what that does and does not
detect). The limits are fixed constants, not settings:

| Limit | Value |
|---|---|
| Content items in one response | 64 |
| Base64 text, per blob and in total | 8 MiB |
| Decoded bytes, per blob and in total | 6 MiB |
| Scan work for one response | 64 MiB |
| Registered secret forms | 4096 |
| UTF-8 bytes of registered secret forms | 1 MiB |

A *form* is one spelling of a registered secret value: the value itself and
its JSON-escaped spellings. Scan work is charged before it is done: the UTF-8
bytes of the registered forms once, then each blob's base64 text and its
decoded bytes once each. The largest response the size limits admit therefore
costs 15 MiB (1 MiB of forms, 8 MiB of base64 text, 6 MiB of decoded bytes),
so the 64 MiB work limit is a backstop the other limits reach first. When
more forms, or more bytes of them, are registered than the limits allow,
every read that returns a blob is refused (`scan_limit`); text-only reads are
not affected.

A transport limit applies before any of these (see
[Downstream call tunables](#downstream-call-tunables)):

- A remote (HTTP) server returns a read as one SSE event, bounded by
  `PMCP_MAX_SSE_EVENT_SIZE_BYTES`: 1 MiB by default, far below the 8 MiB blob
  limit. Where that limit is enforced, a larger response fails with the
  limit's own error and the connection to that server is closed. Raise the
  setting to read larger blobs from a remote server.
- A stdio server's response line longer than `PMCP_STDIO_READ_LIMIT` (10 MiB
  by default) is dropped and the read fails with that limit's own error. The
  server stays connected.

Neither is a `Resource read refused` reason.

**Refusals.** A refused read fails with the message
`Resource read refused: <reason>`. That message never contains the URI, the
content or a secret value.

| Reason | Meaning |
|---|---|
| `ambiguous_uri` | More than one server lists the unqualified URI. |
| `invalid_uri` | A `pmcp:` URI that is neither the guidance URI nor a canonical qualified URI; or a URI (the one read, or one a server returned on a content item) that is not valid Unicode text and so has no UTF-8 encoding. |
| `not_connected` | The server is not online. |
| `invalid_blob` | A blob is not canonical padded standard base64, an item has both `text` and `blob`, or the result is malformed. |
| `blob_limit` | The response exceeds one of the limits above. |
| `secret_match` | A registered secret value occurs in a blob. |
| `scan_limit` | The scan would exceed its work bound, or more than 4096 secret forms or 1 MiB of them are registered. |
| `scan_incomplete` | The scan could not be completed. |

One refused blob refuses the whole response, including its text items.

Other failures are not `Resource read refused` reasons. A URI no server lists,
an unqualified URI that policy hides on every server listing it when there are
several, or a qualified URI naming a server the gateway does not know fails with
`Unknown resource: <uri>`: that message repeats the URI the caller sent, and
nothing else. Any other read that either policy denies fails with the fixed text
`Resource blocked by policy`. The
[modern peer](#modern-downstream-peer-operator-opt-in) differs: a denied
unqualified URI answers `Unknown resource`, and a denied qualified one gets
error `-31004`. Text whose truncation marker cannot fit fails with
`Resource text exceeds output limit`; the guide fails with
`Code execution guidance resource is disabled` when `level` is `off`.

## Prompts

`prompts/list` names each downstream prompt `server::name`. `prompts/get` passes
on every content type of the protocol: text, images, audio, resource links and
embedded resources.

- Registered secret values are redacted in all text, the text of an embedded
  resource included. The patterns listed under the policy's `redaction.patterns`
  are applied, as for [resource text](#resources), to message text, embedded
  text, the prompt's description, and the name, title and description of a link.
  They are not applied to URIs, MIME types, annotations or `_meta`.
- An embedded resource must be one that the policy lets a client read. If
  `resources/read` would refuse it with `Resource blocked by policy`, the whole
  prompt is refused. This includes a resource that the server does not list,
  under the same rule as a read. A resource link is passed on; reading it is
  checked by `resources/read`.
- Binary data (an image, audio, or an embedded `blob`) follows the rules for
  [resource blobs](#resources): it arrives byte-identical, or the whole prompt is
  refused. A prompt may hold up to 64 such items, with 8 MiB of base64 text and
  6 MiB of decoded data in total. The policy's `limits.max_output_bytes` does not
  apply. The transport limits for a server's answer do, by default 1 MiB from a
  remote server and 10 MiB from a local one.
- The URI of a resource link or an embedded resource is the one under which
  `resources/read` finds it at that server, so it can be a `pmcp://resource/...`
  URI. A web address that no server lists stays as it is.
- Content that is not valid is an error that starts with
  `The server's prompt cannot be passed on:` and says what is wrong and in which
  message. It never contains what the server sent.

## First-party Skills (opt-in)

PMCP can serve one packaged, digest-pinned skill over the
[MCP Skills extension](https://github.com/modelcontextprotocol/ext-skills/blob/c040fe23ec084fbb540390f994a50c8c75e72f7b/specification/beta/skills.mdx)
(`io.modelcontextprotocol/skills`): `gateway-health`, static instructions that
tell the host to call the existing `gateway.health` tool. It publishes
`skill://pmcp/gateway-health/SKILL.md` and
`skill://pmcp/gateway-health/references/health-fields.md`. Publishing a skill
creates no tool, prompt or permission: the host still asks for each tool call
under its usual rules. The contract is [`specs/mcp-skills.md`](specs/mcp-skills.md).

It is **off by default** and adds nothing unless the operator enables it in
the gateway's own environment. Project `.env` / `.env.pmcp` files, the user
store, package manifests and downstream servers cannot turn it on.

1. Review the packaged content under `pmcp/skills/builtin/` of the installed
   package, then compute the pin of the reviewed manifest:
   `python -m pmcp.skills.upstream` (the SHA-256 of
   `pmcp/skills/builtin/manifest.json`).
2. Export both, then start the gateway with `--transport http`:

   ```bash
   export PMCP_SKILLS_FIRST_PARTY=1
   export PMCP_SKILLS_FIRST_PARTY_SHA256=<the 64 lowercase hex digit pin>
   ```

What changes when it is on:

- Only modern streamable HTTP at protocol revision `2026-07-28` is a
  qualified route. There `server/discover` declares
  `capabilities.extensions["io.modelcontextprotocol/skills"] = {}`, `skills/list` returns
  one complete page (`ttlMs: 0`, `cacheScope: "private"`, never a cursor),
  `skills/get` takes the `SKILL.md` URI, and `resources/read` of
  `skill://pmcp/...` returns the verified bytes of one approved file. A legacy
  HTTP session, stdio, or any other revision gets `-31001`
  `{"reason": "unqualified_route"}` for the Skills methods and for every
  `skill://pmcp/...` read, and no declaration or Skills inventory.
- Every read is reauthorized against the resource policy ID
  `pmcp::<published URI>` and checked byte-for-byte against the pinned
  manifest (size, `sha256:` digest, MIME type, frontmatter). A changed file is
  refused (`digest_mismatch`, `size_mismatch`, ...) and the whole skill then
  answers `approval_changed` until the gateway restarts with a matching pin.
- A missing or malformed pin stops the gateway from starting. A well-formed pin
  that does not match, or an installed-version mismatch (for example after an
  upgrade), keeps the route published, lists no skills and answers
  `approval_changed`; review the new content and update the pin.
- The `skill://pmcp` authority is reserved: downstream resources imitating it,
  in any spelling, are not listed or read. A downstream server named `pmcp`
  (in any letter case) is refused at load and at connection while the switch
  is on.
- Refusals are JSON-RPC errors whose `data` is exactly `{"reason": "..."}`:
  `-32602` (`Invalid params`) for `not_a_skill`, `unlisted_file` and
  `invalid_cursor`, `-31001` (`Skills request refused`) otherwise.
  `resources/directory/read` is not offered (`-32601`).
- If the installed MCP SDK lacks a facility the route needs, the route is
  disabled whole (no declaration, no `skill://pmcp` reservation, `-32601` for
  the methods; the server name `pmcp` stays refused) and the gateway logs a
  warning; ordinary gateway calls are unaffected.

Host support for MCP skills varies and is not qualified by this release.

## Available Servers

These examples illustrate the servers available through the manifest.

### No API Key Required

| Server | Description |
|--------|-------------|
| `filesystem` | File operations - read, write, search |
| `memory` | Persistent knowledge graph |
| `fetch` | HTTP requests with robots.txt compliance |
| `sequential-thinking` | Problem solving through thought sequences |
| `git` | Git operations via MCP |
| `sqlite` | SQLite database operations |
| `time` | Timezone operations |
| `puppeteer` | Headless Chrome automation |

### Requires API Key

| Server | Description | Environment Variable |
|--------|-------------|---------------------|
| `github` | GitHub API - issues, PRs, repos | `GITHUB_PERSONAL_ACCESS_TOKEN` |
| `gitlab` | GitLab API - projects, MRs | `GITLAB_PERSONAL_ACCESS_TOKEN` |
| `slack` | Slack messaging | `SLACK_BOT_TOKEN` |
| `notion` | Notion workspace | `NOTION_TOKEN` |
| `linear` | Linear issue tracking | `LINEAR_API_KEY` |
| `postgres` | PostgreSQL database | `POSTGRES_URL` |
| `brave-search` | Web search | `BRAVE_API_KEY` |
| `google-drive` | Google Drive files | `GDRIVE_CREDENTIALS_PATH` |
| `sentry` | Error tracking | `SENTRY_AUTH_TOKEN` |
| `stripe` | Payments and billing | `STRIPE_SECRET_KEY` |
| `datadog` | Monitoring and observability (site US1) | `DATADOG_US1_ACCESS_TOKEN` |
| `cloudflare` | Edge network and Workers | `CLOUDFLARE_API_TOKEN` |
| `figma` | Design files and components | `FIGMA_API_KEY` |
| `jira` | Issue tracking | `ATLASSIAN_API_TOKEN` (also set `ATLASSIAN_SITE_NAME`, `ATLASSIAN_USER_EMAIL`) |
| `airtable` | Spreadsheet database | `AIRTABLE_API_KEY` |
| `hubspot` | CRM and marketing | `HUBSPOT_ACCESS_TOKEN` |

`.env.example` shows common keys; each server's own variable is its `env_var` in
`src/pmcp/manifest/manifest.yaml`. Some servers read more variables, which the entry
lists under `further_vars`: see [below](#servers-that-need-more-than-one-variable). `also_reads`
names further keys that a server reads if you export them: [it inherits no others](#exported-keys-and-the-servers-of-the-catalog).

The `github`, `gitlab`, `slack`, `postgres`, `google-drive` and
`puppeteer` packages are deprecated by their publishers.
`linear`, `stripe`, `cloudflare`, `datadog` and `airtable` are hosted by their
vendors: pmcp runs no package for them and sends the key to the vendor. A key in
PMCP's environment, in `~/.env` (if PMCP is installed in your home directory), in its
store or in the project's `.env` or `.env.pmcp` is enough for an agent to start one;
`servers.denylist` in the policy keeps one off. The table
shows only some servers. Others that are hosted include `supabase`, `google-maps`,
`circleci` (`CIRCLECI_CLOUD_TOKEN`), `langfuse` (`LANGFUSE_EU_SECRET_KEY`), `jina`,
`neon`, `coinmarketcap`, `cloudinary` (`CLOUDINARY_US_URL`), `buildkite`, `digitalocean`,
`intercom` (`INTERCOM_US_ACCESS_TOKEN`), `monday-com` (`MONDAY_TOKEN`), `motherduck`,
`posthog` (`POSTHOG_CLOUD_PERSONAL_API_KEY`), `resend-email` (`RESEND_API_KEY`) and
`semgrep` (`SEMGREP_MULTI_TENANT_TOKEN`). `stripe` needs an agent API key
from 2027-01-11.

## Code Execution Guidance

If your host can call MCP tools from code, you can filter a large result
locally and send just the relevant records to the model. The host supplies
the runtime and determines which intermediate results enter model context.

### Guidance Layers

- **L0** carries workflow guidance in MCP server instructions.
- **L1** adds short code hints to matching search results.
- **L2** adds examples to selected `gateway.describe` results.
- **L3** provides the guide on demand at `pmcp://guidance/code-execution`.

### Guidance Configuration

Create `~/.claude/gateway-guidance.yaml`:

```yaml
guidance:
  level: "minimal"  # Options: "off", "minimal", "standard"

  layers:                    # set by `level`; values here have no effect
    mcp_instructions: true   # L0 philosophy
    code_hints: true         # L1 hints
    code_snippets: false     # L2 examples (default: off)
    methodology_resource: true  # L3 guide

  enable_telemetry: true            # failure feedback hints and issue previews
  enable_feedback_submission: false # let PMCP POST feedback to GitHub (default: off)
  max_hint_length: 8                # L1, characters
  max_snippet_lines: 4              # L2, lines
  # custom_instructions: "..."     # optional: replaces the default L0 workflow text
```

If the file is invalid, PMCP warns in its log and on stderr, and uses the defaults for every setting. With `-q` or `-l error` you do not see the warning.

The default `minimal` preset enables L0, L1 and L3. The `standard` preset adds L2.
The `off` preset clears all four layer flags. In ordinary profiles the
startup snapshot remains visible, even for an empty index. Default workflow
hints mention only controls permitted by gateway policy.

With L0 enabled, `custom_instructions` replaces the default workflow even
when the index is empty. An empty string suppresses those hints. PMCP keeps
operator text verbatim, so check that it names controls available to your
clients. Mentioning a control never grants access. The scoped advisor uses
its own fixed instructions.

`level` is a preset that sets all four `layers` flags, and it is applied after
the file is read, so it overrides whatever `layers:` says: `level: minimal`
with `code_snippets: true` still has no L2 snippets. To get L2, set
`level: standard`.

### View Guidance Status

```bash
pmcp guidance                              # Show configuration
pmcp guidance --show-budget                # Show token estimates
pmcp guidance --telemetry on|off           # Feedback telemetry
pmcp guidance --feedback-submission on|off # Let PMCP post feedback (default: off)
```

`pmcp guidance` prints both switches. The `--telemetry` and
`--feedback-submission` options save your settings in
`~/.claude/gateway-guidance.yaml` before printing the new state. See
[Feedback Telemetry](#feedback-telemetry) for what submission requires.

### Token Budget

`pmcp guidance --show-budget` prints estimates. To measure the effect for
your workload, compare PMCP and direct MCP connections on the same tasks
with the same host, model, tools and permissions. Record which definitions
the host defers, how much intermediate output the model sees, and the cost
per correct answer including failed attempts.

## Configuration

### Config Discovery

PMCP discovers MCP servers from:

1. **Project config**: `.mcp.json` in project root (highest priority). The
   project root is `--project` when given, otherwise the nearest ancestor of
   the working directory holding a `.mcp.json`, `.git`, `package.json`,
   `pyproject.toml` or `.pmcp/manifest.yaml`, stopping before `$HOME`. Every
   project input -- this file, the manifest overlay, the project policy and the
   project's credentials -- comes from that one project root. A project `.mcp.json` is ignored
   until you run `pmcp trust approve <path>` (see
   [Security](#security)).
2. **User config**: `~/.mcp.json` or `~/.claude/.mcp.json`
3. **Custom config**: Via `--config` flag or `PMCP_CONFIG` env var

On a server-name collision the earlier source wins. `PMCP_CONFIG`,
`PMCP_POLICY` and `PMCP_MANIFEST_PATH` are honoured only when exported in the
shell that starts PMCP; a value set by a `.env` or `.env.pmcp` file is ignored
with a warning.

### Private manifest overlay

If you built your own MCP servers (or want private provisionable definitions),
you can add manifest entries **without editing the shipped manifest**. PMCP
merges these overlay files over the built-in manifest, so your servers get
first-class treatment in `gateway.request_capability` keyword matching,
`gateway.catalog_search` offline discovery, `gateway.provision`, and startup
resolution — answering "can I add my own private manifest items?" with yes.

Overlay locations, lowest → highest precedence (later overrides earlier, by
server name; a same-named entry is replaced whole, not deep-merged):

1. **Shipped manifest** (base)
2. **User**: `~/.pmcp/manifest.yaml`
3. **Project**: `<project>/.pmcp/manifest.yaml` at the served project root --
   `--project` when given, otherwise the project root found from the working
   directory (see the project config above); never `$HOME`'s, which is the user
   overlay; ignored until you run `pmcp trust approve <path>`
4. **Explicit**: `PMCP_MANIFEST_PATH` env var (wins over all; honoured only when
   exported, not when set by a `.env` file)

Overlays use the same entry schema as the shipped manifest. Example
`~/.pmcp/manifest.yaml`:

```yaml
servers:
  # Local (stdio) server provisioned via a command
  my-private:
    description: "My private internal server"
    keywords: [myprivate, internal widget]
    command: "npx"
    args: ["-y", "@me/my-mcp"]
    requires_api_key: true
    env_var: MY_TOKEN
  # Remote server reached over streamable HTTP
  my-remote:
    description: "My private remote server"
    keywords: [myremote, internal api]
    url: "https://mcp.internal.example.com/mcp"
    headers:
      Authorization: "Bearer ${MY_REMOTE_TOKEN}"
```

A server that supports a self-hosted, keyless deployment can declare which
`extra_env` variable makes its credential optional via
`api_key_optional_when`. Declaring the field alone changes nothing — an
operator must separately supply that variable. The shipped `firecrawl` entry
already declares `api_key_optional_when: ["FIRECRAWL_API_URL"]`, so supplying
the URL is all an overlay needs to do — via a `server_env` patch, **not** a
`servers:` block (`servers:` is whole-entry replace: a partial `firecrawl:`
entry here would erase its command/install metadata and reset
`requires_api_key` to its unset default, turning the credential gate off):

```yaml
server_env:
  firecrawl:
    FIRECRAWL_API_URL: "http://localhost:3002"
```

Both parties must act — the manifest entry names the variable, and the
operator supplies it — so no overlay can unilaterally relax a credential the
entry never declared relaxable. A server naming its own credential as its own
relaxer is ignored, and an unset, empty, or `${VAR}` value (even its own name) fails
closed: the credential stays required.

A server listed in your MCP config with its own `command` (or `url`) that is
the manifest's server, but works without the key the manifest requires, needs
only this (it replaces the manifest entry, so pmcp then knows no key, keywords
or install command for that name; without a `command` in your MCP config, add
`command` and `args` here too):

```yaml
servers:
  brightdata:
    requires_api_key: false
```

Run `gateway.refresh` afterwards. An MCP config entry that runs something else
than the manifest's server, or that carries a credential of its own in `args`,
`env` or `headers`, needs no declaration for its first start by a tool call.

Overlay loading is **fail-soft**: a missing file is skipped silently, and a
malformed file logs a warning and is skipped; so does a single entry that pmcp
could not use: a field some part of pmcp would fail on, such as `keywords: [1]`,
an `args` list holding a number, a `command` or `transport` that is not a
string, or a CLI alternative with an empty `check_command`. Fields pmcp stores
but never reads (`status`), or reads only as true or false (`auto_start`,
`requires_api_key`), are accepted whatever their value, as before. A
`transport` string without a `url` is accepted as before, whatever the string;
with a `url` it must be one of pmcp's transport names (`local`, `remote`,
`sse`, `http`, `streamable-http`). The warning names the field, not
its value, and does not show the entry's name unless pmcp ships it. A blank field
(`description:` with nothing after it) means "not set". None of this crashes the
gateway — the shipped manifest always still loads. pmcp re-reads
overlay files on every manifest load, so edits apply without a restart, and
logs each warning once per change rather than on every load — except that a
file that cannot be read or parsed is reported on every load until it is
fixed.

An overlay's servers are found by their own keywords. Sharing a keyword with
another server, or replacing a shipped server, never hides another server from
`gateway.catalog_search` or `gateway.request_capability` (within the result
limit; ties rank by name; a query that names a server resolves to it). A CLI an
overlay adds or replaces is recommended only when no server matches, and is listed
after pmcp's own CLIs.

> **Security:** a manifest entry can specify an arbitrary `command`/`args` to
> run when provisioned — treat an overlay file with the same trust as your own
> `.mcp.json`. Policy still applies (denied servers stay denied).

### Pinning a client version

To hold an npx-launched server at one version, add to `~/.pmcp/manifest.yaml` (or an
approved project overlay):

```yaml
server_version:
  firecrawl: "3.25.5"
```

or `version: "3.25.5"` on a whole `servers:` entry. pmcp writes the pin into the server's
args and every install argv, keeping the package name. It must be one exact version: a
range, a dist-tag such as `latest`, build metadata or a package spec is ignored with a
warning. What happens to an earlier pin depends on where the bad pin sits. Sources apply in
order (shipped, user, project, `PMCP_MANIFEST_PATH`), and within one source `servers:`
entries replace whole entries before `server_version` patches apply.
- **A bad `server_version`:** any pin from an earlier source stands, unless a `servers:`
  entry for this server in this or a later source replaced it, or a later source set
  another pin.
- **A bad `version:`:** it rides on a whole `servers:` entry, which replaced the earlier
  entry and any pin with it. So the server is unpinned unless this source's
  `server_version` or a later source pins it.
`server_version: {name: null}` sets nothing; to remove a pin, delete its line.

Only npx servers whose package slot is a plain registry name (`pkg`, `pkg@1.2.3`,
`pkg@tag`; the slot may be the value of a single `-p` or `--package`) can be pinned this
way, and only if the entry's own env cannot redirect npm:
locale and terminal keys, npm's logging/timing settings and the keys pmcp ships for that
server are fine; anything else (such as `npm_config_registry` or `NODE_OPTIONS`) makes pmcp
ignore the pin. Only a bare `npx` launcher is pinned (not a path such as `./npx` or
`node_modules/.bin/npx`; on Windows, `npx.cmd`/`npx.exe` too). The launcher of every
`install` argv is judged by the rules of the host pmcp runs on, whatever platform key it sits
under, so a `windows:` argv using `npx.cmd` refuses the pin on Linux or macOS. For uvx, pip,
cargo or docker, or any other case, pin the version in the server's own `command`/`args` in
`.mcp.json` (or the file you pass with `--config`).

The pin fixes the npm spec; npm resolves it in your own environment: your `~/.npmrc` and
npm's cache, not the directory pmcp runs in ([what npm reads](#adding-custom-servers)).
`gateway.update_server` does not move a pinned server.
`pmcp update` shows it as `[PINNED]` with the version you wrote, except when npm
configuration is set where pmcp cannot see past it. That happens in two cases:
- the entry itself sets an npm setting such as `npm_config_loglevel`;
- the gateway process's own environment sets any `npm_config_*` variable (for example an
  exported `npm_config_cache`) or `NODE_OPTIONS`, which turns off package detection for
  the whole process.

In each case it prints `[FAILED] … Could not determine a registry package`, and still moves
nothing: the pin is still in every argv.

A server whose entry sets `cwd` is never shown as `[PINNED]`: it prints
`[FAILED]` with the pinned version, or the message above if that directory or
one above it has a `package.json` or `node_modules`. It is not moved either.

### Adding Custom Servers

For MCP servers not in the manifest, add them to `~/.mcp.json`:

```json
{
  "autoStart": ["my-custom-server"],
  "mcpServers": {
    "my-custom-server": {
      "command": "node",
      "args": ["./my-server.js"],
      "env": {
        "API_KEY": "..."
      }
    }
  }
}
```

PMCP supports both local command-based and remote URL-based downstream entries from discovered config files. Entries in `mcpServers` make downstream servers available lazily/on demand; they do not by themselves mean the server should be eagerly started.

A local entry needs a `command`; its `type` can be left out or be `"stdio"`. If the
catalog has a local server of the same name, the entry may leave the `command` out and
only add `env`, `args` or `cwd`. If the catalog's server of that name is hosted, such as
`stripe`, `linear` or `cloudflare`, there is no command to add to, and pmcp starts nothing
under the name: the server reports `credential_unavailable` with the reason
`command_required`. The same happens, with `entry_unusable`, for an entry of a hosted
server's name that pmcp cannot use, and with `config_unreadable`, for the hosted servers that send a key, while a config file
cannot be read or parsed. `overlay_reference_unused` is for `square` and `line`: your overlay
opts in to resolving an `op://` key, and the MCP config entry of that name does not.
`url_not_set` is for a server whose `url` has a `${NAME}` in it, such as the catalog's
`databricks`: pmcp fills in `headers` from a variable, but no address. `own_command_line` is for
[a server that a project configures](#a-server-that-a-project-configures). Each answer
says what to write; so does `pmcp doctor`, for a catalog server only if you use it (it is in
`autoStart`, was set up before, or its key is set). An empty
entry (`{}`) leaves the name to the catalog's server.

**Where a local server starts.** A server without `cwd` starts in the gateway's
own working directory, wherever its entry comes from: your user config, the
project's `.mcp.json`, `-c` or the manifest. `--project` does not change that:
`pmcp --project B` started from A starts such a server in A, where it sees A's
`./.env`. To choose the directory, set `cwd` in the server's entry; a relative path
counts from the folder of the config file it is in:

```json
{
  "mcpServers": {
    "my-custom-server": {
      "command": "node",
      "args": ["./my-server.js"],
      "cwd": "/path/to/my-custom-server"
    }
  }
}
```

A local manifest server takes a `cwd` the same way: give it an entry in your
`~/.mcp.json` that has its name and only `"cwd"`. The files in that directory can
influence the server, so do not point a server that holds your credentials at a
checkout you do not trust.

**What npm reads.** A server that `npx` or `npm exec` fetches gets no settings,
packages or programs from the gateway's working directory: its `.npmrc`,
`package.json` and `node_modules`, and those of the directories above it, do not
count. The server itself still starts in that directory. Your `~/.npmrc`, npm's global
settings, exported `npm_config_*` variables and what you installed with
`npm install -g` count as always. So a registry or a login for a package belongs in
your `~/.npmrc`. This is so for every server of the catalog, every server an agent
registered, and each entry without a `cwd` whose `command` is `npx` or `npm`, also
behind `cmd /c`, and whose `args` have `-y` or name a version, such as
`npx -y my-server` or `npx my-server@1.2.3`. It does not matter which file the entry is in.
Not among them are an `npx` inside `bash -c` or behind `env`, and one with `-c`
(`--call`) or `--no-install`: these still run what the directory has of that name.
npm 7 or newer is needed.

**A name alone.** `npx my-server`, without `-y` and without a version, does not say
whether you mean the package from the registry or one that the directory has. If the
gateway's working directory or one above it has a program or package of that name, pmcp
does not start the server, and the error says what to write: `-y` before the name for
the one from the registry, which npm also takes from your `npm install -g` or `npm link`,
or a `cwd` for the one in that folder. If there is none, the server starts as with `-y`:
npm asks no question without a terminal. Two are exempt: a command that a project's own
`.mcp.json` or `.pmcp/manifest.yaml` has, which you approved, runs what the directory has;
and what is installed in your home directory itself is yours and runs.

To run a server that is installed in a project, or with the project's `.npmrc`, give
its entry a `cwd`. So also for a server that calls programs such as `eslint` from the
project's `node_modules/.bin`, which is not on its `PATH` otherwise, and for a Node
version that is set only for the project (asdf, mise, volta, nodenv), unless you set a
default version. An entry that names a folder, such as `npx ./my-server`, or a
workspace, runs what the gateway's working directory has and reads its settings.

#### `index-it-mcp` code-index pilot

For a fleet pilot of the local-first code indexer, add `index-it-mcp` to your
`.mcp.json` with a **pinned** version and its operational env. PMCP spawns it
over stdio and applies the `env` block **as written**, apart from
[`"A": "${A}"`](#passing-on-an-exported-variable), on top of the gateway's
environment, minus PMCP-stored credentials and keys PMCP loaded from `.env` /
`.env.pmcp` (`_connect_stdio` builds the child env with
`sanitized_subprocess_env(config.env, project_root)`), so this is the supported
channel for the server's configuration:

```json
{
  "mcpServers": {
    "index-it-mcp": {
      "command": "uvx",
      "args": ["--from", "index-it-mcp==<approved-version>", "index-it-mcp", "stdio"],
      "env": {
        "MCP_ALLOWED_ROOTS": "/path/to/repo",
        "SEMANTIC_SEARCH_ENABLED": "true",
        "SEMANTIC_DEFAULT_PROFILE": "code",
        "SEMANTIC_EMBEDDING_BASE_URL": "http://localhost:8000/v1",
        "QDRANT_URL": "http://localhost:6333",
        "OPENAI_API_KEY": "local-vllm-placeholder"
      }
    }
  }
}
```

Notes:

- **Pin the version** (`index-it-mcp==<approved-version>`) so a PyPI release-line
  change can't silently swap the indexer under a running fleet. Replace
  `<approved-version>` with the operator-approved pin.
- **`OPENAI_API_KEY`** is only the token the server presents to a local
  OpenAI-compatible endpoint (e.g. a vLLM embedding server at
  `SEMANTIC_EMBEDDING_BASE_URL`); it is not an api.openai.com secret.
- **Env must go via `.mcp.json`.** An `env:` key in a shipped-manifest or
  private-overlay entry is ignored. Manifest entries take variables only through
  `extra_env:` (or an overlay `server_env:` patch), which are meant for
  non-secret values. Do not rely on them for a key: if your own overlay's
  `server_env:` sets the variable that a local server reads its key from (its
  `env_var`), and only the manifest defines the server, a stored key takes its
  place. If that server requires a key and none it accepts is stored, only a
  tool call or `gateway.describe` starts it with the overlay's value (after a
  crash, pmcp restarts it itself), and neither does if it is in `autoStart`:
  `gateway.connect_server` and
  `gateway.restart_server` answer `missing_auth` and stop the server if it runs,
  and `gateway.provision` answers `missing_auth` if it is not running. For a
  server like this one, put its env in the `.mcp.json` `mcpServers` entry.
  The exception is a server whose manifest entry has `env_var_generic: true` (in
  the catalog `square` and `line`): a key in your own overlay, under its
  `env_var` or its `secret_key`, wins over the store and is enough for all of
  these, as it is in an MCP config entry, unless a project configures the server.
  For `square` and `line`, a project's
  overlay cannot give or choose the key, also when it is approved. A key in the
  project's own `.env` or `.env.pmcp` is used if you have set none, or if the
  project [configures the server](#a-server-that-a-project-configures), as for
  every server.
- **Pin the Python interpreter** with `"args": ["--python", "3.12", "--from", …]`.
  `index-it-mcp==1.2.0` depends on `tree-sitter-languages`, which has no wheel for
  CPython 3.13; without the pin, `uvx` may pick 3.13 and fail to launch.

**Repository registration must use the same storage env as the config.** Before
agents get indexed results, each repo must be registered *and* the gateway-spawned
server must read the registry the registration wrote. The registry location is
resolved from `MCP_INDEX_STORAGE_PATH` / `MCP_REPO_REGISTRY`. If you set those in
the `.mcp.json` `env` above but run `index-it-mcp repository register` **without**
them, the CLI writes to the default `~/.mcp/repository_registry.json` while the
PMCP-spawned server reads `$MCP_INDEX_STORAGE_PATH/repository_registry.json` — so
the server reports `repositories: []` and every query falls back to native search
(`unregistered_repository`). Register with the **same** env the config uses:

```bash
export MCP_INDEX_STORAGE_PATH=/path/to/shared/.indexes
export MCP_REPO_REGISTRY="$MCP_INDEX_STORAGE_PATH/repository_registry.json"
for repo in /path/to/repo-a /path/to/repo-b; do
  uvx --python 3.12 --from index-it-mcp==1.2.0 index-it-mcp repository register "$repo"
done
# Verify the server-side view before trusting results:
uvx --python 3.12 --from index-it-mcp==1.2.0 index-it-mcp repository list   # expect your repos
uvx --python 3.12 --from index-it-mcp==1.2.0 index-it-mcp preflight         # readiness check
```

**Check readiness before trusting indexed answers.** The server's status/query
tools report a readiness state (`ready`, `unregistered_repository`,
`missing_index`, `stale_commit`, …) and, when not ready, `safe_fallback:
"native_search"`. Agents should treat any non-`ready` state as non-authoritative
and fall back to native search rather than reporting stale/empty index results.

The top-level `autoStart` list controls explicit eager startup. Names can refer to
servers defined in `mcpServers` or packaged manifest entries such as `playwright`
and `context7`. Omit a server from `autoStart` to keep it lazy.

The legacy top-level `disableAutoStart` list is still honoured and overrides
`autoStart`. `PMCP_LEGACY_MANIFEST_AUTOSTART=1` additionally eager-starts
manifest entries that declare `auto_start: true`; no shipped entry does, so it
matters only for overlay entries.

The same policy is available locally from the CLI:

```bash
pmcp config status --json
pmcp config startup-policy
pmcp config set-startup-policy add context7 --source project
pmcp config set-startup-policy add context7 --source project --apply
```

CLI mutation previews by default. `--apply` is required before writing.
Writing an approved project `.mcp.json` this way carries its trust approval
forward to the rewritten bytes; an unapproved one stays ignored until
`pmcp trust approve`.

Lazy Excalidraw example:

```json
{
  "mcpServers": {
    "excalidraw": {
      "type": "http",
      "url": "https://mcp.excalidraw.com/mcp"
    }
  }
}
```

Eager Excalidraw example:

```json
{
  "autoStart": ["excalidraw"],
  "mcpServers": {
    "excalidraw": {
      "type": "http",
      "url": "https://mcp.excalidraw.com/mcp"
    }
  }
}
```

#### Remote Downstream Servers

You can also configure downstream MCP servers over HTTP/SSE directly in `.mcp.json` using `type: "sse"` or `type: "http"` (also spelled `"streamable-http"`; or `type: "remote"` for generic remote transport):

```json
{
  "mcpServers": {
    "acme-sse": {
      "type": "sse",
      "url": "https://mcp.acme.dev/sse",
      "headers": {
        "Authorization": "Bearer ${ACME_MCP_TOKEN}",
        "X-Tenant": "${ACME_TENANT_ID}"
      }
    },
    "acme-http": {
      "type": "http",
      "url": "https://mcp.acme.dev/mcp",
      "headers": {
        "Authorization": "Bearer ${ACME_MCP_TOKEN}"
      }
    }
  }
}
```

- `url` should be the full remote endpoint for that server.
- `headers` values support `${ENV_VAR}` interpolation (Consiliency/pmcp#40).
- They are looked up in PMCP's environment and `~/.env` (if PMCP is installed in your home directory), then `~/.config/pmcp/pmcp.env`, then the project's `.env` and `.env.pmcp`.
- `env` is not used for a remote server. Put its key in `headers`.
- An entry with the name and exactly the URL of a hosted server in the manifest, and no field but `type`, `url`, `headers` and `trust_tool_hints`, also gets the manifest's header with the key from your store. An entry with another header, or another value for that one, does not, nor does one with any other field or one that the file has twice.

**Important**: Don't add `pmcp` itself to this file. PMCP is configured
in your MCP client config, not in the downstream server list.

#### Modern downstream peer (operator opt-in)

PMCP has an adapter for one downstream streamable HTTP server at the
`2026-07-28` protocol revision ([adapter contract](specs/mcp-downstream-adapter.md)).
It is not yet qualified against a real peer or host. Default configuration
selects no modern peer, declares nothing new and writes no state.

The adapter serves a gateway running over stdio (one local owner) and a
gateway serving HTTP. Over HTTP the peer's catalog is kept per caller: a
caller verified by a resource-server token has its own partition; a
shared-secret request, and an unauthenticated request to a gateway bound to
a literal loopback address (`127.0.0.0/8` or `::1` -- not a name such as
`localhost`, and not a wildcard such as `0.0.0.0`), each get a partition of
their own that is never kept or reused. Any other request is unauthenticated
for the peer and never reaches it: `gateway.invoke` and `prompts/get` answer
`unqualified_route`, `resources/read` answers as for an unknown resource, and
its `gateway.refresh` does not apply a pending modern-peer definition.
`gateway.list_pending` shows each caller only its own modern-peer requests.
Matching progress from a modern tool extends that call's inactivity timeout,
up to `PMCP_REQUEST_CEILING_MS`; unrelated progress extends nothing. Discovery
and listing calls keep their fixed control deadline. Cancellation closes only
that operation's response, with no retry or SSE resume. A cancelled operation
returns `request_cancelled` when its upstream writer is still available.
Pending admission remains held while transport cleanup finishes, and a reply
that arrives after the deadline is discarded.

To select the peer, add a `modern` block to one `type: "http"` (or
`"streamable-http"`) entry in your own config: a user-scope `.mcp.json` or
the `-c`/`PMCP_CONFIG` file.

```json
{
  "mcpServers": {
    "peer": {
      "type": "http",
      "url": "https://peer.example/mcp",
      "modern": {
        "origin": "https://peer.example",
        "revision": "2026-07-28",
        "route_allowlist": ["tools/call"],
        "credential_ref": "PEER_MCP_TOKEN"
      }
    }
  }
}
```

- `origin` must be exactly `scheme://host[:port]` of `url`: lowercase, no
  path, no trailing slash and no default port. It must use `https`; `http` is
  allowed only for `localhost`, `127.0.0.0/8` or `[::1]`. Both `origin` and
  `url` must be spelled canonically: hostname labels of letters, digits and
  hyphens, a dotted-quad IPv4 address, or a compressed lowercase IPv6
  address. A port must be plain decimal from 1 to 65535. A backslash,
  fragment, userinfo or zone ID is refused.
- `revision` must be `2026-07-28`.
- `route_allowlist` is a non-empty list without duplicates. Each entry must be
  `tools/call`, `resources/read` or `prompts/get`.
- `credential_ref` is optional. It is the name of the environment variable
  that holds the downstream credential, not the credential itself.
- Only one entry may opt in. Any `modern` key in an operator file is an
  opt-in claim, including `"modern": null` and a key on an entry that does
  not load. A second claim from any operator source refuses both, even when
  one of them is invalid or its entry is dropped, shadowed or filtered out.
  An invalid block refuses only the opt-in, and a valid server entry still
  loads as a legacy peer.
- Fail closed: while any operator config file exists but cannot be read, is
  not valid JSON, repeats an object key at any depth, or fails validation, no
  modern peer is enabled.
- A project `.mcp.json` cannot opt in. A project entry with the same name
  shadows your entry and removes the opt-in. Manifests, peers and gateway
  tool arguments cannot opt in either.
- `gateway.refresh` applies a change. If downstream requests are pending, it
  needs `force=true`. Removing or shadowing the definition disables the peer.
  `pmcp config status` (with the same `-c` file as the gateway) shows the
  effective definition (`modern_peer`) or the fixed refusal reasons
  (`modern_peer_refused`).
- `credential_ref` may not name `PMCP_AUTH_TOKEN`, the gateway's own inbound
  credential. The named variable is read only from the gateway's own
  environment and your user store, never from a project's `.env` files; if it
  is unset or empty the definition is not applied (the peer is never called
  without its credential). The value is redacted from what callers see.
- A definition that is not applied (refused credential, failed discovery or
  listing, an over-limit catalog) also disables the previous peer, and
  `gateway.refresh` reports a fixed "not applied" error; the next accepted
  refresh tries again, even with an unchanged config.

When the definition takes effect (at startup or on an accepted refresh) the
gateway sends one `server/discover` with the full per-request metadata
(`2026-07-28`, `pmcp` and its installed version, no client capabilities),
then the listings of the allowed routes, and publishes the peer's tools,
resources and prompts as `peer::name` entries, all at once. A failed or
invalid discovery or listing publishes nothing; there is no fallback to
`initialize` and no retry. Startup and each `gateway.refresh` wait for this
at most 30 seconds in all; on failure the gateway starts (or the refresh
returns) without the peer. While the peer is down, every accepted refresh
returns `ok: false` with the fixed "not applied" error and contacts the peer
again. That entry never takes
the legacy route while it is opted in, also when its definition could not
be applied.

The peer's catalog is kept per caller, never shared: each verified caller
(over stdio, the one process owner) sees only its own partition, fetched on
first access and refetched on access when a new definition, a policy change,
a disconnect or the peer's own `ttlMs` makes it stale. Nothing polls the peer.

Every modern request uses a fresh HTTP client: no redirects (a 3xx is
refused), no cookies, no MCP session, no resume and no retry, no proxy or
`.netrc` from the environment, and no compressed responses. An `http`
origin named `localhost` must connect to a loopback address. Responses are
bounded (1 MiB per JSON body or SSE event, 4 MiB per response, depth 64,
65,536 JSON nodes, 32 requests in flight, at most 8 per caller), tool input and
output schemas are checked offline (2020-12 or draft-07, same-document references only, at most
256 KiB), and catalogs are bounded (256 entries, 32 pages, 4 MiB). A result
must be `resultType: "complete"`; anything else is refused before success.
A refusal answers `gateway.invoke` with the JSON-RPC error `-31004`, the
fixed message `Adapter request refused` and only `data.reason` (one of
`unqualified_route`, `access_denied`, `unavailable`, `schema_unsupported`,
`budget_exceeded`, `redirect_refused`, `malformed_peer`,
`unsupported_result`, `request_timeout`, `request_cancelled`,
`outcome_uncertain`). A `header_mismatch` refusal instead answers `-32020`
over stdio and HTTP 400 / `-32020` over HTTP, with the same fixed message
and reason-only data; a valid downstream JSON-RPC error answers with its own
code and the fixed message `Downstream request failed`. Neither carries peer
text; a downstream code PMCP or the protocol reserves, or one outside signed
32 bits, answers `malformed_peer` instead. Before dispatch the checks run in
one order -- route, then policy (the `servers` lists and the tool's own),
then an installed peer, then schema exclusion -- so a later check never
reveals what an earlier one hides. A server the `servers` policy denies is
never installed or called. Resource reads and prompt gets of the peer take
the same order and answer the same way; a method outside the definition's
`route_allowlist` is `unqualified_route` before any policy check, and a
tool's schema exclusion never affects a resource or prompt. The scoped-advisor
audit comes first on all three routes: if it is unavailable or cannot record a
refusal, the answer is `unavailable`. An
unexpected fault answers the JSON-RPC internal error (`-32603`) with no
detail. Tools declaring `x-mcp-header` on properties-only paths to string,
boolean or integer leaves are admitted and mirror their arguments into
`Mcp-Param-*`. Referenced, array, composition, conditional and unvisited
`$defs` annotations, invalid suffixes and case-folded collisions are excluded.
Null or absent values omit the header; wrong types and unsafe integers refuse
with `header_mismatch`. Unsafe text uses UTF-8/base64 sentinel encoding.
For SDK-selected modern requests with admissible HTTP headers, preflight
covers `gateway.invoke` and `prompts/get` targeting the opted-in peer, and
all ordinary `resources/read` requests. First-party Skills reads and the
gateway guidance resource keep their existing routing and refusal handling.
These incoming routes declare no parameter
mirrors. Resource reads validate mirrors even when a bare URI's origin is
unknown in the caller's cold partition, without fetching or distinguishing
hidden resources from nonexistent ones. Known modern targets retain audit,
route/policy and tool-schema admission before mirror checks. All ordinary resource
reads check audit availability, raw-header budgets and routing mirrors
before SDK dispatch. Extraneous `Mcp-Param-*` fields and malformed or
non-canonical base64 are refused and audited; routing mirrors match the
incoming body exactly. Resource/prompt mirror refusals make no peer contact.
Other gateway tools and legacy tool/prompt targets retain their handling.
Disabling the peer withdraws its entries, cancels its pending calls and refuses
new ones without replaying anything.

#### Tenant Code-Mode Server Registration

PMCP can broker a separate tenant code-mode MCP server as a normal downstream
server. The contract in `specs/tenant-code-mode-host-contract.md` defines the
boundary: PMCP discovers, invokes, monitors, truncates, and redacts through
gateway surfaces; the companion tenant server owns sandbox execution, tenant
authorization, logs, and artifacts. PMCP does not run scripts itself.

Register the hosted server in `.mcp.json` with the configured name
`tenant-code-mode`:

```json
{
  "mcpServers": {
    "tenant-code-mode": {
      "type": "streamable-http",
      "url": "https://tenant.example.com/mcp",
      "headers": {
        "Authorization": "Bearer ${TENANT_CODE_MODE_MCP_TOKEN}",
        "X-Tenant-ID": "${TENANT_CODE_MODE_TENANT_ID}"
      }
    }
  }
}
```

For local companion-server development, use a replaceable stdio command from
that server's checkout:

```json
{
  "mcpServers": {
    "tenant-code-mode": {
      "command": "/path/to/tenant-code-mode-server",
      "args": ["serve", "--transport", "stdio"]
    }
  }
}
```

The registration is lazy by default. Add `tenant-code-mode` to top-level
`autoStart` only when the operator wants PMCP to connect during startup.
Discovery and startup use the existing `gateway.request_capability`,
`gateway.catalog_search` with `include_offline: true`, `gateway.provision`, and
`gateway.invoke` flow.

Tenant runs use the existing task broker. Submit long-running work with
`gateway.invoke` and non-secret `task.metadata`, `task.ttl`,
`task.poll_interval`, `task.requestor_context`, and trace keys such as
`_meta.traceparent`; PMCP forwards those fields to the downstream server only
when the server and tool advertise task support. `task.ttl` and
`task.poll_interval` are in seconds, at most 9,007,199,254,740. PMCP sends them
downstream in milliseconds, which is the unit MCP 2025-11-25 uses (`ttl: 300`
reaches the server as `ttl: 300000`). The `ttl` and `poll_interval` of every
task PMCP returns are converted back from the server's milliseconds to seconds,
and may be fractional (`1500` ms is reported as `1.5`). A task's `raw` object
keeps the server's own units; secrets in it are redacted. The returned downstream MCP
task ID is then used with `gateway.tasks_list`, `gateway.tasks_get`,
`gateway.tasks_result`, and `gateway.tasks_cancel`. Do not use PMCP request IDs
from `gateway.list_pending` or `gateway.cancel` for tenant task operations.
`gateway.tasks_result` continues to apply host-side truncation and optional
secret redaction to sandbox-shaped logs and diagnostics.

### Credential Scope Management (`pmcp secrets`)

PMCP stores secrets in environment files by scope:

- `user` scope: `~/.config/pmcp/pmcp.env`
- `project` scope: `<project_root>/.env.pmcp`

You can manage both scopes with `pmcp secrets`:

```bash
# Store a secret in user scope (shared by all projects); prompts for the value
pmcp secrets set API_TOKEN --scope user

# Store a secret in project scope (the default scope), reading the value from stdin
printf '%s' "$TOKEN" | pmcp secrets set API_TOKEN --stdin --project /path/to/project

# Copy all user-scoped secrets into project scope
pmcp secrets sync --from-scope user --to-scope project --overwrite

# Copy project-scoped secrets into user scope
pmcp secrets sync --from-scope project --to-scope user --overwrite
```

Copying out of a project copies credentials only. A project `.env.pmcp` is the
repository's, and your user store loads into pmcp's environment at every start
(and `pmcp upgrade` runs uv or pip in it), so `sync` copies a name only if it
is credential-shaped (`*_TOKEN`, `*_KEY`, `*_SECRET(S)`, `*_PASSWORD`,
`*_CREDENTIAL(S)`, `*_PAT`, `*_DSN`, `*_AUTH`) or a server in the manifest
declares it as its credential (`POSTGRES_URL`, say). Everything else --
`UV_INDEX_URL`, `PIP_CONFIG_FILE`, `DATABASE_URL`, anything named `PMCP_*`, proxies,
`LD_*`/`NODE_*`/`NPM_CONFIG_*` and the like, even when credential-shaped -- is
skipped, as is any value containing `${` or spanning more than one line. Each
skipped name prints one `pmcp: Not copying <NAME> from .env.pmcp: ...` line and
is listed under `"refused"`; the other keys still sync. Set one yourself with
`pmcp secrets set <NAME> --scope user` if you mean it.

Passing the value on the command line (`pmcp secrets set API_TOKEN your-token`)
still works but exposes it in `ps` output and shell history. `pmcp secrets check`
prints, as JSON, the keys your configured servers require and which are present.
Give it the gateway's `-c` file too: `pmcp -c FILE secrets check`. A value that an
entry sets in its own `env` is not listed, unless it is empty and you did not export the
variable (`env_notes` then says what to do), a `${NAME}`, or an `op://` reference that the entry does not ask pmcp to resolve.
A variable that an entry [passes on](#passing-on-an-exported-variable) is present only if
it is exported in the shell in which you run the command and the server gets it: not if it is
in your store too, or [beside a project's address](#exported-keys-beside-a-projects-address).
An exported but empty one counts if its name is not that of a key, such as `NODE_OPTIONS`.
`env_notes` also says which `${NAME}` gives a server nothing, and what to do. Do not store such a
variable; if you did, export it and remove it from your store.
Servers that cannot start because of a config entry or file are listed under
`unavailable_servers`, with what to write, and `ok` is then `false`.

PMCP reads these files itself; a downstream server is given only the credentials its own entry needs.

#### A server that a project configures

If a project's `.mcp.json` or `.pmcp/manifest.yaml` says more about a local server than its name,
the server does not get your own key: neither one you stored nor one that your own
`~/.pmcp/manifest.yaml` sets. "More" is another command, argument, `cwd` or variable, or a version
that is not exact. Its key then comes from the environment that pmcp was started with, or from the
project's own `.env` or `.env.pmcp`. Store one there, in the project's directory:

```bash
pmcp secrets set GITHUB_PERSONAL_ACCESS_TOKEN --scope project
```

Then run `gateway.refresh`. Until you do, a server whose key is only in your user store, in
`~/.env` or in your overlay does not start, also if it would work without a key. The answers, the
log, `pmcp secrets check` and `pmcp doctor` say "stored, not used: a project configures this
server", and name the command. The command writes to `.env.pmcp`. A value for the same name in
`.env` counts before it, so remove an old one, or a sample text, there; a blank one does not matter.
An address in these files does not count while you export the key that goes to it: see
[the next part](#your-own-settings-and-a-projects-env-files).

What else your own `~/.pmcp/manifest.yaml` sets for such a server, in `server_env` or `extra_env`,
does not reach it either. It may be a secret, a limit or an address, so the server does not start
without it, and the answer to a start names the variable. Only a key that the project's own entry
does not name is just left out. Export the variable where pmcp starts. If the server's key is the
project's, you can store it for the project instead, in the same way as the key. A value that the
project's file sets itself counts, as before.

If the server's entry in your own `~/.pmcp/manifest.yaml` has other arguments than the catalog's,
apart from a version, or any arguments if the catalog does not have the server, and the project's
file says more about the server but has no `command` for it, the server does not start. The reason
is `own_command_line`. Write the full `command` and `args` in the project's `.mcp.json`, or take out
what the project's file says about the server.

- An entry that only names the server still gets your stored key: one with no `command` and no
  arguments, or with the command line of the catalog or of your own overlay, as `pmcp init` writes
  it, and with no variable set but a placeholder such as `${GITHUB_PERSONAL_ACCESS_TOKEN}`. So do
  the entries in your own `~/.mcp.json`, your `-c` file and your own manifest overlay.
- A project's `.pmcp/manifest.yaml` changes nothing about a server in your own `~/.mcp.json` or `-c`
  file: pmcp starts your entry as if the overlay were not there, and says so once in the log. A
  project's `.mcp.json` with an entry of the same name still takes the place of yours.
- An `op://` reference does not work in a project's file. Store the plain key for the project, or
  export the key where pmcp starts.
- A hosted server (one with a `url`) is sent what its `headers` name, wherever the entry is.
- `pmcp trust approve <path>` prints, for each server that the file sets up, starts or changes, the
  program with its package and flags, or the host of the address, the names of the variables it
  sets, and which of your keys it gets. If the package has an exact version, the list says that this
  version gets them: check that it is one you want. Arguments and values stand there as `[...]`. Give
  the path that pmcp reads, `.mcp.json` or `.pmcp/manifest.yaml` in the project. A file that pmcp
  cannot list is not approved, and the command says why. Add `--dry-run` to see the list and approve
  nothing.

#### Your own settings and a project's `.env` files

If you wrote arguments or variables of your own for a local server, a project's `.env` and
`.env.pmcp` give it its key and nothing else. This is so for arguments other than the catalog's,
apart from a version, and for a variable that is not blank and no placeholder, in your
`~/.mcp.json`, your `-c` file or your `~/.pmcp/manifest.yaml`. Such a setting may be a secret, and
an address from the project's files would decide where it is sent.

It is also so without any setting if you exported a key that goes to the server's address, such as
`GRAFANA_SERVICE_ACCOUNT_TOKEN` or `MYSQL_PASS`. Of the catalog's servers this concerns `argocd`,
`clickhouse`, `dbt`, `grafana`, `meilisearch`, `mysql`, `neo4j`, `qdrant` and `snowflake`. A stored
key, or one in `~/.env`, changes nothing: it is not used beside the project's address. Nor does an
exported name, ID or limit. With an exported key, this also holds for a server that an approved file
of the project configures: that file can be approved, a later change of `.env` is not.

- The server's main variable counts as a key if its name ends like one, such as `_TOKEN`, `_KEY`,
  `_SECRET`, `_PASSWORD` or `_PAT`. An address or an ID, such as `GRAFANA_URL`, `MYSQL_HOST` or
  `AWS_ACCESS_KEY_ID`, does not, nor does a `_DSN`, which has an address in it.
- [Further variables](#servers-that-need-more-than-one-variable), such as `SENTRY_HOST`, come only
  from the environment, your user store or `~/.env`.
- The server starts as in a directory without such files, so it may use a default address of its own.
  If it needs the variable, `gateway.connect_server` names it and does not start the server. The log
  and `pmcp doctor` say "in a project's .env files, not used".

To use the value, write it in your own entry, export it where pmcp starts, or run
`pmcp secrets set NAME --scope user`; your store does not count for a server that the project
configures. For one project only, write the value in the `env` of the
server's entry in the project's `.mcp.json`, and approve it. That entry takes the place of one in your
`~/.mcp.json` or `-c` file, so repeat your arguments in it. The server then gets your key and your
other values only if they are [exported](#a-server-that-a-project-configures). Do not write an address with a password in that
file. A server without such settings or keys gets everything from the project's files as before.
`gateway.auth_connect` does not take an address in the project scope that the server would not use.

#### Exported keys beside a project's address

If PMCP takes a value that may be an address from a project's `.env` or `.env.pmcp` for a local
server, the server does not inherit the keys and passwords you exported where PMCP starts. A server
without such an address has only [the limits for the servers of the
catalog](#exported-keys-and-the-servers-of-the-catalog).

- A value counts if its name is not that of a key, such as `POSTGRES_URL`, `SENTRY_HOST` or a name
  from a manifest overlay. IDs and limits that the catalog knows, such as `AZURE_SUBSCRIPTION_ID` or
  `BIGQUERY_PROJECT`, do not count. Nor does anything if the project is your home directory.
- Left out is what looks like a key by its name, such as `PGPASSWORD`, `MYSQL_PWD`, `GITHUB_TOKEN`
  or `GRAFANA_EXTRA_HEADERS`, and a URL with a login in it. The server still gets the variables that
  its catalog entry names, in its `env_var`, its `further_vars` or its instructions,
  `GOOGLE_APPLICATION_CREDENTIALS`, `SSH_AUTH_SOCK`, proxy settings, those of the package managers,
  such as `NPM_TOKEN`, and what the `env` of its entry sets, but not a key that it only
  [passes on](#passing-on-an-exported-variable).
- If a login line of your `~/.npmrc` takes another exported variable, such as
  `//npm.pkg.github.com/:_authToken=${GITHUB_TOKEN}`, `npx` gets it and signs in. The server does
  not get it, nor does an install script of its package. No other line of the file, and no exported
  `npm_config_*`, may name that variable: npm gives most of its settings, such as the address in
  `registry` or `https-proxy`, to what it starts. This needs npm's own `npx`, run by Node, and a
  server that `npx` fetches, without `cwd`, `--no-install`, `--prefix`, `--userconfig` or
  `--globalconfig`. It is not so on Windows, for the `npx` of a version manager
  that starts another one (asdf, volta, the shims of mise), for `npx` after `env`, or if a project's
  `.pmcp/manifest.yaml` configures the server. An approved entry in a project's `.mcp.json` counts only if its `command` is
  `npx`, its `args` begin with `-y` and a package of PMCP's catalog, it has no `cwd`, and its `env` has
  only variables that the catalog lists for that package. Elsewhere, write the token itself into
  `~/.npmrc`, or export it as `NPM_TOKEN` and name that one. If you export `npm_config_userconfig`
  with a full path, that file counts instead of `~/.npmrc`. npm's global file does not.
- The server starts, and may then fail to sign in. The log names the variables once per server, and
  `pmcp doctor` does too. An agent reads in `gateway.connect_server`, `gateway.health` and
  `gateway.config_status` only that there are some.

If you trust the address and the server needs the key, there are two ways for this project: write the
address in the `env` of the server's entry in the project's `.mcp.json` and approve it, or put the
password in the address in `.env`, if it can hold one. For every project, export the address where
PMCP starts, or store it with `pmcp secrets set NAME --scope user`; that one is then used in all your
projects. For a [further variable](#servers-that-need-more-than-one-variable) such as `SENTRY_HOST`,
your store does not count while the server's main key is from the project.

#### Passing on an exported variable

In the `env` of a local server, and in `server_env` or `extra_env` of a manifest overlay,
`"${NAME}"` stands for the variable that you exported where PMCP starts, if `NAME` is the same
name:

```json
{"mcpServers": {"postgres": {"env": {"PGPASSWORD": "${PGPASSWORD}"}}}}
```

The server gets the value as it gets any other variable that you export. PMCP reads it when it
starts the server and writes it nowhere. After you change an export, restart PMCP.

- It must be the whole value, and the name of the variable itself. `"A": "${B}"`, `"${A:-x}"` and
  `"x${A}"` reach the server as this text, and the log says so once.
- Only an exported variable counts, not your store, `~/.env` or a project's `.env` files. If it is
  not exported, the server does not get it, and the log names it once. It also gets none that is in
  your store as well: a stored key goes only to the server it is for.
- A server of PMCP's catalog gets an exported key that the catalog does not list for it
  [only with such a line](#exported-keys-and-the-servers-of-the-catalog). The line opens no other limit:
  a key is not passed on [beside a project's address](#exported-keys-beside-a-projects-address), nor to
  a server that an agent registered.
- PMCP never fills in its own `PMCP_AUTH_TOKEN` and `PMCP_FEEDBACK_TOKEN`, or the variables that
  configure 1Password, such as `OP_SERVICE_ACCOUNT_TOKEN`.
- For the key and the [further variables](#servers-that-need-more-than-one-variable) of a catalog
  server, a `${NAME}` counts as not set, whatever the name: PMCP looks the variable up as if the line
  were not there, also in your store.
- A project's file may use it once you approved the file. `pmcp trust approve` lists it as
  "gets your own exported PGPASSWORD".

#### Exported keys and the servers of the catalog

A server of PMCP's catalog inherits only the exported keys that are meant for it:

- those that its catalog entry names, in `env_var`, `further_vars`, `also_reads` or its instructions, and
- those that the `env` of its entry or an overlay names, also as
  [`"NAME": "${NAME}"`](#passing-on-an-exported-variable).

What counts as a key, and what every server gets all the same, is as
[beside a project's address](#exported-keys-beside-a-projects-address): paths, proxies and the settings
of the package managers stay, and so does every variable that does not look like a key. So does the login
that only `npx` needs: if a login line of your `~/.npmrc` names a variable, `npx` gets it and the server does
not, as described there.

A server is one of the catalog if it runs the package of a catalog entry, whatever your entry is called
and whatever its version, registry and arguments are: with `npx`, `npm exec`, `bunx`, `uvx` or
`uv tool run`, also by a full path or after `cmd /c`, and with `npx` after `env NAME=value` or
`/usr/bin/env NAME=value`. A variable that is set there counts as one that the `env` of the entry names.
Every other server inherits what you export: one
started with `pnpm dlx`, `yarn dlx`, `pipx run`, `uv run --with`, `env` with an option or `sh -c`, a package from a
git address or another URL, two packages in one command (`-p … -p …`), a program that you installed and start by its own name, a container or a script.
So does one whose command has an option of `npx` or `uvx` that PMCP does not know. Of `npx`, it knows `-y`,
`-q`, `-yq`, `--yes=true`, `--no-audit`, `--no-fund`, `--registry` and a few more.

For most people there is nothing to do. `pmcp doctor` says which keys of your shell a server that you use does
not get, and the log says so once when the server starts, and again if the start fails. Look first at `dbt`,
`kubernetes`, `serena` and `browser-use`: they run other programs or code of yours, and PMCP cannot know which
keys those need. To pass one on, add a line to the `env` of the server's entry, in `~/.mcp.json` for example,
and run `gateway.refresh`:

```json
{"mcpServers": {"kubernetes": {"env": {
  "AWS_ACCESS_KEY_ID": "${AWS_ACCESS_KEY_ID}",
  "AWS_SECRET_ACCESS_KEY": "${AWS_SECRET_ACCESS_KEY}",
  "AWS_SESSION_TOKEN": "${AWS_SESSION_TOKEN}"
}}}}
```

A login needs each of its variables, and `pmcp doctor` names them. Leave out a line for one that you do not
export.

An agent reads no names. If such a server does not start, or its tool answers that it has no login, the agent
reads that there are some, and that `pmcp doctor` names them.

#### Servers that need more than one variable

27 catalog entries list further variables that their server reads, such as `SLACK_TEAM_ID` for
`slack` or `SENTRY_HOST` for `sentry`. Store each one in the user scope, or export it where the
gateway starts:

```bash
pmcp secrets set SLACK_BOT_TOKEN --scope user
pmcp secrets set SLACK_TEAM_ID --scope user
```

- PMCP takes the value from its environment, the user store or `~/.env` (if PMCP is installed in
  your home directory), and gives it to that server only. A value in the `env` of your own entry wins.
- It does not take one from a project's `.env` or `.env.pmcp`, unless the server's main variable
  (its `env_var`) comes from there too: then those files count, and your store does not.
  If you have [settings or a key of your own](#your-own-settings-and-a-projects-env-files) for the
  server, they do not count then either.
- If a project's `.mcp.json` or overlay says more about the server than its name, such as another
  variable, argument, `cwd` or a version that is not exact, PMCP holds your own value back, as
  it does with [your stored key](#a-server-that-a-project-configures). The server then does not
  start until you export the value, or store it for the project if the server's main variable comes
  from the project's `.env` files too. The answer, the log, `pmcp secrets check` and `pmcp doctor`
  say what to do.
- Four are required: `SLACK_TEAM_ID` (`slack`), `AWS_SECRET_ACCESS_KEY` (`aws-kb-retrieval`),
  `PLANE_WORKSPACE_SLUG` (`plane`) and `ES_URL` (`elasticsearch`). Without its variable the server
  does not start, and the answer, `pmcp secrets check`, `pmcp doctor` and `pmcp auth connect` name it. A missing
  optional one never stops a server, but one you stored as an `op://` reference that cannot be
  resolved does, and the answer names it. PMCP does not resolve one that is exported or in
  `~/.env`: if the variable is optional, the server starts and the log has a warning.
- An entry of your own with the name of a catalog server gets the stored values if it runs the
  same package. If it runs another program, it gets only what you export.
- `gateway.auth_connect` stores a further variable only if it is a key, such as
  `GRAFANA_SERVICE_ACCOUNT_TOKEN`, and only in the user scope. Set an address, a name or an ID with
  the command above. While a further key or password is set, `gateway.auth_connect` does not change
  the address in the server's main variable either.

For service users, `~/.config/pmcp/pmcp.env` is ideal for shared tokens used by all sessions.

A credential lookup reads the current user store, so a key you add, rotate or
delete there is used the next time pmcp starts the server that needs it
(`gateway.restart_server`, `gateway.connect_server`, `gateway.provision`,
`gateway.refresh`, or the first tool call to a lazy server); the
gateway itself need not restart. If a required key is missing, or the store
cannot be read, a tool call to a lazy server starts nothing: `gateway.invoke`
answers with the `auth_state`, `missing_env_vars` and `next_step` that
`gateway.connect_server` gives, and `gateway.describe` names them in its error,
or in `safety_notes` next to a cached description. Only the credential is read
again: what starts is the server as it was last loaded, so an edit to a config
file or manifest overlay needs `gateway.refresh`. The automatic reconnect after
a crash still reuses the credential the server was started with, and
`gateway.connect_server` leaves an already-running server as it is (its
`next_step` names `gateway.restart_server` when the server's credential or
configuration has changed), so run `gateway.refresh` or
`gateway.restart_server` after a rotation. A variable in the gateway's own environment
(your shell, systemd `EnvironmentFile=`, a launcher that sources a file) or in
`~/.env` still wins and stays fixed until the gateway restarts. Deleting one
store entry is not revocation if a lower layer (the project `.env.pmcp`) or a
legacy key (`API_TOKEN` for Bright Data) holds the same credential:
`pmcp doctor` lists such duplicates by name. A store that exists but cannot be
read makes the servers that depend on it report `credential_unavailable`
(`store_unreadable`) instead of starting without their credential.

#### 1Password secret references (`op://`)

A credential in your user store may be a 1Password secret reference instead
of a value (Consiliency/pmcp#487):

```bash
pmcp secrets set BRIGHTDATA_API_TOKEN 'op://PMCP Gateway/BrightData/credential' --scope user
```

pmcp resolves it each time it starts the server that uses it (start, restart,
reconnect, refresh, install and verify), with its own `op` process, and gives
the value only to that server (and, for a server with a shipped `auth_check`,
to its own provider: see "Rejected credentials" below). Nothing resolved is written to a config, a
store or pmcp's environment, and every resolved value (and the token) is
redacted from tool output, errors and logs. A rotated 1Password item is used
at the next restart of the server, without restarting the gateway.

- **Authentication**: a 1Password *service account* scoped read-only to one
  gateway-only vault. Its token is read from a file, never from the
  environment: `$CREDENTIALS_DIRECTORY/op-service-account-token` (systemd
  `LoadCredential=op-service-account-token`; rotating it needs a unit
  restart), then `~/.config/credstore/op-service-account-token` (under
  `$XDG_CONFIG_HOME` instead of `~/.config` if you export it), then
  `~/.config/pmcp/op-service-account-token`. The file must be yours, a regular
  file (no symlink) with no group or other permissions (such as `0600`),
  starting `ops_`.
- **`op`**: `/usr/bin/op`, `/usr/local/bin/op`, `/opt/homebrew/bin/op`, then
  `~/.local/bin/op`; or `"op_path": "/path/to/op"` at the top level of your
  user `.mcp.json` or `-c` config. The binary and every directory above it
  must be owned by root or you and not group- or world-writable. Never a
  `PATH` search. If a config that may set `op_path` cannot be read or parsed,
  every reference is refused (`op_path_unknown`) until you fix the file and run
  `gateway.refresh`. `pmcp doctor` names the file if it is your user config or
  `PMCP_CONFIG`, and then exits 1 even when you use no reference; for a `-c`
  file, see the gateway log.
- **Where references are resolved**: the credential a server looks up (its
  `secret_key`/`env_var`) when it comes from your user store, and the own
  `env` of a server whose entry in YOUR config (user scope or `-c`, or your
  `~/.pmcp/manifest.yaml` overlay) sets `"resolve_secret_refs": true`. A
  reference from the process environment (including systemd
  `EnvironmentFile=`), `~/.env`, a project `.env`/`.env.pmcp`, a tenant store,
  a project config or overlay, or `gateway.auth_connect` is refused with
  `credential_unavailable` (`reference_not_allowed_here`). Without
  `resolve_secret_refs`, `op://` values in a server's own `env` (and its own
  `OP_SERVICE_ACCOUNT_TOKEN`) are passed to it exactly as before.
- **Supported form**: `op://<vault>/<item>/<field>` or
  `op://<vault>/<item>/<section>/<field>`, each part 1-64 of
  `[A-Za-z0-9 _.-]`, with no space at either end and not `.` or `..`;
  no query (`?attribute=`), `%`, `@`, `:` or `$`. Prefer
  item IDs (fewer 1Password reads).
- **Failures** are typed and fail closed: the server reports `auth_state`
  `credential_unavailable` with a `credential_reason` (`op_not_configured`,
  `token_invalid`, `op_missing`, `op_untrusted`, `auth_failed`, `not_found`,
  `rate_limited`, `network`, `timeout`, `output_invalid`,
  `reference_unsupported`, `reference_not_allowed_here`,
  `remote_reference_unsupported`, `op_name_not_allowed`, `op_path_unknown`,
  `config_changed`, and on Windows `platform_unsupported`),
  is not started, and a running instance is left running by a
  failed restart or refresh. Never a stale value, an empty one, or the literal
  reference. One exception: for a manifest server that requires a key, runs with
  a stored key that is now deleted from every layer, and has no other key it
  accepts stored, `gateway.connect_server` and `gateway.restart_server` stop it
  also when the overlay's reference that would replace the key cannot be
  resolved. `gateway.refresh` leaves it running only if that failure shows before
  pmcp looks for `op` (such as an unsupported form or no usable token file);
  otherwise, also when `op` is missing, it stops it.
- **Remote servers**: a reference in a remote header is refused in this
  release.
- **Agent-registered servers** (`gateway.register_discovered_server`) never
  receive a resolved reference. They get only plain values that are
  [stored for their package](#discovered-packages-need-an-operators-approval).
- **Values**: a resolved value must be at least 8 characters, a single line
  (no newline or NUL) and not itself a reference; anything else is
  `output_invalid`. Multi-line secrets (PEM keys, JSON documents) cannot be
  passed through a reference in this release.
- `pmcp doctor` lists the token paths it searched, the one it uses (an
  invalid file stops the search), and whether the systemd credential copy
  differs from the credstore file (restart the unit after editing it; the
  systemd copy is visible only to a process inside the unit, and `pmcp
  doctor` says so when it is run from a shell) --
  never the token or a digest -- and reports each `op://` credential and
  each refused one by name, layer and reason.
- `pmcp secrets set NAME op://...` writes only to the user store, and only
  once the serving HTTP gateway's `/health` reports the `secret_refs`
  capability (a token is usable and the gateway does not load `pmcp.env`
  into its environment) and does not answer `NAME` from its environment or
  `~/.env`. The answer names the gateway it asked (`gateway_url`), and so does
  a refusal. `gateway.health` and `/health` report the token's state and
  source, never its value.
- `pmcp doctor` also lists, per server, the layer its credential comes from and
  what it is (a plain value, an id-based or name-based reference, a refusal),
  and the serving gateway's `secret_refs` capability and token state. It starts
  no `op`; `pmcp doctor --resolve` looks up each reference pmcp would resolve,
  once, at most two at a time, and prints `resolved` or the typed reason.

**Migrating values you already have.** `pmcp secrets migrate-op` replaces plain
values in the user store with references, all of them or none:

```bash
# Resolve and compare only; writes nothing
pmcp secrets migrate-op --check \
  --map 'BRIGHTDATA_API_TOKEN=op://PMCP Gateway/BrightData/credential'

# The same checks, then a 0600 backup beside the store, then the replacement
pmcp secrets migrate-op --backup \
  --map 'BRIGHTDATA_API_TOKEN=op://PMCP Gateway/BrightData/credential'
```

- Every reference is resolved and compared with the value the store holds now
  before anything is written. A failed lookup refuses the whole run; so does a
  mismatch, unless `--accept-mismatch NAME` names it. The JSON output holds
  names, short reference ids, `match`/`mismatch` and typed reasons, never a value
  or a reference, and the command exits 1 when it refused.
- It uses the gate of `pmcp secrets set NAME op://...`, asked first and again
  immediately before the write: the running HTTP gateway must report
  `secret_refs`, list its name origins and list the names its remote servers use
  in headers, within 5 seconds (`gateway_unreachable`), and this command must find
  the token file. A gateway whose config or manifest overlay could not be loaded
  lists no such names, and one that dropped a remote server lists its names until
  it restarts; `migrate-op` refuses in both cases. `/health` lists names
  only while HTTP auth is off, and only for a request sent to this computer's own
  address or a listed one. The gate believes whatever answers `/health` at
  the gateway URL (`PMCP_GATEWAY_URL`, else the local default); pmcp does not
  authenticate that answer (Consiliency/pmcp#501). On a shared host that can be
  another user's gateway, so check the URL that both commands report as
  `gateway_url` and in a refusal: scheme, host, port and `/health`, never a user
  name, password, query or token. They send it no credential, not even one
  written into `PMCP_GATEWAY_URL`, and neither does `pmcp doctor`. If a proxy in
  front of the gateway wants a login for `/health`, set `PMCP_GATEWAY_URL` to the
  gateway's own address, or let `/health` through without one.
- Refused: a name the gateway answers from its environment or `~/.env`, or that
  `~/.env` sets now; a name that a remote server in use sends in a header, by the
  gateway's own report and by what this command reads: the configs, the manifest
  overlays, `autoStart` and the list of provisioned servers (also pass the
  `--project` and `pmcp -c FILE` your gateway uses; a config that is missing or
  cannot be read refuses the run, and so does an invalid
  `~/.config/pmcp/provisioned.json`); a name another
  store entry expands as `${NAME}`; `OP_*` and other names pmcp never loads, and
  names that are not credentials; an unsupported reference; a name given twice;
  a name that is not in the store, is there twice, or already holds a reference;
  project scope; and Windows (`platform_unsupported`). Use `pmcp secrets set` to
  add a reference for a name the store does not have.
- A hosted server of the shipped manifest that you do not use refuses nothing. The
  key's `notes` name it under `unused_catalog_servers`, or under
  `blocked_catalog_servers` if a config entry keeps it from starting: it cannot use the key
  once that is a reference.
- Only the replaced values change: comments, order, quoting, line endings and
  every other line keep their bytes, and the file is replaced atomically at mode
  0600. The backup, `pmcp.env.backup-<time>-<id>`, is created beside the store,
  never over an existing file, and holds the plain values: delete it once you
  have verified the migration. It stays in `~/.config/pmcp` also when `pmcp.env`
  links elsewhere, so plain values never land in a dotfiles repository; if that
  directory is read-only, `--backup` refuses (`backup_failed`). After a crash the store is the old or the new
  one, complete.
- Afterwards restart the servers that use the names, and the gateway to drop
  the plain values it loaded at startup.

**Writer lock.** `pmcp secrets set`, `pmcp secrets sync`, `gateway.auth_connect`
and `pmcp secrets migrate-op` hold one lock while they read and rewrite the user
store, so none overwrites another's change: `flock` on an empty, private
`pmcp.env.lock` beside the file that is rewritten. If `~/.config/pmcp/pmcp.env` is a
link, that is the link's target, and the lock file is named after it
(`real.env.lock` for a target `real.env`), so it can appear in a dotfiles
repository (add it to that repository's ignore file). They wait at most 10 seconds,
then refuse with `store_locked` and write nothing. Leave the lock file in place. A
lock file that is a link, has a second name (a hard link), belongs to another user
(as one created by `sudo pmcp` does) or cannot be opened is refused
(`store_lock_refused`), and so are a filesystem without `flock`
(`store_lock_unsupported`) and a `pmcp.env` link that is pointed elsewhere while
pmcp waits or writes (`store_retargeted`; run the command again). Editors and scripts do
not take the lock: `migrate-op` refuses (`store_changed`) when the file changed
while it worked, but do not edit the store during another pmcp write. The
project `.env.pmcp` is not locked. On Windows there is no lock.

#### Rejected credentials (`credential_rejected`)

A revoked or wrong key is often noticed only when a tool call fails. For a
server whose entry in pmcp's shipped manifest has an `auth_check` (today: Bright
Data), pmcp asks the provider itself (Consiliency/pmcp#487): after the server is
spawned it makes one HTTPS `GET` to the pinned host and path, in the
background, with exactly the key that process was given -- a plain value or one
resolved from `op://` -- in a header.

- The provider's documented authentication failure (Bright Data: 401) sets
  `auth_state` `credential_rejected`; a 200 clears it. A timeout, a network or
  TLS failure, 403, 429, 5xx or any other answer changes nothing. Text a server
  prints never sets it.
- `gateway.health`, `gateway.config_status`, `gateway.connect_server`,
  `gateway.restart_server`, `gateway.provision` and a `gateway.invoke` that failed
  without an answer from the tool report it. A tool's own error does not: it may
  have another cause. The server is not stopped for it. Replace the key where it is kept, then
  `gateway.restart_server`: a new value clears the state, and the same value
  keeps it until the provider accepts it, also when the server's command or
  package changed: the evidence is about the value. A key re-enabled at the
  provider with the same value is cleared by the next check that is answered
  200 (`gateway.restart_server` makes one, if the key is still one pmcp checks:
  see below) or by a gateway restart.
- It also ends when the server is started without the key, and when the key is
  gone from every layer and no instance runs, which `gateway.connect_server`,
  `gateway.restart_server`, `gateway.provision`, `gateway.refresh` and a
  `gateway.invoke` that would start the server notice (all but `gateway.refresh`
  then answer `missing_auth`, as without a rejection). While an
  instance still runs with the rejected key, it stays. A remote server connected
  under the name, and a config entry removed at `gateway.refresh` whose server no
  longer runs, reset it.
- The answer arrives shortly after the connect, so the `gateway.connect_server`
  call that starts the server usually cannot report it yet; `gateway.health`
  does. A call to one of the server's tools never clears it.
- The request has no redirect, no proxy and no environment-supplied CA, is
  limited to 5 seconds and 4 KiB, and neither delays nor fails the connect. On
  a network that requires a proxy or intercepts TLS it gets no answer, which
  changes nothing.
- The check is made only for a credential pmcp looked up (your stores or
  environment), and only when the entry runs the shipped package with the
  shipped command. A value your own config puts in the server's `env` is not
  checked. Nothing the check does prints the value. It is not added to the
  exact-value redaction that resolved `op://` values get: a plain key may be
  any text, and that redaction applies to every server's output.
- `API_TOKEN` is a generic name. One set in the gateway's own environment is
  used as Bright Data's key when no `BRIGHTDATA_API_TOKEN` is set, as before,
  so it is given to that server and checked with Bright Data.
- Only pmcp's shipped manifest may declare an `auth_check`: it decides where a
  credential is sent. One in a manifest overlay or a config file is refused --
  the entry loads without it, and `gateway.config_status` lists
  `auth_check_not_allowed_here` -- and a tool call that carries one is
  rejected.

While a rejection is recorded, each answer reports the first of these that it
found itself, with the rejection counted in: `policy_denied`,
`credential_unavailable`, `credential_rejected`, `missing_auth`,
`elicitation_required`, `insufficient_scope`, `unknown`. A server that is down
because its credential lookup failed is reported as without a rejection. With no
rejection recorded, nothing about these answers changes.

### Policy File

Create a policy file to control access and limits:

**~/.claude/gateway-policy.yaml**:
```yaml
servers:
  allowlist: []  # Empty = allow all
  denylist:
    - dangerous-server

tools:
  denylist:
    - "*::delete_*"
    - "*::drop_*"

packages:  # npm and Python packages; globs match the package NAME only
  allowlist:
    - "@acme/*"  # Discovered servers provision without a per-version approval
  denylist:
    - "*-evil-*"  # Refused even when approved, manifest-backed servers included

limits:
  max_tools_per_server: 100
  max_output_bytes: 50000

redaction:
  patterns:
    - "(api[_-]?key)[\\s]*[:=][\\s]*[\"']?([^\\s\"']+)"
    - "(password|secret)[\\s]*[:=][\\s]*[\"']?([^\\s\"']+)"
```

Every section except `limits` and `redaction` has an `allowlist` and a
`denylist` of glob patterns; a denylist match always refuses, and a non-empty
allowlist admits only what it matches. In `packages`, a name the allowlist does
not match is not refused outright: a discovered server's package then needs an
approval (see [below](#discovered-packages-need-an-operators-approval)). A
`packages.allowlist` therefore keeps no manifest server from starting, whether it
runs `npx` or `uvx`.

`limits.max_tools_per_server` cuts a longer tool list. `gateway.connect_server`,
and `gateway.provision` for a hosted server, then say how many tools were left out.

A non-empty `redaction.patterns` replaces pmcp's default patterns for that
policy file, so repeat any default you want to keep. PMCP's built-in credential
rules still apply.

Besides `servers`, `tools` (`server::tool`), `packages`, `limits` and
`redaction` shown above, three sections are available:

- `gateway_tools` — which `gateway.*` tools are advertised and callable (for
  example, allowlist only `gateway.health`, `gateway.catalog_search`,
  `gateway.describe` and `gateway.invoke`). Use the dotted names, also with
  `PMCP_HOST_SAFE_TOOL_NAMES=1`. A denylist entry that starts with `gateway_`
  is honored too; such an allowlist entry admits nothing. pmcp warns when it
  loads a policy whose `gateway_tools` denylist has an entry that matches no
  tool, such as `*_provision`.
- `resources` — downstream resources, matched as `server::uri`.
- `prompts` — downstream prompts, matched as `server::name`.

PMCP looks for the policy at `~/.claude/gateway-policy.yaml` or
`~/.claude/gateway-policy.json`, and for a project policy at
`.mcp-gateway-policy.yaml` or `.mcp-gateway-policy.json` at the project root
(`--project` when given, otherwise the project root found from the working
directory -- the same root as every other project input); a project policy is
ignored until approved with `pmcp trust approve`, and can only narrow the
operator's policy. `--policy` / `PMCP_POLICY` names one explicitly.

An explicitly requested policy (`--policy` or `PMCP_POLICY`) is a fail-closed
boundary: a missing, unreadable, malformed, or schema-invalid file terminates
startup.

Your own policy at a default location is fail-closed too. If the file is there but
cannot be read, does not parse, or is not a valid policy, pmcp does not start and
names the file and, for a parse error, the line. An empty file and a
`redaction.patterns` entry that is not a valid regular expression count as broken. So
does a link that leads nowhere, whether it is the file or a folder above it, such as
`~/.claude`. Only a file that is not there means "no policy". To run without one, move
the file away.

A project policy you approved can only narrow yours, so one that cannot be read or
parsed does not stop pmcp: it is ignored with a warning, and your own policy stays in
force. One that parses but is not a valid policy, such as a list or an empty `.yaml`
file, does stop the start. An invalid `redaction.patterns` entry in it is ignored with a
warning; the other entries, and the default patterns, count as if it were not there.

pmcp reads the policy when it starts. A change, or a mistake, in the file takes effect
at the next start; `gateway.refresh` does not read it again. `pmcp doctor` reports the
policy a start would use, or why it would fail. Run it after each edit.

#### Discovered packages need an operator's approval

A server registered with `gateway.register_discovered_server` runs an npm
package an agent chose, so it does not start until an operator opts that package
in. Registration resolves the package in the npm registry and pins the resolved
version into the server's install command and its `args` (`npx -y
name@version`); a package that does not resolve to one exact version is refused
at registration.

Only npm packages can be registered. `gateway.search_registry` shows the registry of
each package as `registry_type`, for example `npm`, `pypi` or `oci`. Before pmcp looks a
name up on npm, it checks how the MCP Registry lists it:

- Listed as an npm package: it is registered.
- Listed as anything else, or without a type: it is refused, and pmcp does not ask npm.
  To use such a server, add its own command, such as `uvx`, to your `.mcp.json`. This
  includes an npm package that the registry lists on another npm server
  (`registryBaseUrl`), or with an address that is empty or not text: pmcp takes packages from
  `registry.npmjs.org` only, and shows `npm on another server` as the type.
- Listed as an npm package in other upper or lower case letters: it is refused. Use the
  name as the registry writes it.
- Listed for several servers, for one as npm and for another as something else: the
  agent must pass `registry_type="npm"` to say that it chose the npm one, and the answer then names the other listing. Any other
  `registry_type` is always refused.
- Not listed, for example because the agent typed the name itself: it is taken as an npm
  name, and the answer says that the registry does not list it. For this check pmcp reads
  only the first pages of the MCP Registry, without sending the package's name, and npm
  packages need not be in it.
- The registry cannot be read: the name is taken as an npm name, and the answer says that
  pmcp could not check it.

Every listing that pmcp has read since it started counts, also from an earlier search.

After registration, pmcp refuses every start of the server
(`gateway.provision`, `gateway.connect_server`, `gateway.restart_server`, a tool call
or an automatic reconnect) until one of these holds:

- **The exact version is approved.** The refusal message prints the command to
  run, for example:

  ```bash
  pmcp trust approve-package @acme/example-server@1.4.2 --keys EXAMPLE_TOKEN
  ```

  Then provision again. The approval covers that one version: a registration that
  resolves to a newer version needs a new approval. `--keys` names the keys
  that the server asks for (without any, it is left out), and the approval covers only
  those: a registration that asks for another one needs a new approval.
- **The operator's policy allowlists the package name** under
  `packages.allowlist`, as in the example above. That does not cover a package that
  pmcp's catalog lists for a server that is
  [off until you allow it](#some-catalog-servers-are-off-until-you-allow-them): allow that
  server, or approve the exact version. 12 of these servers are hosted and have no package
  in the catalog, so for a package of the same vendor the allowlist decides.

A `packages.denylist` match refuses the package in every case, including when an
approval is recorded; such a refusal reports `auth_state="policy_denied"`, and
every other package refusal reports `auth_state="unknown"`. Package globs match the
name alone. A version-bearing entry such as `pkg@1.2.3` or `pkg==1.2.3` is rejected
when the policy loads, because it could never match; the message says which entry it is,
such as `entry 2 of packages.denylist`. A project `.mcp-gateway-policy.yaml`
can deny a package but cannot allow one the operator's policy does not.

`gateway.refresh` stops a discovered server when its approval is withdrawn, the policy denies
it, or a key it was started with is deleted. With a new value for a key, or a new version, it
stops too, and an allowed one starts again on its next use. Otherwise it keeps running. If
your MCP config or the catalog also has a server of that name, the name stands for that one.
A registration lasts until the gateway restarts.

`gateway.update_server` never updates a discovered server, approved or not. To move
one to a newer version, call `gateway.register_discovered_server` again with the
same `server_name` and `package`, approve the version it resolves, then connect it.

**A discovered server gets only keys that are stored for its npm package.** Store each
one yourself; the command asks for the value:

```bash
pmcp secrets set EXAMPLE_TOKEN --package @acme/example-server
```

An agent can store one with `gateway.auth_connect`, if you give it the value. The server
starts when all the keys in its `env_vars` are stored, and gets all of them. They go to
every discovered server that runs this package, whatever its name and version, and to no
other server. A key that is stored for another server, stands in `~/.env` or a project's
`.env`, or is exported does not count, and pmcp does not pass it on. `pmcp secrets check`
lists the package and the name of each stored key, never its value. Such keys are kept in
your user store only and cannot be `op://` references.

Of the variables in pmcp's own environment, a discovered server does not get those that
look like a key by their name (`..._TOKEN`, `..._KEY`, `..._HEADERS`, `SSH_AUTH_SOCK`), hold a
URL with a login (proxy settings excepted), start with `PMCP_`, are the name of a catalog server's key,
or have the same value in `~/.env` or a project's file. It gets the others, so a secret under
an ordinary name can reach it. It also runs under your account and can read your files: this
is not a sandbox.

A discovered server may declare in `env_vars` up to 20 names of up to 100 characters each,
and only credential-shaped ones: names ending in `_TOKEN`, `_KEY`, `_SECRET`,
`_SECRETS`, `_PASSWORD`, `_CREDENTIAL`, `_CREDENTIALS`, `_PAT`, `_DSN` or `_AUTH`.
Names that start with `NPM_CONFIG_`, `NODE_`, `COREPACK_`, `YARN_`, `PNPM_` or
`BUN_` (in any case) and names that affect code loading are refused even when
credential-shaped, because they change what `npx` fetches or how it runs. So are names
that start with `PMCP_`, and those that control the 1Password CLI. Configure
a server that needs any other variable in `.mcp.json` instead.

`.mcp.json` servers need no package approval and keep their env var rules. Neither do
manifest-backed servers, though [some of them](#some-catalog-servers-are-off-until-you-allow-them)
are off until you allow them. Beside that there is the denylist: a `packages.denylist` entry also refuses
a **manifest-backed** server whose package it names: in its `package` field, or in its
command or install command. pmcp reads these commands:

- `npx` and `npm exec` (or `npm x`): the package it runs, and those chosen with `--package`
  (for `npx` also `-p`). For an alias such as `short@npm:pkg@1.0` that is the package behind
  it, `pkg`.
- `uvx` and `uv tool run`: the package it runs (`name`, `name@version`, `name==version`),
  or the one in `--from` (`--from name[extra]==version command`), and those in `--with`.
  These names are compared as PyPI compares them: `Mcp_Server.Git` and `mcp-server-git`
  are one name, and `mcp[_.]server-git` matches it too. npm names stay case-sensitive.

An entry applies to npm and Python packages alike. Write the name without a version or
extras. Other commands, such as `uv run`, `uv tool install`, `python -m uv`, `env uvx`,
`pipx`, `bunx` or `docker`, are not read; give
such an entry in your overlay a `package` field, or deny it under `servers`. The denylist
is checked at `gateway.update_server`, in `pmcp refresh` and at
every start: at launch, `gateway.refresh`, `gateway.provision`,
`gateway.connect_server`, `gateway.restart_server`, a tool call that starts the
server, and an automatic reconnect. A server refused at launch or by
`gateway.refresh` is skipped with `policy_denied`, `gateway.health` shows the
remedy, and `gateway.refresh` stops one that is already running.
While any `packages.denylist` is in force, a manifest entry whose npm or uvx packages
pmcp cannot determine is refused too, and the refusal names the argument; without a denylist
it starts as before. These cannot be determined:

- an option pmcp does not know there. Before the package, `npx` may have `-y`, `--yes`, `-q`,
  `--quiet`, `-s`, `--silent`, `--no-install`, `--offline`, `--prefer-offline`,
  `--prefer-online`, `--ignore-scripts`, `--loglevel`, `-p` and `--package`, but not, for
  example, `--registry` or `-c`. `npm exec` may have the same without `-p`;
  write `--` before the server's own options, as in `npm exec -y pkg -- --port 80`. For uvx,
  `--with-requirements` and `--with-editable` are refused;
- a package given as a URL, a git repository, a file or a folder, such as `github:owner/repo`,
  `pkg@https://...`, `name @ https://...` or `./dir`;
- a command that starts `npm`, `npx`, `uv` or `uvx` through `npx` or `uvx`, such as
  `uvx uv tool run pkg`. Write the inner command alone.

`.mcp.json` servers are not checked against the package lists.

Approvals live in `~/.config/pmcp/package_approvals.json`, beside the trust
store. Review and remove them with:

```bash
pmcp trust list-packages
pmcp trust revoke-package @acme/example-server@1.4.2  # one version
pmcp trust revoke-package @acme/example-server        # every version
```

Every install spawn logs its command at WARNING before it runs. That includes
starting a stdio server whose command is `npx`, `uvx`, `pnpx` or `bunx`, in any
Windows or POSIX spelling (such as `C:\tools\npx.cmd` or `UVX.EXE`), and every `gateway.update_server` probe. Arguments are redacted except
the executable, the flags `-y`, `--yes` and `--quiet`, `--registry` (its name, not
its value) and a pinned `name@version`, so an operator can see which package ran
without a credential reaching the log.

#### Scoped advisor research

PMCP v1.20.0 adds the `scoped_advisor_audit.v1` profile for isolated advisor
research. Start each seat with the shipped policy, a unique lock directory, and
an explicit audit sink:

```bash
pmcp \
  --policy examples/scoped-advisor-policy.yaml \
  --audit-jsonl /run/board/seat-1/audit.jsonl \
  --lock-dir /run/board/seat-1/locks
```

The profile exposes only `gateway.health`, `gateway.catalog_search`,
`gateway.describe`, and `gateway.invoke`; downstream invocation is limited to
the policy's Firecrawl and Bright Data research patterns. Both servers are off until
you run `pmcp trust approve-server firecrawl brightdata`. MCP resource and
prompt surfaces are denied, and scoped catalog results omit native-CLI,
registry, and provision candidates. Every invoke must
supply `run_correlation_id`, `seat_correlation_id`, and a SHA-256
`evidence_label_digest` together. The append-only audit stores correlations,
tool/status/policy/result digests, and a hashed public-source reference—not raw
URLs, queries, arguments, credentials, or result bodies—and ends with one
fsynced completeness marker. A call whose arguments fail the tool's input schema
or its argument model is recorded as a separate `audit.rejection` event
(`terminal_status: "invalid_arguments"`) carrying only the tool, the failing JSON
path (caller-chosen keys shown as `null`) and the failing schema keyword (`null`
for a model rejection). The rejection the caller sees, and the log line, name the
same path and a reason taken from the schema, never the rejected value. Only
arguments that passed the tool's input schema, and only the top-level keys it
declares, are read into any record; a call denied by policy records none of its
arguments.

Consumers can fail closed on older installations with:

```bash
pmcp capabilities --json
```

The capability is active in `gateway.health` only when the exact explicit
advisor policy and audit sink are both present. Concurrent seats must use unique
`--lock-dir` and `--audit-jsonl` paths.

Tenant code-mode hosting uses the same policy fields. This example allows only
the tenant server, blocks a high-risk submission tool, bounds output, and sets
tenant artifact redaction patterns (in place of the default ones) without
granting access to unrelated MCP servers:

```yaml
servers:
  allowlist:
    - tenant-code-mode

tools:
  denylist:
    - "tenant-code-mode::run_script"
  allowlist:
    - "tenant-code-mode::get_*"
    - "tenant-code-mode::cancel_*"

limits:
  max_output_bytes: 50000

redaction:
  patterns:
    - "TENANT_CODE_MODE_[A-Z_]+=[^\\s]+"
    - "artifact_token=[^\\s]+"
```

For hosted tenant auth, keep credentials in PMCP's user or project env store
and reference only placeholders from config:
`${TENANT_CODE_MODE_MCP_TOKEN}` and `${TENANT_CODE_MODE_TENANT_ID}`. Use
`pmcp secrets set ... --scope project` or `gateway.auth_connect` to populate
env-store values (a key also in your user store wins over the project's; see
[the 2.x → 3.0 guide](docs/migrating-2.x-to-3.0.md#a-project-file-supplies-credentials-only)); the
gateway itself has no tenants and never reads a per-tenant env file
(see [Auth And Elicitation](#auth-and-elicitation)). PMCP diagnostics report missing
field or env-var names such as
`TENANT_CODE_MODE_MCP_TOKEN`; they must not print token values.

Hosted operators should require Bearer auth on `/mcp`, tune `--rate-limit` or
`PMCP_RATE_LIMIT` for the deployment, and keep `/health` and `/metrics` behind
network controls. `gateway.refresh`, `gateway.disconnect_server`, and
`gateway.restart_server` refuse while downstream requests or tasks are pending,
unless called with `force=true`, which cancels that work;
use downstream task IDs with `gateway.tasks_cancel` for tenant run
cancellation. PMCP task records are transient, and bounded: at most 100 per
server and 1000 in total. To cancel a task pmcp no longer tracks, call
`gateway.tasks_get` first, which tracks it again. A forced disconnect,
restart or refresh cancels only the tasks pmcp still tracks when it starts.
On a remote tenant server, a task that was evicted before then keeps running
after the disconnect. Cancel it explicitly first, with `gateway.tasks_get`
and then `gateway.tasks_cancel`. Durable sandbox logs, artifacts,
tenant authorization, and artifact retention remain responsibilities of the
companion tenant server and its deployment controls.

### CLI Commands

```bash
# Start the gateway server (default)
pmcp

# Check server status
pmcp status
pmcp status --json              # JSON output
pmcp status --verbose           # Include startup policy details when available
pmcp status --server playwright # Filter by server
pmcp status --pending           # Include pending requests
pmcp status --probe             # Connect to each configured server; if an HTTP gateway
                                # answers, its live status is shown instead

# View logs (reads .pmcp/logs/gateway.log in the current directory, after its
# rotated files gateway.log.5 to gateway.log.1)
pmcp logs
pmcp logs --follow              # Live tail
pmcp logs --tail 100            # Last 100 matching lines (default 50)
pmcp logs --level warn          # Only that level: debug, info, warn or error
                                # (a line whose level cannot be read is kept)
pmcp logs --server github       # Filter by server name

# Regenerate the cached tool descriptions the gateway uses for offline discovery
# (default cache dir: .mcp-gateway, relative to the current directory)
pmcp refresh
pmcp refresh --server context7  # Refresh specific server
pmcp refresh --force            # Refresh even if not stale
pmcp refresh --check-versions   # Report newer package versions without refreshing
                                # (honours --cache-dir; a server whose package cannot
                                #  be looked up is listed as not confirmed;
                                #  --server NAME checks only that one)

# Update subordinate MCP server packages (needs a running HTTP gateway at PMCP_GATEWAY_URL)
pmcp update context7
pmcp update --all --json

# Upgrade pmcp itself (detects uv tool vs pip --user)
pmcp upgrade --dry-run
pmcp upgrade --restart-service

# Machine-readable capability/version metadata
pmcp capabilities --json

# Write a project .mcp.json (interactive). pmcp ignores it until you run
# `pmcp trust approve <path>/.mcp.json`
pmcp init

# Render client setup snippets
pmcp setup
pmcp setup --client claude --mode stdio
pmcp setup --client opencode --mode http --write

# Show the effective config, startup policy and guidance settings
pmcp config status --json
pmcp config startup-policy
pmcp -c FILE config status      # with the gateway's own -c file, if it has one
pmcp guidance

# Run diagnostics for lock/mode/http checks
pmcp doctor
pmcp doctor --project /path/to/project
pmcp doctor --timeout 10        # HTTP health probe timeout (default 3s)
pmcp doctor --probe github     # Isolated protocol report for one eligible server

# Manage project/user secrets
pmcp secrets set API_TOKEN --scope user   # prompts for the value
pmcp secrets set API_TOKEN --package @acme/example-server   # for a discovered package only
pmcp secrets sync --from-scope user --to-scope project --overwrite
pmcp secrets check              # JSON: keys required by configured servers, present/missing

# Store a credential for a server and retry provisioning through the running
# HTTP gateway (CLI form of gateway.auth_connect)
pmcp auth connect github --scope user     # prompts for the credential, if one is missing
# --credential stores the key, also a new one for a server that works. Exit 0 means
# stored, also if the server then does not start (--json: read provision.ok); exit 1
# means not stored. Like a value given to `secrets set`, it is visible in `ps` output.
# A server that runs uses the new key after gateway.restart_server. With --scope project,
# a key of the same name in your user store wins again once the gateway restarts, unless
# the project configures the server itself.
pmcp auth connect github --credential "$NEW_KEY"
# A catalog server that is off needs `pmcp trust approve-server` before it starts. Its key
# is stored with --credential also before that; without --credential the command exits 1.
# A remote server of your own: name the variable that its header uses.
pmcp auth connect my-remote --env-var MY_REMOTE_TOKEN --credential "$KEY"
pmcp auth acknowledge my-remote --elicitation-id <id>

# Approve, list and revoke trust decisions
pmcp trust approve /abs/path/to/project/.mcp.json   # a project config file's current bytes
pmcp trust approve --dry-run /abs/path/to/project/.mcp.json   # only show what it sets up
pmcp trust list
pmcp trust revoke /abs/path/to/project/.mcp.json
pmcp trust approve-package @acme/example-server@1.4.2  # a discovered package, one exact version
pmcp trust approve-package @acme/example-server@1.4.2 --keys API_TOKEN  # which may ask for this key
pmcp trust list-packages
pmcp trust revoke-package @acme/example-server         # every version, or name@version for one
pmcp trust approve-server playwright                   # a catalog server that is off until you allow it
pmcp trust list-servers                                # those off that you seem to use; --all for all
pmcp trust revoke-server playwright
```

### Gateway options and environment variables

Options for the gateway itself (`pmcp` with no subcommand):

| Flag | Env var | Default | Purpose |
| --- | --- | --- | --- |
| `--transport {stdio,http}` | `PMCP_TRANSPORT` | `stdio` | Transport to serve. Empty counts as unset; pmcp does not start with any other value. |
| `--host` | `PMCP_HOST` | `127.0.0.1` | HTTP bind address. Any other than this computer's own needs [a login](#security). |
| `--port` | `PMCP_PORT` | `3344` | HTTP port. |
| `-l`, `--log-level` | `PMCP_LOG_LEVEL` | `info` | `debug`, `info`, `warn` or `error`; `--debug` and `-q` are shorthands. |
| `--log-format {text,json}` | — | `text` | `json` emits one JSON object per line. |
| `-p`, `--project` | — | discovered | Project root for `.mcp.json` discovery. |
| `-c`, `--config` | `PMCP_CONFIG` | — | Extra MCP config file. |
| `--policy` | `PMCP_POLICY` | discovered | Policy file (YAML or JSON). |
| `--lock-dir` | `PMCP_LOCK_DIR` | `~/.pmcp` | Singleton lock directory. |
| `--audit-jsonl` | `PMCP_AUDIT_JSONL` | — | Scoped-advisor audit sink. |
| `--auth-token` | `PMCP_AUTH_TOKEN` | — | Shared-secret bearer token (HTTP only). Over HTTP, pmcp does not start with an empty `--auth-token` or a variable that has only white space in it. An empty `PMCP_AUTH_TOKEN` means no login, and pmcp logs a warning. |
| `--auth-token-file` | — | — | Read the token from a file (whitespace stripped; over HTTP, pmcp does not start with an empty file); cannot be combined with `--auth-token`. |
| `--max-concurrent-spawns` | `PMCP_MAX_SPAWNS` | `8` | Child MCP server processes spawned at once. |
| `--rate-limit` | `PMCP_RATE_LIMIT` | `0` (unlimited) | Requests per minute per client IP on `/mcp`. |
| `--request-timeout` | `PMCP_REQUEST_TIMEOUT` | `60` | HTTP control timeout, in seconds: bounds reading a request body and then the wait for the request to start being served. It does not cut a request that has started; that is bounded by the cap under [Downstream call tunables](#downstream-call-tunables), which is 600 seconds by default. |

The auth and OAuth flags are listed under [Security](#security). Precedence is
not uniform: `PMCP_TRANSPORT`, `PMCP_HOST`, `PMCP_PORT` and `PMCP_LOG_LEVEL`
override the flag whenever they are set (for the log level, `--debug` and `-q`
still win over `PMCP_LOG_LEVEL`), while every other variable above is read only
when its flag is absent. `--auth-token` and `--auth-token-file` cannot be
combined; either one wins over `PMCP_AUTH_TOKEN`.

Other environment variables:

| Env var | Purpose |
| --- | --- |
| `PMCP_GATEWAY_URL` | Running HTTP gateway that `pmcp status`, `pmcp update`, `pmcp auth`, `pmcp doctor`, `pmcp secrets set NAME op://...` and `pmcp secrets migrate-op` talk to (default `http://127.0.0.1:3344/mcp`). |
| `PMCP_MANIFEST_PATH` | Explicit manifest overlay ([Private manifest overlay](#private-manifest-overlay)). |
| `PMCP_SKILLS_FIRST_PARTY`, `PMCP_SKILLS_FIRST_PARTY_SHA256` | Operator-exported switch (`0` default, `1`) and manifest pin for [First-party Skills](#first-party-skills-opt-in). |
| `PMCP_STRICT_TOOL_HINTS` | Operator-exported `0` (default) or `1`; `1` floors untrusted LOW discovery hints to MEDIUM. Effective user/custom definitions with `trust_tool_hints: true` may retain LOW; destructive hints still escalate to HIGH. |
| `PMCP_HOST_SAFE_TOOL_NAMES` | Operator-exported `0` (default) or `1`; `1` lists the gateway's tools as `gateway_invoke` instead of `gateway.invoke` ([Tool Names Without Dots](#tool-names-without-dots)). |
| `PMCP_MAX_LISTEN_STREAMS` | Concurrent `subscriptions/listen` streams (default `64`). |
| `PMCP_STDIO_READ_LIMIT`, `PMCP_REQUEST_CEILING_MS`, `PMCP_MAX_SSE_EVENT_SIZE_BYTES` | [Downstream call tunables](#downstream-call-tunables). |
| `PMCP_REGISTRY_ALLOW_PRIVATE`, `PMCP_REGISTRY_PRIVATE_ENDPOINT` | [Private registry](#private-registry-debugging-opt-in). |
| `PMCP_FEEDBACK_TOKEN`, `PMCP_FEEDBACK_REPO` | [Feedback Telemetry](#feedback-telemetry). |
| `PMCP_LEGACY_MANIFEST_AUTOSTART` | Legacy manifest `auto_start` entries (see [Adding Custom Servers](#adding-custom-servers)). |

### `pmcp doctor` (Recommended before/after upgrades)

Use `pmcp doctor` to diagnose common PMCP startup and connectivity issues. It checks:

- `lock`: reports whether a gateway holds the singleton lock at `~/.pmcp/gateway.lock` (the file itself stays between runs and is harmless when nothing holds it). If the gateway runs with `--lock-dir` or `PMCP_LOCK_DIR`, give doctor the same one: `pmcp doctor --lock-dir /custom/path`
- `mode`: detects local command-mode MCP config conflicts when a shared PMCP system service is running
- `http`: probes the unauthenticated `/health` endpoint derived from `PMCP_GATEWAY_URL` or `http://127.0.0.1:3344/mcp`
- `policy`: names the policy files a gateway started here would use, or the file and line that would stop it. It reads the default files and an exported `PMCP_POLICY`, not the options of a running service
- `trust`: names each project file pmcp is ignoring because you have not approved its current content (`.mcp.json`, `.pmcp/manifest.yaml`, `.mcp-gateway-policy.yaml` or `.json`), with the `pmcp trust approve` command to run once you have read it
- `config`: names each config file that cannot be read or parsed, a missing file that `PMCP_CONFIG` names, and each entry pmcp cannot use
- `remote`: detects unresolved remote downstream header environment references
- `install`: detects conflicting `uv tool` and `pip --user` installs
- `credentials`, `credential-source`: an unreadable user store, refused or duplicate credentials, and the layer each server's credential comes from
- `secret_refs`: the 1Password token files searched and what the running gateway reports; `--resolve` also looks up each reference (see [1Password secret references](#1password-secret-references-op))

Example:

```bash
pmcp doctor
```

If any checks fail, follow the command in the output and rerun `pmcp doctor`.
Only a failed check makes it exit 1; warnings exit 0.

To observe one downstream server's protocol support, run:

```bash
pmcp doctor --probe github
pmcp --project /path/to/project --config /path/to/servers.json --policy /path/to/policy.yaml doctor --probe github --timeout 10
```

`--probe SERVER` selects an alias from the same configuration, project trust and
server policy checks as `status --probe`. `--project`, `--config` and `--policy`
can appear before or after either subcommand. Both commands honor operator-exported
`PMCP_CONFIG` and `PMCP_POLICY` when the corresponding flag is absent; checkout
dotenv values cannot select these files. A missing or unreadable explicit policy
fails closed with exit 1. Unknown, denied, self-referential
and untrusted targets produce `reason: unavailable` without a downstream
connection. Missing or unavailable credentials produce
`reason: credential_unavailable`, retaining the eligible target's transport.
Local targets matching a manifest entry must satisfy its credential requirement,
including any declared optional-credential conditions. Only the selected eligible target's remote
headers or local secret references are resolved, and resolution failure prevents
the probe. Local references follow the existing source/opt-in rules.

The command prints one JSON report with exactly these fields:

| Field | Meaning |
| --- | --- |
| `server` | Selected alias |
| `transport` | `streamable-http`, `sse`, `stdio`, or `unknown` when eligibility prevented selection |
| `modern_versions`, `legacy_versions` | Revisions observed on successful wire exchanges; empty if unobserved |
| `modern_status`, `legacy_status` | `observed` or `unknown` |
| `reason` | `none`, `unavailable`, `credential_unavailable`, `timeout`, `cancelled`, `malformed`, or `unsupported` |

For an effective operator-opted-in modern HTTP peer, doctor uses the modern
adapter for one bounded `server/discover` request. It sends installed `pmcp`
identity and the definition’s own credential, with no legacy initialization,
redirect following, cookie/session reuse or session DELETE. Discovery alone
does not qualify an ordinary operation or the external pilot. The legacy fields
remain empty/unknown. Missing operator credentials fail closed; arbitrary
configured headers are neither resolved nor forwarded by this route. Both the
modern gateway and doctor refuse reference-shaped credential values (including
`op://`); the binding accepts a literal operator credential, not a secret
reference to resolve. The timeout and caller
cancellation leave bounded transport cleanup owned until it finishes; a process
with 32 unfinished modern probes refuses another as `unavailable`.

A rejected modern opt-in, including a modern stdio definition, reports
`reason: unavailable` with `transport: unknown` and unobserved versions. Doctor
does not resolve legacy headers or credentials, start a child, contact the peer
or fall back to the legacy probe for that entry. Remove the rejected opt-in
explicitly to use the ordinary legacy probe.

A refused modern opt-in makes no modern contact, and the gateway keeps serving that entry on its legacy route (for example, a modern-stdio entry starts as an ordinary legacy stdio child); `doctor --probe` reports the refusal rather than probing the legacy route.

For other eligible entries, discovery and legacy initialization use separate
disposable connections within one `--timeout` budget (default 3 seconds; finite and nonnegative), including any
local credential resolution. Cleanup may finish after the deadline. Successful
observations survive a later failed attempt; `reason` records the first failure
in attempt order. Both exchanges must succeed to report both eras. The report
contains no URLs, headers, credential values or peer messages. A refusal or
inconclusive report is still a completed diagnostic (exit 0); inspect the fields
rather than treating the exit code as proof of protocol support.

Probe mode performs only this diagnostic, does not alter running gateway
connections or caches, and cannot be combined with `--resolve`. Plain
`pmcp doctor` retains the health checks above and does not probe downstream
servers; `--config` and `--policy` require `--probe` for doctor. Ctrl-C during
`doctor --probe` or `status --probe` stops the command with exit 130 and no
completed report. Modern cleanup remains owned until completion or process
shutdown; other probe connections are disposed before return. Package-runner spawns emit the same
redacted WARNING argv line as ordinary server connections.

### Singleton Lock

By default, PMCP uses a global lock at `~/.pmcp/gateway.lock` to ensure only one gateway runs per user. The lock is held by the running gateway and released when it exits (or dies); the file itself is never removed, so a leftover file never blocks a start and never needs deleting. The lock file must be a plain regular file, and a link at its name is refused. The default `~/.pmcp` may be your own symlink (for example into a dotfiles repository): it follows exactly the rule `~/.config/pmcp` follows for the trust store -- accepted wherever it leads, except into a checkout being judged (the project pmcp serves, or the one it was started in). An explicit `--lock-dir` / `PMCP_LOCK_DIR` that is itself a symlink is refused, since a repository can supply that path. This prevents multiple gateway instances from spawning duplicate downstream servers.

**Override the lock directory:**

```bash
# CLI flag
pmcp --lock-dir /custom/path

# Environment variable
export PMCP_LOCK_DIR=/custom/path
pmcp
```

**Per-project lock (not recommended):**

```bash
pmcp --lock-dir ./.mcp-gateway
```

### Downstream call tunables

```bash
# Per-line stdout read limit for downstream stdio servers (default 10 MiB).
# A single response line larger than this is dropped (failing only that call,
# with the server kept connected) rather than disconnecting the server. The
# error's suggestion names this variable.
export PMCP_STDIO_READ_LIMIT=$((20 * 1024 * 1024))

# Absolute backstop for a single downstream tool call (default 600000ms / 10 min).
# `timeout_ms` is an INACTIVITY timeout — a call survives as long as the server
# keeps producing output; this ceiling caps total wall-clock time for tool calls
# so a chatty-but-never-completing call cannot hang forever.
# On the HTTP transport it also sets the absolute cap for every other request
# that has started (see below).
export PMCP_REQUEST_CEILING_MS=600000

# Largest single SSE event accepted from a remote (HTTP) downstream server,
# in bytes (default 1048576). See "Remote SSE event limit" below.
export PMCP_MAX_SSE_EVENT_SIZE_BYTES=$((4 * 1024 * 1024))
```

The per-call inactivity timeout is `gateway.invoke`'s `options.timeout_ms`
(default `30000`, range `1000`–`300000`).

**HTTP request lifetimes.** On `--transport http` three limits apply to one
request, and none overrides another:

| Limit | Setting | Applies to |
| --- | --- | --- |
| Control timeout | `--request-timeout` / `PMCP_REQUEST_TIMEOUT`, seconds (default `60`) | Reading the request body, and then, timed from the end of that read, the wait for the request to start being served. A request that has not started by then gets `504`. |
| Inactivity timeout | `options.timeout_ms` on `gateway.invoke` | A downstream tool call that produces no output. |
| Absolute cap | The larger of `PMCP_REQUEST_CEILING_MS` (milliseconds, default `600000`) and `--request-timeout` (seconds) | Every request that has started, except `subscriptions/listen`: downstream tool calls, gateway-local tools such as `gateway.provision`, and non-tool requests such as `tools/list` and `resources/read`. |

A request has started once a gateway handler is running for it or the first
response byte has been sent. A request at 2025-11-25 or earlier that is
answered over SSE has started as soon as its body is read, because its
response headers are sent before it is dispatched. `--request-timeout` used to
cut every request at its value, started or not, so a healthy tool call over
HTTP ended at 60 seconds with a truncated stream; it no longer does. Raising
`--request-timeout` above the ceiling still raises the cap, so a request that
completes today is never shortened.

A downstream tool call that reaches `PMCP_REQUEST_CEILING_MS` is answered by
the gateway's own tool timeout (`E303`, as a tool result). The HTTP cap is
timed from the end of the body read and waits 5 seconds longer than the
configured value, so that answer is delivered first for a call that began
within a few seconds of its request.
When the HTTP cap itself fires — a gateway-local tool or another request ran
too long, or a downstream call started late in its request (after a slow lazy
server start, for example) — the gateway
cancels the work, tells the downstream server to stop any call in flight, and
answers once with JSON-RPC error `-32001`, which states the limit that applied
(the ceiling plus the 5 seconds) and names both settings. The HTTP status of
that answer is the one the response already had (`200`). A request that is
still open 5 seconds later has its connection closed, and the gateway waits at
most 5 more seconds for work that ignores its cancellation.
`subscriptions/listen` streams have no absolute cap.

With the defaults, then, one request can hold its connection for up to 60
seconds while its body is read and 615 seconds (600 + 5 + 5 + 5) after that.
This is longer than before for two cases that `--request-timeout` used to end
at 60 seconds: a request whose answer never reaches it (for example one whose
JSON-RPC id a later request on the same session reuses while it is in flight)
and a client that stops reading its response. If you need a tight bound on how
long a request can hold a connection, lower `PMCP_REQUEST_CEILING_MS`; the cap
is never lower than `--request-timeout`.

One request reaching its cap does not disturb another: a lazy server start
that several requests are waiting for keeps running for the others, and
finishes even if every request waiting for it has ended.

**Remote SSE event limit.** `PMCP_MAX_SSE_EVENT_SIZE_BYTES` defaults to 1048576
bytes. It applies to streamable HTTP servers; legacy HTTP+SSE reports
unsupported enforcement. Oversized events fail, including blobs; increase this
finite setting for larger valid events. Failed operations are not replayed.

In more detail:

- The value is a positive decimal integer of bytes. There is no unlimited
  setting: an empty value, `0`, a negative number, `none`, `unlimited` or
  anything else that is not plain digits makes every remote server fail to
  connect, with a message that names the setting and never shows the value.
  Unset it to use the default. It is read from the gateway's own environment
  once for each connection to a remote server; a project file cannot set it.
  A connect that an unusable value stops is not retried.
- Each connection to a remote server logs one line, for example
  `SSE event limit: transport=streamable-http mcp_sdk=2.4.1 limit_bytes=1048576 enforcement=supported`.
  `supported` means the installed MCP SDK's streamable HTTP client accepts the
  limit (`max_sse_event_size`) and pmcp passed it.
  `unsupported` means pmcp did not pass it, as with every legacy HTTP+SSE
  server. The SDK applies its own limit there, 1 MiB. An
  event over that limit then ends as an ordinary downstream error or
  disconnect, as before, and raising `PMCP_MAX_SSE_EVENT_SIZE_BYTES` does not
  change it.
- The bytes counted are those of one event's lines (field names included), so
  the limit applies to one whole response, for example one tool result with
  its base64 image.
- Where enforcement is supported, an event over the limit fails every request
  that is waiting on that server with an error naming the limit and the
  setting. The result is never returned shortened. The connection is closed
  and no automatic reconnect is scheduled; the next request for the server
  opens a new connection, whatever the server's config source. The failed
  requests are not sent again: the server may already have carried them out.
  An oversized event during connect fails the connect, and that connect is
  not retried.
- pmcp recognises an overflow by the error the SDK reports it with, as the
  answer to a request that is waiting. A server, or a proxy in front of it,
  that answers a waiting request with exactly that error is treated the same
  way; the effect is limited to that server's own connection.
- The SDK reads a server's notification stream (the standalone `GET` stream)
  itself and retries it itself; an oversized event there is not reported to
  pmcp.


## Deprecations

- The `mcp-gateway` command no longer exists; the package installs only `pmcp`.
- Use `pmcp` for all CLI commands.
- Migration examples:
  - `mcp-gateway refresh --force` -> `pmcp refresh --force`
  - `mcp-gateway status --json` -> `pmcp status --json`

## Docker

Build the image from a clone. The published `latest` tag is no longer updated.

```bash
docker build -t pmcp .

# Serves stdio: run it from your MCP client, with -i and without -t
docker run -i --rm \
  -v ~/.mcp.json:/home/appuser/.mcp.json:ro \
  -v ~/.env:/app/.env:ro \
  pmcp
```

From `/app/.env` pmcp takes credentials only, not `PMCP_*` settings. The image
has no Node or uv, so servers started with `npx` or `uvx` need an image you
extend; remote servers work as they are.

To serve HTTP from a container, pmcp must listen on `0.0.0.0` inside it. Publish the
port on this computer only, and reach it as `http://127.0.0.1:3344/mcp`:

```bash
docker run --rm -p 127.0.0.1:3344:3344 -v ~/.mcp.json:/home/appuser/.mcp.json:ro \
  pmcp --transport http --host 0.0.0.0
```

The warning about the missing login at the start is expected here. Other containers and
computers use another address, so they need [a login](#security).

## Development

```bash
# Clone the repo
git clone https://github.com/Consiliency/pmcp
cd pmcp

# Install with uv (recommended)
uv sync --all-extras -p 3.12

# Run tests
uv run --locked python scripts/pytest_temp.py --

# Run with debug logging
uv run pmcp --debug
```

### Running Tests

```bash
# Run all tests
uv run --locked python scripts/pytest_temp.py --

# Run with coverage
uv run --locked python scripts/pytest_temp.py -- --cov=pmcp

# Run specific test file
uv run --locked python scripts/pytest_temp.py -- tests/test_policy.py -v
```

### Project Structure

```
pmcp/
├── src/pmcp/
│   ├── __init__.py
│   ├── __main__.py           # python -m pmcp entry
│   ├── cli.py                # CLI commands (status, logs, setup, doctor, trust, ...)
│   ├── server.py             # MCP server implementation
│   ├── config/
│   │   └── loader.py         # Config discovery (.mcp.json)
│   ├── client/
│   │   └── manager.py        # Downstream server connections
│   ├── policy/
│   │   └── policy.py         # Allow/deny lists
│   ├── tools/
│   │   └── handlers.py       # Gateway tool implementations
│   ├── transport/
│   │   └── http.py           # Streamable HTTP transport
│   ├── auth.py               # HTTP auth modes (shared-secret, resource-server)
│   └── manifest/
│       ├── manifest.yaml     # Server manifest
│       ├── loader.py         # Manifest loading and overlays
│       ├── installer.py      # Server provisioning
│       └── environment.py    # Platform/CLI detection
├── tests/                    # Test suite
├── Dockerfile
├── docker-compose.yml
├── .env.example
├── pyproject.toml
└── README.md
```

## Troubleshooting

### Server Won't Connect

```bash
pmcp status --probe             # connects to each configured server; if an HTTP gateway
                                # answers, shows its live status instead
pmcp logs --level error
```

If a hosted server refuses the connection with HTTP 400, 401 or 403, the answer
of `gateway.connect_server` or `gateway.provision`, and `gateway.health`, name the
status and the variable whose key to check. For an entry without such a variable
they say to check the login in its headers or URL.

Then reconnect it with `gateway.restart_server` or `gateway.connect_server`.
(`pmcp refresh` regenerates cached tool descriptions; it does not reconnect a
running gateway's servers.)

### Missing API Key

`gateway.request_capability` and `gateway.provision` report the variable a
manifest server needs (`env_var`, `env_instructions`); `pmcp secrets check`
lists the keys your configured servers require and which are missing.

```bash
# Set the key in the shell that starts pmcp...
export GITHUB_PERSONAL_ACCESS_TOKEN=ghp_...

# ...or store it through a running HTTP gateway (prompts for the value). `github` is off
# until you allow it, so run this first: pmcp trust approve-server github
pmcp auth connect github --scope user
```

### Tool Invocation Fails

```
gateway.catalog_search({ query: "tool-name" })
gateway.describe({ tool_id: "server::tool-name" })
gateway.list_pending()
```

If `gateway.refresh` reports pending requests or active MCP tasks, inspect them
with `gateway.list_pending()` and `gateway.tasks_list()`, or retry refresh with
`force=true` to cancel them before reloading server configuration.

If `gateway.disconnect_server` or `gateway.restart_server` reports pending
requests or active MCP tasks, inspect `gateway.list_pending(server="<name>")`
and `gateway.tasks_list(server_name="<name>")`, or retry with `force=true` to
cancel only that server's pending work.

## License

MIT
