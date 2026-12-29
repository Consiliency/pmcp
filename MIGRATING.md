# Upgrading from 3.x to 4.0

pmcp 4.0.0 is a major release because it refuses some things 3.1.0 accepted.
Most of them affect only a gateway that serves HTTP in resource-server mode
(`--auth-mode resource-server`). Such a gateway can refuse to start, or refuse
tokens it used to accept, until you change one setting. The rest change what
downstream servers, resource reads and long HTTP requests are allowed to do.

This guide has a section for every item in the CHANGELOG's *Upgrade notes* for
4.0.0, in the same order, and one for the changes on `main` since 4.0.1. Each
breaking change for 4.0.0 answers four questions: **Am I affected?**, **What
changed**, **What to do**, and **How to verify**. The CHANGELOG has the full
detail.

Examples use `~` for your home directory. A gateway started by a systemd user
service writes its log to `~/.pmcp/logs/gateway.log`; one started from a
checkout writes it to `.pmcp/logs/gateway.log` there.

## Which steps apply to you

| You run now | Read and do, in this order |
|---|---|
| 2.x | The archived [2.x → 3.0 guide](docs/migrating-2.x-to-3.0.md), then the row for 3.1.0 |
| 3.0.x | [From 3.0.x: what 3.1.0 changed](#from-30x-what-310-changed), then the row for 3.1.0 |
| 3.1.0 | [Breaking changes](#breaking-changes), and [Unreleased](#unreleased-after-401) if you install from `main`. Then the [Upgrade checklist](#upgrade-checklist) |
| 4.0.0 or 4.0.1 | [Unreleased](#unreleased-after-401) if you install from `main`. Then steps 2 to 5 of the [Upgrade checklist](#upgrade-checklist). With first-party Skills, also print a [new pin](#first-party-skills-need-the-400-manifest-pin) for each version you install |

Read those sections **before** you install and restart: some settings that work
now stop the gateway from starting, or deny every tool, after the upgrade.

## Contents

- [Which steps apply to you](#which-steps-apply-to-you)
- [Upgrade checklist](#upgrade-checklist)
- [From 3.0.x: what 3.1.0 changed](#from-30x-what-310-changed)
- Breaking changes, in the order of the Upgrade notes:
  [authorization metadata](#resource-server-mode-publishes-authorization-metadata-and-checks-it-at-startup) ·
  [principal claim](#resource-server-tokens-must-carry-the-principal-claim) ·
  [protocol versions](#downstream-servers-must-use-a-supported-protocol-version-and-return-supported-results) ·
  [resource reads](#resource-reads-are-routed-by-origin-and-bounded) ·
  [request timeout](#http---request-timeout-no-longer-ends-a-started-request) ·
  [`servers` policy and `pmcp:` URIs](#the-servers-policy-also-covers-prompts-and-resources-and-pmcp-uris-are-reserved) ·
  [`pmcp doctor` flags](#pmcp-doctor-refuses---config-and---policy-without---probe) ·
  [Skills pin](#first-party-skills-need-the-400-manifest-pin)
- [Other things you may notice](#other-things-you-may-notice)
- [Unreleased (after 4.0.1)](#unreleased-after-401)
- [Rolling back to 3.1.0](#rolling-back-to-310)

## Upgrade checklist

1. **Find out whether you run resource-server mode.** Look at how the gateway
   starts:

   ```bash
   systemctl --user cat pmcp | grep -E 'auth-mode|oauth-|PMCP_AUTH_MODE'
   ```

   If nothing prints and you don't pass `--auth-mode resource-server` (or
   export `PMCP_AUTH_MODE=resource-server`) anywhere else, the first two
   sections under [Breaking changes](#breaking-changes) don't apply to you.

2. **Change your settings first.** Go through the sections that the
   [table above](#which-steps-apply-to-you) names for your version, and change
   what your present version accepts too: policy entries, stored keys, package
   pins, scripts and clients. Add new keys and package names beside the old ones,
   and remove the old ones only when you will not roll back.

   The new resource-server flags are the exception, because 3.1.0 refuses to start
   with them. Do one of these:

   - set their environment forms in the gateway's service now:
     `PMCP_PROTECTED_RESOURCE_METADATA_URL`, `PMCP_AUTHORIZATION_SERVER_ISSUERS`
     and `PMCP_PRINCIPAL_CLAIM`. 3.1.0 ignores them; or
   - install in step 3 without `--restart-service`, add the flags to the service,
     and only then restart.

3. **Install the new version.** Use whichever matches how you installed pmcp:

   ```bash
   pmcp upgrade --dry-run     # shows the command it would run (uv tool or pip)
   pmcp upgrade
   # or, by hand:
   uv tool upgrade pmcp
   pip install --upgrade pmcp
   # with uv, if you installed with a limit, such as 'pmcp>=3,<4' from the 2.x guide:
   uv tool install --force pmcp
   ```

   `uv` keeps such a limit, so `pmcp upgrade` and `uv tool upgrade pmcp` do not go
   past it. The last command lifts it.

   To stay on 3.x for now, use `uv tool install --force 'pmcp<4'` or
   `pip install 'pmcp<4'`, and pin `pmcp<4` in any requirements file or
   lockfile that installs pmcp.

4. **Restart the gateway**, with `systemctl --user restart pmcp`, or with
   `pmcp upgrade --restart-service` in step 3 if step 2 left nothing to add.
   Check that `pmcp --version` prints `pmcp 4.0.0` or later. On Python 3.14 you need 4.0.1 or later: 4.0.0
   does not start there.

5. **Check the configuration and the servers:**

   ```bash
   pmcp config status
   pmcp doctor
   pmcp status --probe
   ```

   A resource-server gateway that refuses to start prints the reason and
   exits; see the first section. A downstream server that no longer connects
   is covered in the third section.

6. If anything blocks you, [roll back to 3.1.0](#rolling-back-to-310). Read
   that section first: 3.1.0 refuses to start with some of the flags this
   guide asks you to add.

## From 3.0.x: what 3.1.0 changed

Skip this if you already run 3.1.0 or later. The linked sections of the
archived guide have the full steps.

- **From 3.0.0 only: what 3.0.1 changed.**
  - `mcp` must be 2.2.0 or later and `aiohttp` 3.14.4 or later. Raise older pins.
  - A remote server that redirects to another origin no longer connects. Put the
    final URL in its config entry.
  - A refused argument now reads `Input validation error: $.<path>: <reason>`.
    Change a client that matches the old wording, such as `is not of type`.
- **Servers no longer inherit 1Password variables.** pmcp removes
  `OP_SERVICE_ACCOUNT_TOKEN`, the other `OP_*` control variables and
  `CREDENTIALS_DIRECTORY` from its environment. Put the value a server needs in
  that server's own `env`. An `op://` value that pmcp looks up as a credential
  is no longer passed on as text: pmcp resolves it if it is in your user store
  and refuses it otherwise. An HTTP gateway whose `PMCP_AUTH_TOKEN` is an
  `op://` reference does not start.
  [Steps](docs/migrating-2.x-to-3.0.md#1password-secret-references-optional).
- **Writing the user store takes a lock**, `pmcp.env.lock`, beside
  `~/.config/pmcp/pmcp.env`. `pmcp secrets set` and `gateway.auth_connect`
  refuse if that name is a link, a directory or another user's file.
  [Steps](docs/migrating-2.x-to-3.0.md#1password-secret-references-optional).
- **A user store that cannot be read stops the servers that need it.** They
  report `credential_unavailable` instead of starting without a key. Run
  `chmod 600 ~/.config/pmcp/pmcp.env`, then `pmcp doctor`.
- **A rotated or deleted key counts at the server's next restart**, without a
  gateway restart, and `gateway.auth_connect` no longer replaces a value from
  your shell or `~/.env`.
  [Steps](docs/migrating-2.x-to-3.0.md#a-rotated-user-store-key-is-used-at-the-next-server-restart).
- **`certifi` must be 2026.10.19 or later.** Raise an older pin. A client that
  lists every `auth_state` value also needs the new `credential_rejected`.
  [Steps](docs/migrating-2.x-to-3.0.md#bright-datas-key-is-checked-with-the-provider).

## Breaking changes

### Resource-server mode publishes authorization metadata and checks it at startup

**Am I affected?** You are if the gateway serves HTTP with
`--auth-mode resource-server` and either:

- its `--oauth-audience` is not an absolute `http://` or `https://` URL (for
  example `api://pmcp` or a bare client id); or
- its `--oauth-issuer` is not an absolute `http://` or `https://` URL with a
  host and no whitespace, user information, query or fragment, and its
  audience is a public `https://` URL (so metadata is published).

You are also affected if your own code calls `create_http_app` with
`authorization_server_metadata_url` and relies on it to fill
`authorization_servers` in the protected-resource metadata. So are you if it
passes `protected_resource_metadata_url`: the URL's path and, in resource-server
mode, the issuer are now checked at startup.

**What changed.** 3.1.0's command line published no protected-resource
metadata. 4.0.0 publishes it in resource-server mode. Unless you set the new
`--protected-resource-metadata-url` (or `PMCP_PROTECTED_RESOURCE_METADATA_URL`),
pmcp derives it from the audience:
`scheme://authority/.well-known/oauth-protected-resource<audience path>`. The
gateway serves the document at that URL's path, and a `401` now names it as
`resource_metadata`. Its `authorization_servers` lists the issuer identity:
`--authorization-server-issuer` (repeatable, or `PMCP_AUTHORIZATION_SERVER_ISSUERS`
as a JSON array of strings), or by default the validating `--oauth-issuer`.
These settings are read only from the gateway's own environment.

Startup now refuses:

- an audience that is not a URL, without an explicit metadata URL:
  `resource-server auth mode with an audience that is not an absolute http(s) URL requires an explicit protected_resource_metadata_url (--protected-resource-metadata-url).`;
- when metadata is published, a validating or advertised issuer that is not an
  absolute http(s) URL:
  `Each authorization server issuer must be an absolute http(s) URL with no whitespace, user information, query or fragment.`;
- when metadata is published, an advertised issuer set that differs from the
  validating issuer, even by a trailing slash:
  `In resource-server auth mode the advertised authorization server issuers must equal the validating issuer exactly.`;
- an explicit metadata URL that is not an accepted auth URL, or whose path is
  empty, contains `%`, `//` or a dot segment, or is a gateway route such as
  `/mcp`. This applies in every auth mode.

A derived URL that the public auth URL rule refuses (a loopback or private
host, for example) is not published, and startup goes on with one WARNING.
Without published metadata the issuer checks are skipped.

For embedders, `create_http_app(authorization_server_metadata_url=...)` now
only logs a deprecation warning. It no longer fills `authorization_servers`,
and pmcp does not fetch it or guess an issuer from it.

**What to do.** With an opaque audience, publish the metadata at a URL you
choose:

```bash
pmcp --transport http --auth-mode resource-server --oauth-issuer https://auth.example.com --oauth-audience api://pmcp --oauth-jwks-url https://auth.example.com/.well-known/jwks.json --protected-resource-metadata-url https://pmcp.example.com/.well-known/oauth-protected-resource/mcp
```

With an issuer that is not a URL, use the issuer URL your Authorization Server
puts in the token's `iss` claim as `--oauth-issuer`. Tokens are validated
against that exact string, so it must match `iss`. Keep any
`--authorization-server-issuer` values identical to it.

In your own code, replace `authorization_server_metadata_url=...` with
`authorization_server_issuers=["https://auth.example.com"]` when you call
`create_http_app` outside resource-server mode. In resource-server mode the
validating issuer is advertised by default.

**How to verify.** The gateway keeps running and `curl -s http://127.0.0.1:3344/health`
answers. A request to `/mcp` without a token gets a `401` whose
`WWW-Authenticate` header carries `resource_metadata="…"`, and that URL serves
the metadata with your issuer in `authorization_servers`:

```bash
curl -si -X POST http://127.0.0.1:3344/mcp | grep -i '^www-authenticate'
curl -s https://pmcp.example.com/.well-known/oauth-protected-resource/mcp
```

### Resource-server tokens must carry the principal claim

**Am I affected?** You are if the gateway runs `--auth-mode resource-server`
and your Authorization Server issues any token without a `sub` claim, or with
an empty or blank one. Some client-credentials flows do. Check a token:

```bash
python3 -c 'import base64, json, sys; p = sys.argv[1].split(".")[1]; print(repr(json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))).get("sub")))' "$TOKEN"
```

`None`, `''` or only spaces means you are affected. You are also affected if
your code reads
`request.scope["pmcp.auth"]`, calls `create_http_app` with
`resource_server_issuer`, or depends on two principals sharing one HTTP session.

**What changed.** Each resource-server HTTP session now belongs to one
principal: the verified issuer plus one token claim, chosen by the new
`--principal-claim` (or `PMCP_PRINCIPAL_CLAIM`; default `sub`). The claim is
read literally, top-level only, for every token. A token whose selected claim
is absent, not a string, or empty or only whitespace gets a `401` with
`error="invalid_token"`. 3.1.0 accepted a token whose `sub` was missing, empty or
blank, and already refused one whose `sub` was not a string. A request carrying
another principal's valid token for an open session gets the same
`404 Session not found` an unknown session gets. A new token for the same issuer and principal
keeps using the session.

pmcp refuses to start if the claim name is blank, has surrounding whitespace
or a non-printable character, or names a claim that is the same for every user
(`iss`, `aud`, `azp`, `client_id`, `scope`, `scp`, `iat`, `nbf`, `exp`, `jti`,
`typ`).

For library callers, `request.scope["pmcp.auth"]` no longer has `subject`; it
has `principal_claim`, the configured claim name, never the claim's value. Its
`audience` is now the configured audience, one string, where 3.1.0 gave the
list of the token's `aud` values. `ResourceServerTokenClaims.issuer` is the
configured issuer the token was verified against. A non-string
`resource_server_issuer` now refuses to create the app, and `create_http_app`
takes a new `principal_claim` keyword.

**What to do.** If your tokens have no `sub`, choose a claim that identifies
each caller and that your Authorization Server always issues, such as `oid`:

```bash
pmcp --transport http --auth-mode resource-server --principal-claim oid --oauth-issuer https://auth.example.com --oauth-audience https://pmcp.example.com/mcp --oauth-jwks-url https://auth.example.com/.well-known/jwks.json
```

Do not choose a client or application identifier such as `appid`: it is the
same for every user of one application, so they would share one principal and
could drive each other's sessions. In code that reads `request.scope["pmcp.auth"]`,
read `principal_claim` instead of `subject`, and treat `audience` as a string.

**How to verify.** Send a request with a token. A token without the claim
gets `401` with `error="invalid_token"`; a token that carries it passes
authentication. A `403` (a required scope is missing) or `503` (the JWKS could not
be fetched) does not tell you either way:

```bash
curl -si -X POST http://127.0.0.1:3344/mcp -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc": "2.0", "id": 1, "method": "ping"}' | head -n 1
```

### Downstream servers must use a supported protocol version and return supported results

**Am I affected?** You are if a downstream server negotiates a protocol
version other than `2025-11-25`, `2025-06-18`, `2025-03-26` or `2024-11-05`:
an older draft such as `2024-10-07`, a malformed value, or a newer one such as
`2026-07-28`. You are also affected if a server returns results that need a
follow-up interaction (`input_required`, `upload_required`, `requestState`,
`inputRequests`), an unknown `resultType`, a result tagged `resultType: "task"`, or
a task answer from a server that does not declare task support.

**What changed.** pmcp now sends its installed package identity at
initialization and refuses every version outside those four. The server does
not connect, and the error is `UnsupportedProtocolVersion: downstream protocol is unsupported`.
pmcp does not retry it, even through `gateway.connect_server`. 3.1.0 accepted
any string. In 4.0.x a server that omits the version falls back to the requested
one; after 4.0.1 it [does not connect](#answers-that-clients-may-depend-on) either.

A tool, resource or prompt result of an unsupported type now fails with
`UnsupportedResult` and one of `interaction_required`, `unknown_result_type`,
`unsupported_task` or `unsupported_protocol`, before pmcp converts it. The
request is not sent again. Supported legacy task tools keep working.

**What to do.** Upgrade the server to a release that speaks one of the four
versions, or ask its maintainer to. To find which servers are affected, probe
each one:

```bash
pmcp doctor --probe <server>
```

In the JSON report, `legacy_versions` holds the version the server chose, if pmcp
accepts it. An empty list does not prove that the server is unusable: the probe
has 3 seconds in all, and a server that sends no version shows an empty list too.
Repeat it with `--timeout 30`, and look for `UnsupportedProtocolVersion` in
`pmcp status --probe`.

**How to verify.** `pmcp status --probe` shows the server connected, and
`pmcp doctor --probe <server>` lists a version in `legacy_versions`. `reason` is
usually `unsupported` even then: the probe also tries the newer `2026-07-28`
protocol, and `reason` names the first attempt that failed.

### Resource reads are routed by origin and bounded

**Am I affected?** You are if a client reads downstream resources with
`resources/read`, and:

- two or more downstream servers list the same URI (for example two
  filesystem servers that both list `file:///README.md`); or
- a resource's text is larger than the policy's `limits.max_output_bytes`
  (50000 bytes unless you set it); or
- a response holds more than 64 content items, more than 8 MiB of base64 text
  or more than 6 MiB of decoded bytes; or
- your client or monitoring matches the text of a resource refusal.

**What changed.**

- A bare URI that more than one server lists is refused with
  `Resource read refused: ambiguous_uri`. 3.1.0 answered with whichever
  server came first. `resources/list` now gives such a URI in server-qualified
  form, `pmcp://resource/<server>/<uri>`, where each segment is the unpadded
  base64url encoding of the UTF-8 text. A URI only one server lists reads as
  before, under the same URI.
- A qualified URI can read any URI at any known online server, including one
  the server does not list, if the `servers` and `resources` policies allow it.
  Being absent from `resources/list` does not protect a resource. After 4.0.1,
  a `resources` deny pattern closes such reads: see
  [below](#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources).
- Resource text is capped at `limits.max_output_bytes`, like tool output, with
  the same `[... OUTPUT TRUNCATED: …]` marker. The policy's
  `redaction.patterns` now apply to resource text too. The built-in tool-output
  redaction rules do not.
- `resources/read` now forwards binary (`blob`) contents byte-identical, where
  3.1.0 dropped them. A response over 64 items, 8 MiB of base64 or 6 MiB of
  decoded bytes is refused with `blob_limit`. A blob that is not canonical
  padded base64 is refused with `invalid_blob`. A blob holding a registered
  secret value is refused with `secret_match`. One that pmcp cannot finish checking
  for secrets is refused with `scan_limit` or `scan_incomplete`. These limits
  are constants, not
  settings.
- The refusal texts changed. A policy refusal is now `Resource blocked by policy`,
  without the URI that 3.1.0 appended. A read for a server that is not online is
  `Resource read refused: not_connected`; 3.1.0 raised an error naming the
  server. `Unknown resource: <uri>` still repeats the URI the caller sent.

**What to do.** Read a colliding URI by the qualified URI that `resources/list`
gives. To build one by hand:

```bash
python3 -c 'import base64, sys; e = lambda s: base64.urlsafe_b64encode(s.encode()).decode().rstrip("="); print("pmcp://resource/" + e(sys.argv[1]) + "/" + e(sys.argv[2]))' <server> file:///README.md
```

If you serve larger text resources, raise the limit in
`~/.claude/gateway-policy.yaml`. The same limit applies to tool output:

<!-- snippet: policy -->
```yaml
limits:
  max_output_bytes: 200000
```

Match the new refusal texts, or better, the reason codes after
`Resource read refused: `.

**How to verify.** Reading the qualified URI returns the content of the server
you named. Each returned item's `uri` is the one `resources/list` gives for that
server. A large text resource ends in the truncation marker only above your
limit.

### HTTP `--request-timeout` no longer ends a started request

**Am I affected?** You are if you serve HTTP and rely on `--request-timeout`
(or `PMCP_REQUEST_TIMEOUT`, default 60 seconds) to end long requests, for
example to bound how long a client or proxy connection stays open.

**What changed.** On the HTTP transport `--request-timeout` is now a control
timeout. It bounds reading the request body, then the wait for the request to
start being served, and answers `504` when that wait runs out. It no longer
ends a request that has started. A started request other than
`subscriptions/listen` is capped instead at the larger of
`PMCP_REQUEST_CEILING_MS` (milliseconds, default 600000) and
`--request-timeout`. With the defaults a connection can be held for up to 60
seconds of body read and then 615 seconds. When the cap fires, pmcp cancels the
work, tells the downstream server to stop, and answers JSON-RPC `-32001`:
`Request exceeded its HTTP time limit of … seconds`. A `gateway.invoke`
over HTTP now lasts as long as the downstream stays within `options.timeout_ms`
of inactivity and the ceiling, as it does over stdio. stdio is unchanged.

**What to do.** Nothing, if longer requests are welcome: a `tools/call` that
3.1.0 cut off at 60 seconds now completes. For a tighter bound, lower the
ceiling in the gateway's environment. It is never lower than
`--request-timeout`:

```bash
systemctl --user edit pmcp    # add: Environment=PMCP_REQUEST_CEILING_MS=120000
systemctl --user restart pmcp
```

**How to verify.** `systemctl --user show pmcp -p Environment` lists the
value. A `gateway.invoke` that runs past it usually fails with the tool timeout
`E303`; any other request gets JSON-RPC `-32001` naming both settings.

### The `servers` policy also covers prompts and resources, and `pmcp:` URIs are reserved

**Am I affected?** You are if your policy's `servers.denylist` or
`servers.allowlist` excludes a server whose prompts or resources a client
uses, or a downstream server lists resources whose URIs use the `pmcp:`
scheme.

**What changed.**

- `prompts/list` no longer lists the prompts of a server the `servers` lists
  deny, and `prompts/get` answers `Prompt blocked by policy: <name>` for them.
  An opted-in modern server answers `access_denied` instead.
- `resources/list` omits, and `resources/read` refuses, the resources of a
  denied server, even when the `resources` policy alone would allow them. The
  gateway's own guidance resource is not affected by the `servers` lists.
- A bare URI that only hidden servers list answers `Unknown resource: <uri>`,
  like a URI nobody lists.
- Any `resources/read` URI in the `pmcp:` scheme, in any letter case, is
  refused with `invalid_uri`, except the gateway's own
  `pmcp://guidance/code-execution` and a canonical `pmcp://resource/...` URI.
  A downstream resource whose own URI uses that scheme is listed, and read,
  only in qualified form.
- `resources` allow and deny patterns match `server::uri` exactly as the read
  spells it. Now that a qualified URI can name an unlisted resource, a deny
  pattern for one spelling does not stop another spelling the server treats
  as the same resource, and a `*` in an allow pattern also matches `..`. After
  4.0.1, a deny pattern stops the unlisted spellings too: see
  [below](#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources).

**What to do.** Remove a server from `servers.denylist` (or add it to
`servers.allowlist`) if its prompts or resources should stay visible. Where a
resource must stay unreadable, deny its server or allowlist exact IDs without
a wildcard:

<!-- snippet: policy -->
```yaml
servers:
  denylist:
    - legacy-files
resources:
  allowlist:
    - "docs::file:///srv/docs/index.md"
```

Read a downstream `pmcp:` resource by the qualified URI `resources/list` gives.

**How to verify.** `prompts/list` and `resources/list` show exactly the servers
you allow. The gateway's log names each policy file it loaded:
`grep 'Loaded policy from' ~/.pmcp/logs/gateway.log`.

### `pmcp doctor` refuses `--config` and `--policy` without `--probe`

**Am I affected?** You are if a script runs `pmcp -c FILE doctor` or
`pmcp --policy FILE doctor`, with the flag before `doctor`. 3.1.0's plain
doctor ignored it, and `pmcp -c FILE doctor --resolve` used the file;
both now exit 2. (3.1.0 already rejected these flags after `doctor`.)

**What changed.** These flags now apply only to `pmcp doctor --probe <server>`.
Without `--probe`, pmcp exits 2 with
`doctor --config and --policy require --probe`.

**What to do.** Drop the flags from a plain `pmcp doctor`, or use them with a
probe:

```bash
pmcp doctor
pmcp doctor --probe <server> --config ~/.mcp.json
```

**How to verify.** The script's `pmcp doctor` exits 0, or with the status of
the checks it reports.

### First-party Skills need the 4.0.0 manifest pin

**Am I affected?** Only if you set `PMCP_SKILLS_FIRST_PARTY=1`. First-party
Skills are new since 3.1.0 and off by default, so a 3.1.0 setup is not
affected unless you enabled them from a pre-release build.

**What changed.** `PMCP_SKILLS_FIRST_PARTY_SHA256` must be the SHA-256 of the
installed `pmcp/skills/builtin/manifest.json`. The manifest carries the package
version, so every upgrade changes the pin. A pin that does not match lists no
Skills, and `skills/get` and reads of `skill://pmcp/...` files answer
`approval_changed`. For 4.0.0 the pin was
`3b4d82380a7eb733c707c21921ce564d95c5bfa208e0f86d69baba0dd9d91093`; each later
release
has its own, so print it for the version you install.

**What to do.** Review the packaged Skills, then print the pin with the Python
environment pmcp is installed in and export it in the gateway's own environment:

```bash
"$(uv tool dir)/pmcp/bin/python" -m pmcp.skills.upstream    # a uv tool install
python3 -m pmcp.skills.upstream                              # a pip install
systemctl --user edit pmcp    # Environment=PMCP_SKILLS_FIRST_PARTY_SHA256=<printed value>
systemctl --user restart pmcp
```

**How to verify.** On the modern streamable HTTP route, `skills/list` lists the
packaged `gateway-health` skill. An empty list usually means that the pin does not
match the installed version.

## Other things you may notice

- **`pmcp config status` honours the global `-c`/`--config`, and `pmcp status`
  honours `-c`/`--config` and `--policy` on either side of the subcommand.**
  3.1.0's `config status` ignored the global `-c` file, and `status` dropped flags
  given before the subcommand.
- **Remote servers and large SSE events.** The new
  `PMCP_MAX_SSE_EVENT_SIZE_BYTES` (default 1048576) bounds one SSE event from an
  `http` or `streamable-http` server. It is enforced only with MCP SDK 2.3.0 or
  later; there, an oversized event fails every request waiting on that server and
  closes the connection, and the next request opens a new one. Raise it to accept
  events larger than 1 MiB from such a server (large tool results or blobs). It
  does not change the limit for `sse` or `remote` servers. An empty value, `0` or
  `unlimited` makes every remote server fail to connect.
- **Tool discovery reports provenance.** `gateway.describe` returns
  `risk_hint`, as search does. Export `PMCP_STRICT_TOOL_HINTS=1` to floor
  unverified LOW hints to MEDIUM. The default is unchanged.
- **`pmcp doctor --probe <server>`** is new: a JSON report of the protocol
  versions one server offers, without touching the running gateway.
- **The modern downstream adapter** (a `modern` block on one streamable HTTP
  entry in your own config) is off by default. Nothing changes until you add
  one.

## Unreleased (after 4.0.1)

These changes are on `main` and in no release yet. They apply from every
earlier version, with one exception: the `resources` deny pattern can only
break something for a 4.0.x user, because qualified reads are new in 4.0.

| If you… | Read |
|---|---|
| use a server from pmcp's catalog that can send, spend, delete or control your computer, such as `playwright`, `github`, `git`, `slack` or `postgres` | [off until you allow them](#some-catalog-servers-are-off-until-you-allow-them) |
| run pmcp over HTTP without a login, and reach it by another address than `localhost` or `127.0.0.1` | [HTTP without a login](#an-http-gateway-without-a-login-serves-only-this-computer) |
| have a policy file, `~/.claude/gateway-policy.yaml` or `.json` | [policy file](#a-policy-file-pmcp-cannot-read-stops-the-start) |
| give the gateway its login token with `--auth-token`, `--auth-token-file` or `PMCP_AUTH_TOKEN` | [empty login token](#an-empty-login-token-stops-the-start-over-http) |
| set `PMCP_TRANSPORT` or `PMCP_AUTHORIZATION_SERVER_ISSUERS` | [transport and issuer list](#an-unknown-transport-or-an-empty-issuer-list-stops-the-start) |
| use a server without the key pmcp's manifest asks for | [required keys](#a-tool-call-does-not-start-a-server-without-its-required-key) |
| use `sentry`, `linear`, `todoist`, `excel` or `okta` from pmcp's catalog, or name their packages in a policy | [catalog entries](#the-sentry-linear-todoist-excel-and-okta-catalog-entries-changed) |
| have used `wordpress` from the catalog | [`wordpress`](#the-wordpress-catalog-entry-is-removed) |
| use another hosted server, `stripe`, `notion` or `salesforce` from the catalog, or have a key for one, also in a project's `.env` | [hosted servers](#hosted-catalog-servers-use-another-address-header-or-key) |
| use `neon`, `storybook`, `paypal`, `azure` or `twilio` from the catalog, name their packages in a policy, or have a server of that name in an MCP config | [five more entries](#the-neon-storybook-paypal-azure-and-twilio-catalog-entries-changed) |
| use `supabase`, `google-maps`, `datadog`, `circleci`, `langfuse`, `airtable`, `jina`, `brave-search`, `coinmarketcap` or `cloudinary` from the catalog, or have a server of that name in an MCP config | [ten entries](#ten-catalog-servers-now-use-the-vendors-own-server) |
| have a self-hosted CircleCI or Langfuse, a Datadog site other than US1, or a Cloudinary account outside the US region | [ten entries](#ten-catalog-servers-now-use-the-vendors-own-server) |
| have a Firebase or Netlify login or a connected phone on the computer that runs pmcp, or do not want agents to start servers that are new in the catalog | [new servers](#agents-can-start-11-new-catalog-servers) |
| have a server of your own named `aws-mcp`, `firebase`, `netlify`, `serena` or like another new catalog server | [new servers](#agents-can-start-11-new-catalog-servers) |
| have one of these keys in pmcp's store, in the environment, in `~/.env` or in a project's `.env` or `.env.pmcp`, also for your own app: `BUILDKITE_API_TOKEN`, `DIGITALOCEAN_API_TOKEN`, `MONDAY_TOKEN`, `MOTHERDUCK_TOKEN` or `RESEND_API_KEY`, or have a server of your own named `buildkite`, `digitalocean`, `intercom`, `monday-com`, `motherduck`, `posthog`, `resend-email` or `semgrep` | [new servers with a key](#eight-new-catalog-servers-start-once-their-key-is-there) |
| use `exa` from the catalog, or have a server of that name in an MCP config | [`exa`](#exa-no-longer-offers-its-paid-agent) |
| use `browser-use` from the catalog, or have a server of that name in an MCP config | [`browser-use`](#browser-use-needs-no-key) |
| have a self-hosted GitHub, Sentry or GitLab | [hosted servers](#hosted-catalog-servers-use-another-address-header-or-key) |
| have an entry with a hosted server's name in an MCP config | [entries pmcp cannot use](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting) and [the catalog's URL](#the-key-from-your-store-is-added-to-an-entry-with-only-the-catalogs-url) |
| have entries with `"type": "stdio"` in an MCP config | [`stdio` entries](#entries-with-type-stdio-load) |
| use `square` or `line` from the catalog, or have a server of that name in an MCP config or manifest overlay | [`square` and `line`](#the-square-and-line-catalog-servers-get-their-key) |
| have a `packages.denylist`, or a version in either package list | [package lists](#package-lists-in-the-policy-apply-to-every-start), [`uvx`](#the-packages-denylist-also-covers-uvx) |
| let agents register servers from the MCP Registry | [npm only](#only-npm-packages-can-be-registered) |
| use a server that an agent registered, and it needs a key | [keys of registered servers](#a-server-an-agent-registered-gets-only-keys-stored-for-its-package) |
| let agents search the MCP Registry with `gateway.search_registry` | [search words are sent](#gatewaysearch_registry-sends-its-search-words-to-the-registry) |
| set a JWKS, metadata or other auth URL | [auth URLs](#auth-urls-with-port-0-or-a-loopback-name-are-refused) |
| have a `resources` deny pattern (4.0.x only) | [deny patterns](#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources) |
| use a host or script that adds arguments of its own | [undeclared arguments](#gateway-tools-refuse-arguments-they-do-not-declare) |
| have a `gateway_tools` denylist | [`gateway_` entries](#gateway_tools-denylist-entries-that-start-with-gateway_-take-effect) |
| set `max_output_chars` | [output limit](#max_output_chars-cannot-raise-the-output-limit) |
| copied a file from `examples/` or `config/`, or `.env.example` | [example files](#copied-example-files-may-need-a-new-copy) |
| run `pmcp` commands from scripts | [commands](#commands-that-scripts-may-depend-on) |
| use a server of your own that may not follow the MCP specification in its answer to `initialize` | [answers](#answers-that-clients-may-depend-on) |
| read gateway answers, error codes, logs or audit records in code | [answers](#answers-that-clients-may-depend-on) |
| embed pmcp in your own program | [embedding](#code-that-embeds-pmcp) |
| use a host that refuses names with a dot | [names without dots](#optional-tool-names-without-dots) |

### Some catalog servers are off until you allow them

**Am I affected?** You are if you use a server from pmcp's catalog that can send something in
your name, spend money, change or delete your data, or reach widely into your computer. There
are 88, among them `playwright`, `puppeteer`, `github`, `gitlab`, `git`, `filesystem`, `slack`,
`notion`, `jira`, `postgres`, `sqlite` and `stripe`. It does not matter that you already use it.

**What changed.** Up to 4.0.1 an agent could start every catalog server without asking you. Now
these 88 stay off until you allow each one once. That holds for every start: a tool call,
`gateway.provision`, `gateway.connect_server`, `autoStart`, `gateway.refresh` and an automatic
reconnect. These do not allow a server: `autoStart`, a `servers.allowlist` or
`packages.allowlist` in your policy, a key that pmcp finds, and an overlay that only sets a
variable or a version.

These stay on without this:

- a server with settings of its own in your user MCP config or `-c` file, or with a whole entry
  in your manifest overlay. An empty entry (`{}`) does not count.
- a server that a project file defines, if you approved the file with `pmcp trust approve`.
- the other catalog servers, such as `context7`.

A `packages.allowlist` also no longer lets an agent start a package that it registered itself if
it is a package that pmcp's catalog lists for one of the 88. Allow the server, or approve the
exact version with `pmcp trust approve-package`. A version you approved that way before stays
allowed; `pmcp trust list-packages` shows them. For 12 of the 88, which are hosted, the catalog
lists no package, so for a package of the same vendor your allowlist decides as before: `linear`,
`vercel`, `github-remote`, `atlassian-rovo`, `hugging-face`, `gitlab-duo`, `databricks`,
`digitalocean`, `resend-email`, `monday-com`, `intercom` and `motherduck`.

**What to do.** Run this as the account that runs pmcp, in your project's folder:

```bash
pmcp trust list-servers
```

It shows the servers that you seem to use and that are off, what each can do, and one finished
command. Take out the names you do not use, and run it:

```bash
pmcp trust approve-server github playwright
```

- **Before the upgrade:** 4.0.1 does not have these commands, and ignores the file they write. So
  you can run them from the new version while 4.0.1 still runs; put its number for `NEW`:
  `uvx pmcp@NEW trust list-servers`, then `uvx pmcp@NEW trust approve-server github playwright`.
  Your servers then keep working through the upgrade.
- **After it:** an approval counts at once, for every version of the server and every client of a
  gateway that runs under your account. A server in `autoStart` that was skipped starts at its
  first use, or at the next `gateway.refresh`. The gateway's log and `pmcp doctor` show the same
  command.
- **In a container or in CI:** run `pmcp trust approve-server` during setup, with the user and the
  `HOME` the gateway has, or mount `~/.config/pmcp`.
- **A service with another account or `HOME`:** give the command the same, for example
  `sudo -u pmcp -H pmcp trust list-servers`, or `HOME=/srv/pmcp pmcp trust list-servers`. A key
  that only the service's own settings hold is not found there.

**What the list cannot know.** It looks at the servers that `gateway.provision` installed, at
`autoStart`, and at the keys in pmcp's store, `~/.env` and the environment. A server that needs no
key and that only tool calls started, such as `git`, is not in it: its next use answers with the
command. A server whose key is only in the project's `.env` or `.env.pmcp` is shown, but not in the
command, because the key may be for the project's own app. The same holds for a key that could also
be for something else: `POSTGRES_URL`, `GITLAB_TOKEN`, which GitLab's own tool reads too, or
`GITHUB_PERSONAL_ACCESS_TOKEN`, which both `github` and `github-remote` read. For a server that
4.0.1 did not have, such as `resend-email`, only a key in pmcp's store puts it in the command. A
server whose key has a new name in this version, such as `todoist` or `circleci`, is found only once
you stored the key under it. `--all` lists every server that is off.

**What you approved earlier still counts.** The list also shows the project files and the packages
you approved before that let such a server start, each with the command that withdraws it.

**Before you allow a server** that can write files or run scripts, such as `filesystem`,
`playwright` or `serena`: it could also write the file with your approvals, and so allow the
others.

**How to verify.** `pmcp trust list-servers` shows the servers you allowed under `On:`, and no
server that you use above it. For one that is off, `gateway.connect_server` answers
`refusal_reason: "server_not_allowed"` with the command.

**To turn a server off again,** run `pmcp trust revoke-server NAME`, then call `gateway.refresh` or
restart pmcp.

**If you go back to 4.0.1,** every catalog server can start there again. Add those you do not want
to `servers.denylist` before you restart. Your approvals stay for the next upgrade.

### An HTTP gateway without a login serves only this computer

**Am I affected?** You are if pmcp runs with `--transport http`, you set no login
(`PMCP_AUTH_TOKEN`, `--auth-token-file` or `--auth-mode`), and a client reaches it by
another address than `localhost`, `127.0.0.1` or `[::1]`. Look at the `url` in each
client's configuration. Affected are, for example:

- a LAN address or a host name: `http://192.168.1.5:3344/mcp`, also the address of a
  WSL or virtual machine;
- `http://0.0.0.0:3344/mcp`;
- a container name or `host.docker.internal`;
- a proxy or tunnel with a public name that passes this name on, as Caddy does.

You are not affected with stdio, with a login, or when the client's URL has
`localhost` or `127.0.0.1`, also when Docker or WSL forwards that port.

**What changed.** 4.0.1 served such requests. Now they get `403`, and the answer says
what to do. Without a login pmcp cannot tell who sends a request, so it serves only
those addressed to this computer. `/health` and `/metrics` still answer at every
address.

**What to do before you install.** 4.0.1 accepts each of these, so you can change it now:

- **The client is on the same computer:** use `http://127.0.0.1:3344/mcp` as its URL.
- **It is not:** set a login. Give the gateway a long random token, and let each client
  send it as the header `Authorization: Bearer <token>`:

  ```bash
  PMCP_AUTH_TOKEN=replace-with-secret-token pmcp --transport http --host 192.168.1.5
  ```

- **You cannot set a login:** list each address that clients use. This is not a login:
  anyone who can reach the port can use the gateway, so limit who can.

  ```bash
  pmcp --transport http --host 192.168.1.5 --allowed-origin http://192.168.1.5:3344
  ```

  Repeat the option for more addresses, or put them in `PMCP_ALLOWED_ORIGINS`, separated
  by commas. Behind a proxy, list the public address, such as `https://pmcp.example.com`.
  Write `http://` or `https://` before the name: an entry without it allows nothing.

A gateway that listens on another address than this computer's own, such as
`--host 0.0.0.0`, and has no login now also logs one warning at the start.

**How to verify.** Ask the gateway at the address your client uses:
`curl -s -X POST http://192.168.1.5:3344/mcp`. The answer does not start with `Forbidden`.

### A policy file pmcp cannot read stops the start

**Am I affected?** You are if `~/.claude/gateway-policy.yaml` or
`~/.claude/gateway-policy.json` is there but is not valid YAML or JSON, or your user
cannot read it. With 4.0.1 the gateway's log then has a WARNING `Could not parse policy
file`. These count too:

- an empty `.json` file;
- an entry of `redaction.patterns` that is not a valid regular expression: 4.0.1 logs a
  WARNING `Invalid redaction pattern`;
- a link that leads nowhere: the file itself, or a folder above it such as `~/.claude`.
  4.0.1 logs nothing about it.

If you have no such file and no such link, you are not affected.

**What changed.** 4.0.1 went on without a policy, so nothing in the file was in force; of
an invalid `redaction.patterns` list it skipped the invalid entries. Now pmcp does not
start. It prints `Could not load policy file` or `Invalid policy file`, the file, the
reason, and the line or the entry's place. The commands `status`, `refresh`, `update`, `auth` and `doctor --probe` stop
in the same way. A file named with `--policy` or `PMCP_POLICY` did this before, except
for an invalid `redaction.patterns` entry. A missing default file still means no policy.

A project's `.mcp-gateway-policy.yaml` or `.json` works as in 4.0.1: one that does not
parse only logs a warning, and one that you approved and that parses, but is not a valid
policy, stops the start. An invalid `redaction.patterns` entry in it only logs a warning.

**What a service shows.** A systemd service with `Restart=on-failure` starts again and
again. Mostly systemd soon gives up and shows it as `failed`; on a slow computer it can go
on. The reason is in `journalctl --user -u pmcp` and in `~/.pmcp/logs/gateway.log`, in a
line that starts with `Fatal error:`. To end the restarts, run `systemctl --user stop pmcp`. Correct the
file, then run `systemctl --user reset-failed pmcp` and `systemctl --user start pmcp`.

**What to do before you install.** See which file you have:

```bash
ls -lL ~/.claude/gateway-policy.*
```

Check it with the version you have. Most people have only one of the two files: run only
the command for that one, because the other stops with an error about a missing file. If you
have both, pmcp uses the `.yaml` file.

```bash
pmcp status --policy ~/.claude/gateway-policy.yaml    # if you have the .yaml file
pmcp status --policy ~/.claude/gateway-policy.json    # if you have the .json file
```

`pmcp status` stops at the first mistake and names the line. For an invalid
`redaction.patterns` entry it goes on, but prints the WARNING above. Correct the line, and
read the rules: they take effect with the next start, also in 4.0.1. If you want no
policy, move the file away. If your user cannot read it, correct its owner or mode, for
example with `chmod 600`. If `ls` says that `~/.claude` or the file is missing although
you made it, look at the link: restore its target, or remove the link.

On Windows, or with a JSON file that starts with a byte order mark, 4.0.1 could not read
some correct files. They load now, so their rules take effect.

**How to verify.** The gateway starts, and `pmcp doctor` prints a `policy` line with
`Policy in effect` and your file.

### An empty login token stops the start over HTTP

**Am I affected?** You are if pmcp runs with `--transport http` and one of these holds:

- it gets `--auth-token` with an empty value, for example from a variable that is not set;
- the file that `--auth-token-file` names is empty, or has only white space in it;
- `PMCP_AUTH_TOKEN` has only white space in it.

Check the file with your own path. This prints one word, not the token:

```bash
grep -q '[^[:space:]]' /path/to/token-file && echo filled || echo empty
```

An exactly empty `PMCP_AUTH_TOKEN`, as Compose passes for `${PMCP_AUTH_TOKEN:-}` when you have
not set it, does not stop the start.

**What changed.** 4.0.1 started with such a token. Now pmcp exits 1 and names the option or the
variable. An empty `PMCP_AUTH_TOKEN` still means that the gateway has no login, so it serves
[only this computer](#an-http-gateway-without-a-login-serves-only-this-computer). New is one warning
in the log at each start, unless you use `-q` or `-l error`. It also says if the empty variable hides
a value that you have in `~/.env` or in `~/.config/pmcp/pmcp.env`. A gateway over stdio does not use the token, and nothing changes
for it.

**What to do.** Give a real token, or leave the option or variable out if you want no login.
With `--auth-mode resource-server`, which does not use the token, leave it out: your login stays.
4.0.1 accepts both, so do it before the upgrade:

```bash
(umask 077; openssl rand -hex 32 > ~/.pmcp-token)
chmod 600 ~/.pmcp-token
pmcp --transport http --auth-token-file ~/.pmcp-token
```

If a service already starts again and again, end the restarts
[as for a broken policy file](#a-policy-file-pmcp-cannot-read-stops-the-start).

**How to verify.** The gateway starts, and since that start `gateway.log` has no new line that
says the token is empty or has only white space in it.

### An unknown transport or an empty issuer list stops the start

**Am I affected?** You are if the gateway's environment sets `PMCP_TRANSPORT` to anything
but `stdio` or `http`, such as `HTTP` or `sse`, or, for a gateway over HTTP, sets
`PMCP_AUTHORIZATION_SERVER_ISSUERS` to an empty value. The list `[]` is not an empty value.
Look in the service and in your own files, and add the files that the service's
`EnvironmentFile=` lines name to the second command:

```bash
systemctl --user cat pmcp | grep -E 'PMCP_TRANSPORT|PMCP_AUTHORIZATION_SERVER_ISSUERS'
grep -nE 'PMCP_(TRANSPORT|AUTHORIZATION_SERVER_ISSUERS) *=' ~/.env ~/.config/pmcp/pmcp.env 2>/dev/null
```

**What changed.** 4.0.1 served stdio for an unknown transport, so nothing listened on the
port, and took an empty issuer value as not set. Now pmcp exits 1 and names the variable.
An empty `PMCP_TRANSPORT` still counts as not set, and a gateway over stdio does not read
the issuer list.

**What to do.** Correct the line, or remove it to use the default. 4.0.1 accepts both:

```ini
[Service]
Environment=PMCP_TRANSPORT=http
```

If a service already starts again and again, end the restarts
[as for a broken policy file](#a-policy-file-pmcp-cannot-read-stops-the-start).

**How to verify.** The gateway starts, and since that start `gateway.log` has no new line that
names one of the two variables. Lines of earlier starts stay in the log.

### Where pmcp finds a key

An agent can start a catalog server without asking you once pmcp finds the server's key, unless it is
one that is [off until you allow it](#some-catalog-servers-are-off-until-you-allow-them). pmcp takes
the key from the first of these that has the variable:

1. the environment the gateway is started from, and `~/.env` if pmcp is installed in your home
   directory;
2. pmcp's own store, `~/.config/pmcp/pmcp.env`, which `pmcp secrets set NAME --scope user` writes;
3. the `.env` and then the `.env.pmcp` file of the project the gateway serves.

So a key counts even if you never gave it to pmcp. **A common case is a project that already uses
the vendor's API,** such as a web app with `RESEND_API_KEY` or `STRIPE_SECRET_KEY` in its `.env`:
in that project, `resend-email` and `stripe` use the app's key once you allow them. 4.0.1 looks in
the same places. Where a section below speaks of a key that you have or stored, it means all of
them. To keep a server from starting, deny its name in `~/.claude/gateway-policy.yaml`. To limit
what it can do instead, give pmcp a key with fewer rights in its own store, which comes before the
project's files, but not before the environment or `~/.env`. The server can still start with that key.

### A tool call does not start a server without its required key

**Am I affected?** You are if a client uses a server that pmcp's manifest gives
a required key, and you have not stored that key because the server works for
you without it. A server in your MCP config that only shares its name with one
in the manifest is not affected: it runs another command, other arguments or
another URL, or has an `env` value or header of its own.

**What changed.** Up to 4.0.1 the first tool call started the server without
the key, or with one you had deleted. Now `gateway.invoke` and
`gateway.describe` look the key up first, and nothing starts if:

- the key is missing (`missing_auth`);
- the credential store cannot be read (`credential_unavailable`); or
- the manifest names other keys than when the server was loaded
  (`credential_unavailable`; run `gateway.refresh`).

`gateway.provision` follows the same rules for a server that is already
registered. If its config entry is gone, it no longer installs the manifest's
server of that name instead.

**What to do.** Store the key with `pmcp secrets set NAME --scope user`. If the
server works without it, say so in `~/.pmcp/manifest.yaml` and run
`gateway.refresh`. The refusal's `next_step` gives the form for your server:

- your MCP config gives its `command` or `url`:
  `servers: {<name>: {requires_api_key: false}}`;
- it comes from pmcp's manifest only: the same entry, with the server's
  `command` and `args` (or `url`) repeated, because the entry replaces the whole
  manifest entry;
- it is a self-hosted server that needs no key, such as `firecrawl`: set its
  address instead:

  <!-- snippet: manifest-overlay -->
  ```yaml
  server_env:
    firecrawl:
      FIRECRAWL_API_URL: "http://localhost:3002"
  ```

**How to verify.** Call one of the server's tools with `gateway.invoke`. The
answer does not say `missing_auth`.

### The `sentry`, `linear`, `todoist`, `excel` and `okta` catalog entries changed

**Am I affected?** You are if you use one of these servers from pmcp's catalog
(its manifest), or if a policy names one of their packages. A server you define
yourself, in your MCP config or as a whole entry in `~/.pmcp/manifest.yaml`,
keeps its command. A `linear` entry without a `command` or `url`
[no longer starts](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting).

**What changed.**

| Server | Up to 4.0.1 | After 4.0.1 | Key |
|---|---|---|---|
| `sentry` | `@modelcontextprotocol/server-sentry` | `@sentry/mcp-server`, needs Node.js 22.15 or later | `SENTRY_AUTH_TOKEN`, as before |
| `linear` | `@modelcontextprotocol/server-linear` | Linear's hosted server, `https://mcp.linear.app/mcp` | `LINEAR_API_KEY`, as before |
| `todoist` | `mcp-server-todoist` | `@todoist/mcp`, needs Node.js 24 or later | `TODOIST_API_KEY`, was `TODOIST_API_TOKEN` |
| `excel` | `@haris-musa/excel-mcp-server` | `excel-mcp-server` from PyPI, needs `uvx` | none |
| `okta` | `okta-mcp-server` from npm | removed | |

**What to do before you install.**

- `todoist`: store the token under its new name too, with
  `pmcp secrets set TODOIST_API_KEY --scope user`. Otherwise a tool call answers
  `missing_auth`.
- `linear`: if the store holds `LINEAR_API_KEY` as an `op://` reference, store the
  key itself. pmcp does not resolve references for a remote server.
- `sentry`, self-hosted: set `SENTRY_HOST`, or the package uses sentry.io.
- `excel`: set `EXCEL_FILES_PATH` to the folders it may use, separated by `:` (`;`
  on Windows). Without it, the server opens any Excel file you can.
- Set these two in `~/.pmcp/manifest.yaml`:

  <!-- snippet: manifest-overlay -->
  ```yaml
  server_env:
    sentry:
      SENTRY_HOST: "sentry.example.com"
    excel:
      EXCEL_FILES_PATH: "/home/me/reports:/home/me/budgets"
  ```

  You can also export them in the environment pmcp starts from, or set them in the
  `env` of the server's entry in your MCP config. They do not reach the server from
  pmcp's secret store, `~/.env` or a project's `.env` files. Do not put them in the
  secret store: a name in there is held back even when it is also exported.
- **Policy:** if your policy denies one of the old packages, add its new name from
  the table to `packages.denylist`. A pattern such as `@modelcontextprotocol/*` no
  longer covers `sentry` or `linear`. `linear` runs no package now, so deny it by
  server. Copy only the lines for servers you want to deny:

  <!-- snippet: policy -->
  ```yaml
  servers:
    denylist: ["linear"]
  packages:
    denylist: ["@sentry/mcp-server", "@todoist/mcp", "excel-mcp-server"]
  ```

  The new servers can have other tool names. Check the `tools` patterns that name
  one of these servers.
- **Version pins:** remove a `server_version` for these servers from your overlay. The
  one for `sentry` would pin the new package; pmcp ignores the others with a
  warning.
- **Your own entry named `todoist` or `okta`** in an MCP config: pmcp passes it the
  key the catalog names. That is now `TODOIST_API_KEY` for `todoist` and nothing for
  `okta`. If it needs the old variable, set it in that entry's own `env`.

**`okta`.** The package it ran is not published by Okta. If you used it, revoke the
`OKTA_API_TOKEN` you gave it, delete the token where you stored it, and take `okta`
out of `autoStart`. To use Okta's own server, add it to your MCP config after the
upgrade: `command` is `uvx`, `args` is `["okta-mcp-server"]`, and the `env` values are in
[Okta's instructions](https://github.com/okta/okta-mcp-server). If `gateway.provision`
had set the old one up, the log says at each start that the catalog no longer has it.

**How to verify.** `gateway.connect_server` for the server answers `ok: true`.

### The `wordpress` catalog entry is removed

**Am I affected?** You are if you or an agent used `wordpress` from pmcp's catalog (its
manifest), in any version. Up to 4.0.1 an agent could start it without any setup, by calling one
of its tools. You are too if it is in `autoStart`, if `gateway.provision` set it up, or if an MCP
config file has an entry of that name.

**What changed.** The entry ran the community package `wordpress-mcp-server`. That package does
not read `WORDPRESS_SITE_URL`, `WORDPRESS_USERNAME` or `WORDPRESS_PASSWORD`, so it never worked
on your site. pmcp no longer offers it.

**What to do now, in any version.**

- Remove every entry of your own that runs `wordpress-mcp-server`, under any name, from your MCP
  config files and from other MCP clients.
- If you have an entry named `wordpress` that runs another server, give it another name first,
  because the next step stops it too. Up to 4.0.1 pmcp passed `WORDPRESS_SITE_URL` from its store
  to an entry of that name. It does not do so for another name, or after the upgrade: if your
  server needs the variable, set it in the entry's `env`. Do not refresh or restart the gateway
  between this step and the next.
- Stop the catalog's server: add `wordpress` to `servers.denylist` in
  `~/.claude/gateway-policy.yaml`, next to the names you have there, and restart the gateway:

  <!-- snippet: policy -->
  ```yaml
  servers:
    denylist: ["wordpress"]
  ```

- Take `wordpress` out of `autoStart`.
- Posts that an agent sent through it did not go to your site. Treat their content as disclosed.
- The package reads none of the variables above. Remove them from your store if nothing else uses
  them.

**To use your own site,** install WordPress's MCP Adapter plugin there, and add an entry with
another name to your `~/.mcp.json`. Use an application password of a user with only the rights
the agent needs. The plugin shows an agent only the abilities that your site marks as public
([its documentation](https://github.com/WordPress/mcp-adapter)), and the package needs Node.js 22
or later:

<!-- snippet: mcp-json -->
```json
{
  "mcpServers": {
    "my-wordpress": {
      "command": "npx",
      "args": ["-y", "@automattic/mcp-wordpress-remote@latest"],
      "env": {
        "WP_API_URL": "https://example.com/wp-json/mcp/mcp-adapter-default-server",
        "WP_API_USERNAME": "replace-with-your-user",
        "WP_API_PASSWORD": "replace-with-an-application-password"
      }
    }
  }
}
```

**How to verify.** `gateway.connect_server` for `wordpress` starts nothing. After the upgrade, if
`gateway.provision` had set it up, the log says at each start that the catalog no longer has it.

### Hosted catalog servers use another address, header or key

**Am I affected?** You are if you use one of the servers below from pmcp's catalog (its manifest),
have one of these keys [where pmcp finds it](#where-pmcp-finds-a-key), also in the `.env` file of a
project, such as an app's `STRIPE_SECRET_KEY`, or name one of the old packages in a policy. A hosted
server runs at the vendor, and pmcp starts no program for it.

**What changed.** Up to 4.0.1 pmcp never sent a key to a hosted server of its catalog. Now
it sends the key to the vendor, in the header the vendor documents. Two entries send none:
`vercel`, and the catalog's `databricks`, which connects only through an entry of your own.

| Server | After 4.0.1 | Key |
|---|---|---|
| `stripe` | Hosted, `https://mcp.stripe.com`. Was `npx -y @stripe/mcp`, which Stripe no longer maintains | `STRIPE_SECRET_KEY`, as before. Put an agent API key in it: from 2027-01-11 Stripe's server refuses full-access secret keys, and restricted keys that are not agent keys |
| `zapier` | `https://mcp.zapier.com/api/v1/connect` | `ZAPIER_MCP_TOKEN`, a connection token. Was `ZAPIER_MCP_URL` |
| `databricks` | Connects only through an entry of your own | `DATABRICKS_TOKEN`. Was `DATABRICKS_MCP_URL` |
| `atlassian-rovo` | `https://mcp.atlassian.com/v2/mcp` | `ATLASSIAN_API_TOKEN` must be a service account API key |
| `gitlab-duo` | Same address | `GITLAB_TOKEN` must be a fine-grained personal access token with the MCP tool Execute permission |
| `cloudflare` | `https://mcp.cloudflare.com/mcp` | `CLOUDFLARE_API_TOKEN`, without client IP filtering. `CLOUDFLARE_ACCOUNT_ID` is no longer asked for |
| `github-remote`, `sentry-remote`, `hugging-face` | Same address | Same variable |
| `vercel` | Cannot connect: Vercel accepts only a browser sign-in, which pmcp does not support | `VERCEL_TOKEN` is no longer asked for |
| `salesforce` | Still starts, but Salesforce ended this server on 2026-11-02 | As before |
| `notion` | Still starts, but Notion no longer maintains this local server | As before |

`linear` is hosted now too; see [the section above](#the-sentry-linear-todoist-excel-and-okta-catalog-entries-changed).
Each server's `env_instructions`, which `gateway.request_capability` shows, have the vendor's
details, such as the permissions a key needs.

**What to do before you install.**

- **`stripe`:** create an agent API key at `https://dashboard.stripe.com/apikeys` and store
  it with `pmcp secrets set STRIPE_SECRET_KEY --scope user`. That replaces the stored key,
  so keep the old one if you may go back to 4.0.1.
- **`stripe` with an `op://` key:** pmcp puts no reference into a remote server's header, so
  the hosted server does not start (`remote_reference_unsupported`). There are two ways out:
  store the key itself with the command above, or keep the local server with an entry of your
  own. The local server can still use the reference, but its package gets no more fixes:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "stripe": {
        "command": "npx",
        "args": ["-y", "@stripe/mcp"]
      }
    }
  }
  ```

- **`zapier`:** create a server at `https://mcp.zapier.com`, generate its token, and store it
  with `pmcp secrets set ZAPIER_MCP_TOKEN --scope user`. An own entry with your personal
  Zapier URL keeps working and needs no token.
- **`databricks`:** store `DATABRICKS_TOKEN` the same way, and add an entry with your
  workspace's URL to `~/.mcp.json`:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "databricks": {
        "type": "http",
        "url": "https://my-workspace.cloud.databricks.com/api/2.0/mcp/sql",
        "headers": {"Authorization": "Bearer ${DATABRICKS_TOKEN}"}
      }
    }
  }
  ```

- **`atlassian-rovo`:** `jira` and `confluence` read a personal API token from the same
  variable, and that token does not work here. To keep it, leave the variable as it is, add
  `atlassian-rovo` to `servers.denylist` so that it does not send the personal token, and add
  an entry with another name. Store the base64 text of `email:api_token` as
  `ATLASSIAN_BASIC_AUTH`:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "atlassian": {
        "type": "http",
        "url": "https://mcp.atlassian.com/v2/mcp",
        "headers": {"Authorization": "Basic ${ATLASSIAN_BASIC_AUTH}"}
      }
    }
  }
  ```

- **Keys for a self-hosted GitHub, Sentry or GitLab:** when `github-remote`, `sentry-remote` or
  `gitlab-duo` starts, it sends `GITHUB_PERSONAL_ACCESS_TOKEN`, `SENTRY_AUTH_TOKEN` or
  `GITLAB_TOKEN` to the vendor's cloud: `api.githubcopilot.com`, `mcp.sentry.dev` or `gitlab.com`.
  If the variable holds a key for your own server, in [any place where pmcp finds
  it](#where-pmcp-finds-a-key), deny the name in `~/.claude/gateway-policy.yaml`. 4.0.1 obeys this
  too, so do it first. Leave out a name that an MCP config entry of yours uses: the denylist would
  stop your entry too, and your entry already takes the catalog server's place:

  <!-- snippet: policy -->
  ```yaml
  servers:
    denylist: ["github-remote", "sentry-remote", "gitlab-duo"]
  ```

  For a self-managed GitLab, use an entry named `gitlab-duo` instead of the deny:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "gitlab-duo": {
        "type": "http",
        "url": "https://gitlab.example.com/api/v4/mcp",
        "headers": {"Authorization": "Bearer ${GITLAB_TOKEN}"}
      }
    }
  }
  ```

- **`packages.denylist`:** these names still stop a catalog server: `@stripe/mcp` (`stripe`),
  `@cloudflare/mcp-server-cloudflare` (`cloudflare`), `@sentry/mcp-server` (`sentry` and
  `sentry-remote`) and `zapier-mcp` (`zapier`). To use the hosted server, remove such a line
  **after** the upgrade: until then it is what stops the local package. Without the line for
  `@sentry/mcp-server`, the local `sentry` can run that package too. If you want only the
  hosted one, add `sentry` to `servers.denylist` first.

  The following names no longer match anything in the catalog, so deny the server under
  `servers` instead:
  `@github/github-mcp-server` (`github-remote`), `@vercel/mcp-server` (`vercel`),
  `@atlassian/rovo-mcp` (`atlassian-rovo`), `@huggingface/mcp-server` (`hugging-face`),
  `gitlab-duo-mcp` (`gitlab-duo`) and `databricks-managed-mcp` (`databricks`).
- **`~/.pmcp/manifest.yaml`:** `server_env` and `server_version` lines have no effect on a
  hosted server, and pmcp logs a warning. If you use the hosted `stripe`, `cloudflare` or
  `linear`, remove them **after** the upgrade, because 4.0.1 still uses them. If you keep a local
  server with an entry of your own, keep `server_env`, which still reaches it, and write the
  version in the entry's `args`.
- **`vercel`:** take it out of `autoStart`.
- **`tools` patterns:** the hosted `stripe` and `cloudflare` servers can have other tool names
  than the local ones. Check the patterns that name them.

**How to verify.** After the upgrade, `gateway.connect_server` for each server you use answers
`ok: true`, except for `vercel`, which cannot connect. `pmcp secrets check` lists the missing
key of a hosted server that is in `autoStart`, was provisioned or has an entry that needs it, and
of one you added in a manifest overlay. It also lists the missing key of each local server in your
MCP config, even if nothing has started that server yet.

### The `neon`, `storybook`, `paypal`, `azure` and `twilio` catalog entries changed

**Am I affected?** You are if you use one of these servers from pmcp's catalog (its
manifest), have one in `autoStart`, or name one of their packages in a policy. You are too if
an MCP config file has an entry with one of these names.

**What changed.** None of these entries could work as listed in 4.0.1.

| Server | Up to 4.0.1 | After 4.0.1 | Key |
|---|---|---|---|
| `neon` | `neonctl mcp`, which only writes the configuration of other clients | Neon's hosted server, `https://mcp.neon.tech/mcp` | `NEON_API_KEY`, as before, but sent to Neon |
| `storybook` | `@storybook/mcp`, which has no command | Your own running Storybook, `http://localhost:6006/mcp` | none |
| `paypal` | `@paypal/agent-toolkit`, which has no command | `@paypal/mcp` | `PAYPAL_ACCESS_TOKEN`, was `PAYPAL_CLIENT_ID` |
| `azure` | `@azure/mcp`, which only printed its help | `@azure/mcp@latest server start`, needs Node.js 22 or later | none required; `AZURE_SUBSCRIPTION_ID` is optional |
| `twilio` | `@twilio-alpha/mcp`, without the argument it needs | The same: it still cannot start as listed | none asked for, was `TWILIO_ACCOUNT_SID` |

**`azure` can now change your cloud.** It uses the Azure login it finds on your computer, and
its tools can create, change and delete resources with the rights of that login. Once you
[allow it](#some-catalog-servers-are-off-until-you-allow-them), it starts at the first tool call without any other
setup in pmcp. If it is in `autoStart`, it then also starts at launch; 4.0.1 skipped it there when
`AZURE_SUBSCRIPTION_ID` was missing.

**What to do before you install.**

- **`azure`, if you do not want it:** deny it in `~/.claude/gateway-policy.yaml`. 4.0.1 obeys
  this too:

  <!-- snippet: policy -->
  ```yaml
  servers:
    denylist: ["azure"]
  ```

- **`azure`, if you want it:** sign in with `az login`. If you have an `azure` entry without a
  `command` that adds `server` and `start` in `args`, write the whole command. This form works
  in both versions, and the short one would add the two words twice after the upgrade.
  `--read-only` keeps the server from changing anything; leave it out if it may. 4.0.1 still
  wants `AZURE_SUBSCRIPTION_ID` for `autoStart` and `gateway.connect_server`:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "azure": {
        "command": "npx",
        "args": ["-y", "@azure/mcp@latest", "server", "start", "--read-only"]
      }
    }
  }
  ```

  After the upgrade, an entry with only `"args": ["--read-only"]` does the same. `@latest`, which
  Microsoft documents, can be a pre-release.
- **`neon`:** if the store holds `NEON_API_KEY` as an `op://` reference, store the key itself
  with `pmcp secrets set NEON_API_KEY --scope user`. pmcp puts no reference into a remote
  server's header, so the hosted server would not start (`remote_reference_unsupported`). A
  personal key reaches every project you can access. For read-only access, write an entry of
  your own:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "neon": {
        "type": "http",
        "url": "https://mcp.neon.tech/mcp?readonly=true",
        "headers": {"Authorization": "Bearer ${NEON_API_KEY}"}
      }
    }
  }
  ```

- **`storybook`:** run `npx storybook add @storybook/addon-mcp` in your project, and start
  Storybook before you use the server. For another port, write an entry named `storybook` with
  `"type": "http"` and that URL. TensorBoard uses port 6006 too. pmcp sends no key there, but
  your agent sees the tools of whatever server answers.
- **A `neon` or `storybook` entry without a `command` or `url`** no longer starts. Complete or
  remove it, as [below](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting).
- **`paypal`:** store an access token, not a client ID or secret, with
  `pmcp secrets set PAYPAL_ACCESS_TOKEN --scope user`. It expires after some hours; then store a
  new one and restart the server. The server uses PayPal's sandbox. For live data, set this in
  `~/.pmcp/manifest.yaml`:

  <!-- snippet: manifest-overlay -->
  ```yaml
  server_env:
    paypal:
      PAYPAL_ENVIRONMENT: "PRODUCTION"
  ```

- **`twilio`:** take it out of `autoStart`. Twilio's server takes its key only as an argument,
  which other users of the computer can see in the process list. If you accept that, add a
  `twilio` entry to `~/.mcp.json`, not to a project's `.mcp.json`, whose `args` hold only
  `ACCOUNT_SID/API_KEY:API_SECRET`.
- **Your own `paypal` or `twilio` server that runs another package:** pmcp passes it the
  variable the catalog names. That is now `PAYPAL_ACCESS_TOKEN` for `paypal` and nothing for
  `twilio`. If it needs the old variable, write its value in the entry's own `env`. A `${NAME}`
  there is no longer filled in from your store: the server would get that text. For `paypal`,
  also give the entry another name, because `autoStart` and `gateway.connect_server` ask for
  `PAYPAL_ACCESS_TOKEN` under that one. Change the old name in `autoStart` and in your policy
  too:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "my-paypal": {
        "command": "npx",
        "args": ["-y", "my-paypal-server"],
        "env": {"PAYPAL_CLIENT_ID": "replace-with-your-client-id"}
      }
    }
  }
  ```

- **`packages.denylist`:** if your policy denies `@paypal/agent-toolkit`, add `@paypal/mcp` and
  keep the old name, which 4.0.1 still needs:

  <!-- snippet: policy -->
  ```yaml
  packages:
    denylist: ["@paypal/agent-toolkit", "@paypal/mcp"]
  ```

**What to do after the upgrade.** 4.0.1 still uses these, so change them only when the new
version is installed, and before you use the server:

- `packages.denylist`: a line for `neonctl` or `@storybook/mcp` also stops the hosted server.
  Remove it if you want to use that.
- `~/.pmcp/manifest.yaml`: remove a `server_version` for `paypal`, or write a version of
  `@paypal/mcp`. pmcp would use the old number for the new package. `server_env` and
  `server_version` lines for `neon` and `storybook` have no effect now, and pmcp logs a
  warning, so remove them.
- Remove `PAYPAL_CLIENT_ID` and `TWILIO_ACCOUNT_SID` from your store if nothing else uses them.

**How to verify.** `gateway.connect_server` answers `ok: true` for each of these servers you
use, except the catalog's `twilio`, which still cannot start as listed. For `storybook`, your
Storybook must be running. `pmcp secrets check` no longer lists a variable to which you give a
value in an entry's own `env`: the server gets that value.

### Ten catalog servers now use the vendor's own server

**Am I affected?** You are if you use one of the servers in the table from pmcp's catalog, have
one in `autoStart`, name one of their packages or tools in a policy, or have an entry with one of
these names in an MCP config file.

**What changed.** Up to 4.0.1 these entries ran a package on your computer.

| Server | Up to 4.0.1 | After 4.0.1 | Key |
|---|---|---|---|
| `supabase` | `@supabase/mcp-server-supabase`, which could not work as listed | `https://mcp.supabase.com/mcp?read_only=true` | `SUPABASE_ACCESS_TOKEN`, as before |
| `google-maps` | `@modelcontextprotocol/server-google-maps` | `https://mapstools.googleapis.com/mcp` | `GOOGLE_MAPS_API_KEY`, as before, but another Google API must be enabled for it |
| `datadog` | `@winor30/mcp-server-datadog` | `https://mcp.datadoghq.com/v1/mcp`, only for the site US1 | `DATADOG_US1_ACCESS_TOKEN`, a personal or service access token. Was `DATADOG_API_KEY` |
| `circleci` | `@circleci/mcp-server-circleci` | `https://mcp.circleci.com/v1/mcp`, only for CircleCI's cloud | `CIRCLECI_CLOUD_TOKEN`, a personal API token. Was `CIRCLECI_TOKEN` |
| `langfuse` | `langfuse-mcp` | `https://cloud.langfuse.com/api/public/mcp`, only for the EU region | `LANGFUSE_EU_SECRET_KEY`, a secret key. Was `LANGFUSE_PUBLIC_KEY` |
| `airtable` | `airtable-mcp-server` | `https://mcp.airtable.com/mcp` | `AIRTABLE_API_KEY`, as before |
| `jina` | `jina-mcp-tools` | `https://mcp.jina.ai/v1` | `JINA_API_KEY`, as before |
| `coinmarketcap` | `@shinzolabs/coinmarketcap-mcp` | `https://mcp.coinmarketcap.com/mcp` | `COINMARKETCAP_API_KEY`, as before |
| `cloudinary` | `cloudinary-mcp-server`, which could not start as listed | `https://asset-management.mcp.cloudinary.com/mcp`, only for accounts in the US region | `CLOUDINARY_US_URL`, the API environment variable value. Was `CLOUDINARY_URL` |
| `brave-search` | `@modelcontextprotocol/server-brave-search` | `@brave/brave-search-mcp-server`, still on your computer | `BRAVE_API_KEY`, as before |

All but `brave-search` are hosted. pmcp sends the key to the address in the table, and what the agent
asks and gets goes through the vendor's server. Their tools have other names, and some old tools
are gone, such as elevation in `google-maps` and flaky tests in `circleci`.

**What to do before you install.** 4.0.1 accepts each of these steps too:

- **You do not want the hosted server:** deny its name in `~/.claude/gateway-policy.yaml` and
  restart the gateway, which reads the policy only when it starts. This also stops the server you
  use now:

  <!-- snippet: policy -->
  ```yaml
  servers:
    denylist: ["circleci"]
  ```

- **You have a self-hosted CircleCI server:** the catalog's entry is not for you. It does not send
  your `CIRCLECI_TOKEN`, and starts nothing until `CIRCLECI_CLOUD_TOKEN` is set. **First add
  `circleci` to `servers.denylist` as above, take it out of `autoStart`, and restart the gateway.**
  Without that, once no entry of yours has the name `circleci`, 4.0.1 runs its own catalog entry of
  that name, with the token [it finds](#where-pmcp-finds-a-key) and without your address: the token
  goes to CircleCI's cloud. Only then write an entry with another name in your `~/.mcp.json`, remove
  the old one, and call `gateway.refresh`:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "my-circleci": {
        "command": "npx",
        "args": ["-y", "@circleci/mcp-server-circleci@latest"],
        "env": {
          "CIRCLECI_BASE_URL": "https://circleci.example.com",
          "CIRCLECI_TOKEN": "replace-with-your-token"
        }
      }
    }
  }
  ```

  Write both values there. pmcp does not take the token for this entry from your store, and a
  `server_env` line for `circleci` does not reach it. **Without the address, the package sends the
  token to CircleCI's cloud.** CircleCI no longer maintains this package and advises against
  running it with a token.
- **You want to keep another local package:** write its whole command in your `~/.mcp.json`. An
  entry with only `env` or `args` does not do it. For `supabase`, `google-maps`, `airtable`, `jina`
  and `coinmarketcap`, an entry with the same name takes the place of the catalog's and gets the
  same key from your store. A local `circleci`, `datadog`, `langfuse` or `cloudinary` needs another
  name, such as `my-datadog`, with all its variables in `env`: under the old name pmcp passes it the
  new variable, not the old one, and `gateway.connect_server` and `autoStart` ask for the new one.
  Add the old name to `servers.denylist` and restart the gateway before you rename the entry, or
  4.0.1 runs its own catalog entry of that name with the key it finds and without the address in
  your entry. For `circleci` and `datadog` the key then goes to the vendor's default address.
- **An entry you gave another name:** use that name in `autoStart` and in your policy too.
- **Another Datadog site, another Langfuse region or your own Langfuse:** the catalog's entry is
  not for you. It does not send your old key, and starts nothing until the new variable is set.
  If you replace an entry of your own named `datadog` or `langfuse`, deny that name and restart
  the gateway first, as above. Write an entry with a name and a variable of your own, and store
  the key with
  `pmcp secrets set DATADOG_EU_ACCESS_TOKEN --scope user`:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "datadog-eu": {
        "type": "http",
        "url": "https://mcp.datadoghq.eu/v1/mcp",
        "headers": {"Authorization": "Bearer ${DATADOG_EU_ACCESS_TOKEN}"}
      }
    }
  }
  ```

- **A Cloudinary account in the EU or Asia-Pacific region:** the catalog's entry is not for you. It
  does not send your `CLOUDINARY_URL`, and starts nothing until `CLOUDINARY_US_URL` is set. If you
  replace an entry of your own named `cloudinary`, deny that name and restart the gateway first, as
  above. Name the region in the entry, `api-eu` or `api-ap` ([Cloudinary's
  list](https://github.com/cloudinary/mcp-servers)), and store the value with
  `pmcp secrets set CLOUDINARY_EU_URL --scope user`:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "cloudinary-eu": {
        "type": "http",
        "url": "https://asset-management.mcp.cloudinary.com/mcp",
        "headers": {
          "cloudinary-region": "api-eu",
          "cloudinary-url": "${CLOUDINARY_EU_URL}"
        }
      }
    }
  }
  ```

- **`datadog` on US1, `circleci` in CircleCI's cloud, `langfuse` in the EU and `cloudinary` in the
  US region:** store the key under the new name with
  `pmcp secrets set DATADOG_US1_ACCESS_TOKEN --scope user`,
  `pmcp secrets set CIRCLECI_CLOUD_TOKEN --scope user`,
  `pmcp secrets set LANGFUSE_EU_SECRET_KEY --scope user` or
  `pmcp secrets set CLOUDINARY_US_URL --scope user`. For `circleci` and `cloudinary` it can be the
  value you have.
- **Limit what the key can do:** the hosted tools can do what the key allows. For read-only use,
  give the CircleCI token the Read level, leave every scope that ends in `:write` out of the
  Airtable token, whose tools can otherwise delete whole tables, leave `mcp_write` and other write
  scopes out of the Datadog token, and restrict the permissions of the Langfuse key. `supabase` is
  read-only as listed, but reads every project its token reaches. `coinmarketcap` only reads
  market data. `cloudinary` has no read-only form: its tools can change and delete your assets, so
  do not store its key, or deny it, if you do not want that.
- **`google-maps`:** enable the Maps Experience agent tools API in the key's Google Cloud project,
  and add it to the key's API restrictions if it has any. Google bills the requests.
- **A key stored as an `op://` reference:** store the key itself, for example with
  `pmcp secrets set AIRTABLE_API_KEY --scope user`. pmcp puts no reference into a remote server's
  header (`remote_reference_unsupported`). `BRAVE_API_KEY` can stay a reference.
- **An entry of yours with a hosted name and no `command` or `url`:** complete or remove it, as
  [below](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting).
- **`packages.denylist`:** if your policy denies `@modelcontextprotocol/server-brave-search`, add
  `@brave/brave-search-mcp-server` and keep the old name, which 4.0.1 still needs. A line for the
  old package of a hosted server also stops the hosted one:

  <!-- snippet: policy -->
  ```yaml
  packages:
    denylist: ["@modelcontextprotocol/server-brave-search", "@brave/brave-search-mcp-server"]
  ```

- **`tools` lists in a policy, and permission rules in your host:** a rule for an old tool name
  does not match the new tools. To keep an agent from all tools of a server until you have seen
  them, deny the server's name.

**What to do after the upgrade.** 4.0.1 still uses these, so change them only when the new
version is installed:

- Remove the `packages.denylist` line for the old package of a hosted server if you want to use
  that server.
- `~/.pmcp/manifest.yaml`: `server_env` and `server_version` lines have no effect on a hosted
  server, and pmcp logs a warning. If you use the hosted server, remove them. If you keep a local
  server with an entry of your own under the same name, keep `server_env`, which still reaches it,
  and write the version in the entry's `args`. An entry with another name gets neither.
- Remove a `server_version` for `brave-search`, or write a version of the new package.
- Remove `DATADOG_API_KEY`, `CIRCLECI_TOKEN`, `LANGFUSE_PUBLIC_KEY` and `CLOUDINARY_URL` from your
  store if nothing else uses them.

**How to verify.** `gateway.connect_server` answers `ok: true` for each of these servers you use,
and that the server is blocked by policy for each one you denied. `pmcp secrets check` lists the
variable of a hosted server in `autoStart`, and `DATADOG_EU_ACCESS_TOKEN` of the example above, as
missing until you store it. For the `my-circleci` example it lists nothing, because the entry
sets both values itself.

### Agents can start 11 new catalog servers

**Am I affected?** You are, unless your policy has a `servers.allowlist` that does not match the
new names. You are too if an entry in one of your MCP config files has one of these names, or if
one of them is in `autoStart`: `aws-mcp`, `bigquery-toolbox`, `deepwiki`, `firebase`,
`google-analytics`, `microsoft-learn`, `mobile-mcp`, `netlify`, `next-devtools`, `openai-docs` and
`serena`.

**What changed.** 4.0.1 does not know these names. After the upgrade an agent can start seven of
these servers without asking you: at the first tool call or with `gateway.connect_server`, and
without any setup in pmcp. The other four, `firebase`, `netlify`, `mobile-mcp` and `serena`, can
change things and are [off until you allow them](#some-catalog-servers-are-off-until-you-allow-them). None has a
required key.

**If you allow them, `firebase` and `netlify` can change your live projects.** They use the login of the Firebase or
Netlify command-line tool that they find on your computer, and act with the rights of that login.
They can deploy, change settings, and change or delete data. Two more can change things outside
pmcp:

- `mobile-mcp` operates the simulators, emulators and connected phones that it finds. It can tap
  and type in any app, and install or remove apps.
- `serena` can edit files. The agent chooses the folder, and it can be any folder that the user who
  runs pmcp can write to.

`aws-mcp`, `google-analytics` and `bigquery-toolbox` use an AWS or Google login if they find one.
They are read-only as listed. BigQuery queries are billed to your project.

pmcp also combines an entry of yours with the catalog's entry of the same name:

| Your entry | Up to 4.0.1 | Now |
|---|---|---|
| has a `command` | It runs | It still runs, with the same command and arguments. The variables in the next table are added if your entry does not set them |
| has a `url` | It connects | The same |
| has only `args`, `env` or `cwd`, and the catalog's server is local | Skipped with a warning | The catalog's command starts, with your `args` after its own and your `env` |
| has only `args`, `env` or `cwd`, and the catalog's server is hosted | Skipped with a warning | Nothing starts, and the reason is [`command_required`](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting) |
| is empty (`{}`), or its file cannot be parsed | Nothing starts | The catalog's server can start, with a key you have for it |
| is unusable in another way, such as only `headers` or a list as `command`, and the catalog's server is local | Nothing starts | The catalog's server can start, with a key you have for it |
| is unusable in another way, and the catalog's server is hosted | Nothing starts | Nothing starts, and the reason is [`entry_unusable`](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting) |

The hosted ones are `deepwiki`, `microsoft-learn` and `openai-docs`. A name
in `autoStart` that pmcp did not know now starts the catalog's server at launch.

| Name | Variable added to an entry with a `command` |
|---|---|
| `bigquery-toolbox` | `BIGQUERY_READONLY=true`, and `BIGQUERY_PROJECT` if [pmcp finds it](#where-pmcp-finds-a-key) |
| `netlify` | `NETLIFY_PERSONAL_ACCESS_TOKEN` if [pmcp finds it](#where-pmcp-finds-a-key) |

Your own `bigquery-toolbox` entry with `BIGQUERY_WRITE_MODE` set to `allowed` and no
`BIGQUERY_READONLY` would no longer start: Google's server refuses the two together.

**What to do before you install.**

- **Servers you do not want:** deny them in `~/.claude/gateway-policy.yaml`. 4.0.1 accepts these
  lines too, so you can add them first:

  <!-- snippet: policy -->
  ```yaml
  servers:
    denylist: ["firebase", "netlify", "mobile-mcp", "serena"]
  ```

  A denied name also stops an entry of your own with that name, in 4.0.1 too. To keep such an
  entry, give it another name after you denied the old one and restarted the gateway.
- **If your policy has a `servers.allowlist`:** only the names and patterns in it can start, so a
  new server is refused until you add its name. A pattern such as `*` matches the new names too. A
  `denylist` line wins over the `allowlist`.
- **An entry of your own that you want to keep:** give it the whole `command` and `args`. To keep it
  apart from the catalog, give it another name, and use that name in your policy and in `autoStart`
  too. The old name is then free for the catalog's server, so deny it and restart the gateway first
  if you do not want that server. If it needs another value for a variable in the table, set it in
  the entry's `env`:

  <!-- snippet: mcp-json -->
  ```json
  {
    "mcpServers": {
      "bigquery-toolbox": {
        "command": "npx",
        "args": ["-y", "@toolbox-sdk/server", "--prebuilt=bigquery", "--stdio"],
        "env": {"BIGQUERY_PROJECT": "my-project", "BIGQUERY_READONLY": "false"}
      }
    }
  }
  ```

- **An entry without `command` and `url`:** remove it if you want the catalog's server as listed.
  Remove a new name from `autoStart` if that server is not to start at launch.

**How to verify.** `gateway.connect_server` for a name you denied answers that the server is
blocked by policy. `pmcp config status` lists your own servers, and `pmcp doctor` prints no
`[FAIL] config` line.

### Eight new catalog servers start once their key is there

**Am I affected?** You are if one of the variables in the table is in pmcp's store, in the
environment the gateway is started from, in `~/.env`, or in the `.env` or `.env.pmcp` file of a
project you use pmcp in ([details](#where-pmcp-finds-a-key)). That holds also if you put it there for
something else. **The common case is a project that already uses the vendor's API, such as a web app
with `RESEND_API_KEY` in its `.env`:** once you allow `resend-email`, an agent in that project can
send real e-mail with the app's key. You are affected too if an entry in one of your MCP config files has one
of these names, or if one of them is in `autoStart`.

**What changed.** 4.0.1 does not know these names. All eight are hosted by their vendors, and each
needs a key. Once the key is in one of those places, an agent can start `buildkite`, `posthog` and
`semgrep` without asking you, at the first tool call or with `gateway.connect_server`. The other
five can change things and are also [off until you allow them](#some-catalog-servers-are-off-until-you-allow-them).
When a server starts, pmcp sends the key to the address in the table.

| Server | Address | Key | What its tools can change |
|---|---|---|---|
| `digitalocean` | `https://mcp.digitalocean.com/mcp` | `DIGITALOCEAN_API_TOKEN` | **Create, resize and delete servers, databases, clusters, apps and DNS records, which cost money** |
| `resend-email` | `https://mcp.resend.com/mcp` | `RESEND_API_KEY` | **Send real e-mail, also to whole audiences.** Change contacts, domains, webhooks and API keys |
| `monday-com` | `https://mcp.monday.com/mcp` | `MONDAY_TOKEN` | **Everything its user can:** create, change and delete boards, items, docs and automations. Send notifications to people |
| `intercom` | `https://mcp.intercom.com/mcp`, only for US workspaces | `INTERCOM_US_ACCESS_TOKEN` | **Close and assign customer conversations, publish Help Center articles** |
| `motherduck` | `https://api.motherduck.com/mcp` | `MOTHERDUCK_TOKEN` | **Change and delete data,** share it, schedule jobs that use billed compute |
| `buildkite` | `https://mcp.buildkite.com/direct/readonly` | `BUILDKITE_API_TOKEN` | Nothing as listed |
| `posthog` | `https://mcp.posthog.com/mcp?readonly=true`, only for PostHog Cloud | `POSTHOG_CLOUD_PERSONAL_API_KEY` | Nothing as listed. Some tools use a language model, which PostHog bills |
| `semgrep` | `https://semgrep.dev/api/mcp/read-only`, not for single-tenant deployments | `SEMGREP_MULTI_TENANT_TOKEN` | Nothing as listed |

A read-only address limits the tools, not the key. What the tools read, such as build logs,
customer conversations or analytics data, goes to the agent.

**What to do before you install.**

- **Servers you do not want:** deny them in `~/.claude/gateway-policy.yaml` and restart the
  gateway, which reads the policy only when it starts. 4.0.1 accepts these names too, so you can do
  it first:

  <!-- snippet: policy -->
  ```yaml
  servers:
    denylist: ["digitalocean", "resend-email", "monday-com", "intercom", "motherduck"]
  ```

  A denied name also stops an entry of your own with that name, in 4.0.1 too; see below for how to
  rename it. With a `servers.allowlist`, only the names and patterns in it can start.
- **Servers you want:** store a key with only the rights the agent needs, for example with
  `pmcp secrets set DIGITALOCEAN_API_TOKEN --scope user`. pmcp uses a key in its store before one in
  a project's `.env` or `.env.pmcp`, but after one in the environment or `~/.env`. If the variable
  there holds a key with more rights, replace it, or deny the server.
  - `digitalocean`: a token with Read Only, or with Custom Scopes. A `tools` list in your policy
    cannot allow reading alone: the server has one general tool, `invoke_tool`, that runs all others.
  - `resend-email`: a key with Sending access can only send, and can be limited to one domain. One
    with Full access can do everything in the account.
  - `monday-com`: the token cannot be narrowed. Use one of a user who reaches only the boards the
    agent needs. A `tools` list must also deny `all_monday_api`, which runs any change.
  - `intercom`: an app without the permissions Write conversations, and Read and write articles.
  - `motherduck`: a read scaling token, with which MotherDuck refuses SQL that writes. MotherDuck
    does not say whether it also stops Flights and sharing.
  - `buildkite`: a token with only read scopes.
  - `posthog`: a key made with the MCP Server preset, for the projects you choose.
  - `semgrep`: a token with the scope Read-only.
- **A key stored as an `op://` reference:** store the key itself. pmcp puts no reference into a
  remote server's header (`remote_reference_unsupported`).
- **An entry of your own with one of these names:**

  | Your entry | After the upgrade |
  |---|---|
  | has a `command` | A tool call starts it as before. It also gets the table's variable if [pmcp finds it](#where-pmcp-finds-a-key) and the entry's `env` does not set it. `autoStart` and `gateway.connect_server` ask for that variable, and without it `gateway.connect_server` also stops the server. Give the entry another name to avoid both |
  | has a `url` | It connects as before. If it has exactly the catalog's URL and no header, it gets [the key from your store](#the-key-from-your-store-is-added-to-an-entry-with-only-the-catalogs-url) |
  | has only `args`, `env`, `cwd` or `headers`, or cannot be used for another reason | Nothing starts, as before. The reason is now [`command_required` or `entry_unusable`](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting) |
  | is empty (`{}`) | The catalog's server can start with your key |

  **To rename an entry, go in this order,** because the old name is then free for the vendor's
  server, which starts with your key: add the old name to `servers.denylist`, restart the gateway,
  and only then rename the entry and call `gateway.refresh`. Write every variable the entry needs in
  its `env`, and use the new name in `autoStart` and in your policy too. Leave the old name denied
  unless you want the vendor's server.
- **A name in `autoStart`** that pmcp did not know now starts the catalog's server at launch if its
  key is there. Remove it if you do not want that.

**Another region or your own deployment.** The variables for `intercom`, `posthog` and `semgrep`
have names of their own, so that a key you have for another region or for your own deployment is
not sent to the address above. Do not store such a key under them. Write an entry with a name and a
variable of your own instead, for example for Intercom in the EU:

<!-- snippet: mcp-json -->
```json
{
  "mcpServers": {
    "intercom-eu": {
      "type": "http",
      "url": "https://mcp.eu.intercom.com/mcp",
      "headers": {"Authorization": "Bearer ${INTERCOM_EU_ACCESS_TOKEN}"}
    }
  }
}
```

**How to verify.** `gateway.connect_server` for a name you denied answers that the server is
blocked by policy. For a server whose key is not there it answers `missing_auth` and names the
variable.

### `exa` no longer offers its paid agent

**Am I affected?** You are if you use the tool `agent_run` of `exa`, from pmcp's catalog or from an
entry named `exa` in an MCP config file.

**What changed.** Exa's package offers `agent_run` by default. One run can cost up to 100 dollars.
The catalog's entry now starts the package with `ENABLED_TOOLS=web_search_exa,web_fetch_exa`, which
is Exa's own list of tools to offer. These two stay; `agent_run` is gone, and so is every tool that
is not in the list.

pmcp adds the variable to an `exa` entry of yours too, if the entry does not set it. It then also
wins over `TOOLS`, the package's other name for the same list, and over an `ENABLED_TOOLS` in the
environment the gateway is started from.

**What to do before you install.** Nothing, if search and page reading are enough. To keep the
agent, name all the tools you want in the `exa` entry of your `~/.mcp.json`:

<!-- snippet: mcp-json -->
```json
{
  "mcpServers": {
    "exa": {
      "command": "npx",
      "args": ["-y", "exa-mcp-server"],
      "env": {"ENABLED_TOOLS": "web_search_exa,web_fetch_exa,agent_run"}
    }
  }
}
```

If you switched on another tool of the package, add its name to the list in the same way.

**Do not leave the list empty.** With an empty `ENABLED_TOOLS`, or one that names no tool the
package knows, the package offers its defaults again, and with them the paid agent. That also
happens with a reference such as `"${MY_TOOLS}"`: pmcp passes that text on to a local server as it
is.

**How to verify.** Restart the gateway and connect the server with `gateway.connect_server`.
`gateway.catalog_search` for `agent_run` then finds the tool only if you listed it.

### `browser-use` needs no key

**Am I affected?** You are if you use `browser-use` from pmcp's catalog, or have an entry of that
name in an MCP config or manifest overlay.

**What changed.** 4.0.1 required `OPENAI_API_KEY` or `ANTHROPIC_API_KEY`. Since 1.0 the package
uses neither with `--mcp`: your agent writes Python code, and the server runs it on your computer
and can use your own Chrome. pmcp no longer asks for a key, or passes one from its store or a
`.env` file. A key exported where the gateway starts can still reach the server.

**What to do.**

- **The catalog's server:** [allow it](#some-catalog-servers-are-off-until-you-allow-them) if you
  want that.
- **An entry of your own** is on without an approval, and now also starts without a key, from
  `autoStart` too, where 4.0.1 skipped it. Remove the entry if you do not want that. If it runs a
  version before 1.0, write the key's value in its `env` in `~/.mcp.json`; a `${NAME}` there is
  not filled in from the store.
- **A whole entry in your overlay** that requires `OPENAI_API_KEY` no longer starts with only
  `ANTHROPIC_API_KEY`: set `requires_api_key: false`, or name that variable in `env_var`.
- **The stored key:** keep it if you may go back to 4.0.1.

### An entry pmcp cannot use keeps a hosted server from starting

**Am I affected?** You are if one of your MCP config files has an entry with the name of a
hosted catalog server that has no `command` and no `url`, or that pmcp cannot use for another
reason. You are too if such a file cannot be read or parsed. The hosted names are
`airtable`, `atlassian-rovo`, `buildkite`, `circleci`, `cloudflare`,
`cloudinary`, `coinmarketcap`, `databricks`, `datadog`, `deepwiki`, `digitalocean`, `excalidraw`,
`github-remote`, `gitlab-duo`, `google-maps`, `hugging-face`, `intercom`, `jina`, `langfuse`,
`linear`, `microsoft-learn`, `monday-com`, `motherduck`, `neon`, `openai-docs`, `posthog`,
`resend-email`, `semgrep`, `sentry-remote`, `storybook`, `stripe`, `supabase`, `vercel` and
`zapier`.
The files are `~/.mcp.json`, `~/.claude/.mcp.json`, the project's `.mcp.json`, and the one from
`-c` or `PMCP_CONFIG`.

**What changed.** Up to 4.0.1 a `stripe`, `cloudflare`, `linear`, `neon` or `storybook` entry
with only `env` or `args`, or one of the nine [now hosted](#ten-catalog-servers-now-use-the-vendors-own-server)
servers, was added to the command the catalog had. The catalog has no command
for them now. pmcp does not start the hosted server in place of your entry either, because that
would use the key from your store, not the one in `env`. So nothing starts under that name:

| Reason | When | What to write |
|---|---|---|
| `command_required` | The entry has `env`, `args`, `cwd` or a local `type`, and no `command` | The full `command` and `args`, or remove the entry to use the hosted server |
| `entry_unusable` | pmcp cannot use the entry: for example only `headers`, an unknown `type`, a remote `type` without `url`, or a number in `env` | `command` and `args`, or `"type": "http"` and `url`, or remove the entry |
| `config_unreadable` | The file cannot be read or is not valid JSON, for example because it has comments. This holds every hosted server that sends a key | A valid file |

An empty entry (`{}`) leaves the name to the hosted server. So does an empty or missing file.
If another config file has an entry of that name that pmcp can use, pmcp uses that one, except
after a `command_required` entry in an earlier file: the project's comes first, then yours, then
the one from `-c`. A project file you have not approved is ignored, so approve it
again after an edit: until then, the hosted server can start under the name of one of its
entries.

These answers show the reason and what to write:

- A call that would start the server fails with `auth_state: "credential_unavailable"`.
  `gateway.connect_server`, for example, gives `credential_reason` and `next_step`.
- `gateway.health`, `gateway.config_status` and `pmcp status` show the server as not started,
  and `pmcp config status` as `skipped`.
- `pmcp secrets check` lists it under `unavailable_servers`, with `ok: false`.
- `pmcp doctor` prints a `[FAIL]` line and exits 1. For `entry_unusable` it also says what is
  wrong with the entry.

**What to do before you install.** Complete each such entry. 4.0.1 accepts both forms below
too, with one exception for the second. For a restricted key with the local server, write the whole command. If your entry had
`args`, put them after the package name:

<!-- snippet: mcp-json -->
```json
{
  "mcpServers": {
    "stripe": {
      "command": "npx",
      "args": ["-y", "@stripe/mcp"],
      "env": {"STRIPE_SECRET_KEY": "rk_replace-with-your-restricted-key"}
    }
  }
}
```

For a restricted key with the hosted server, name a variable of your own in `headers`, and
store the key with `pmcp secrets set STRIPE_AGENT_KEY --scope user`. pmcp does not use the
`env` of a remote entry:

<!-- snippet: mcp-json -->
```json
{
  "mcpServers": {
    "stripe": {
      "type": "http",
      "url": "https://mcp.stripe.com",
      "headers": {"Authorization": "Bearer ${STRIPE_AGENT_KEY}"}
    }
  }
}
```

With this form, 4.0.1 still wants a `STRIPE_SECRET_KEY` in your store for
`gateway.connect_server` and `autoStart`, though it does not send it. If you have none, add the
entry after the upgrade.

The package for a local `cloudflare` server is `@cloudflare/mcp-server-cloudflare`. For
`linear`, `neon` and `storybook`, use the hosted server. After the upgrade, run
`gateway.refresh` when you have changed an entry. If a hosted server already runs, a refresh
stops it when it finds `command_required` or `entry_unusable`, and leaves it running for
`config_unreadable`.

**How to verify.** `pmcp secrets check` answers with an empty `unavailable_servers`, and
`pmcp doctor` prints no `[FAIL] config` line. If your gateway runs with `-c FILE`, check that file
with `pmcp -c FILE secrets check`; `pmcp doctor` does not read it.

### Entries with `"type": "stdio"` load

**Am I affected?** You are if an MCP config file that pmcp reads has an entry with
`"type": "stdio"`, as `claude mcp add` writes it, or one with a value of the wrong type, such as
a number in `env`.

**What changed.** Up to 4.0.1 pmcp ignored an entry with `"type": "stdio"`, and used the
catalog's server if it had one of that name. Now it reads the entry as a local server, so
servers you have not seen in pmcp before can appear, and your own entry takes the place of a
catalog server with its name. One value of the wrong type used to disable every server in its
file. Now it disables only its own entry, and the others load.

The new servers follow the rules for every local server. They start at their first use, or at
launch if they are in `autoStart`. A project's `.mcp.json` still needs your approval, but one
that you approved before and have not changed since stays approved.

**What to do before you install.** Look for such entries:

```bash
grep -n '"stdio"' ~/.mcp.json ~/.claude/.mcp.json .mcp.json
```

Search the file from `-c` or `PMCP_CONFIG` too, if you use one. The search does not find a file
that 4.0.1 rejects for a value of the wrong type. Its log names such a file:
`grep -E 'Failed to parse config|Ignoring malformed config' ~/.pmcp/logs/gateway.log`.

To keep one out of pmcp, remove it from the file, or deny its name if another program needs
the file:

<!-- snippet: policy -->
```yaml
servers:
  denylist: ["my-other-server"]
```

Also remove an entry that starts pmcp itself.

**How to verify.** `pmcp config status` lists the configured servers, also those your policy
denies. `gateway.health` shows a denied one as `offline`, with `policy_denied`.

### The key from your store is added to an entry with only the catalog's URL

**Am I affected?** You are if an MCP config file has an entry with the name and exactly the URL of
a hosted catalog server. `deepwiki`, `excalidraw`, `microsoft-learn`, `openai-docs`, `storybook`
and `vercel` are not affected: the catalog has no key for them.

**What changed.** Up to 4.0.1 pmcp sent only the headers the entry had. Now it adds the catalog's
header, with the key from your store or from [another place where pmcp finds
it](#where-pmcp-finds-a-key), if the entry has:

- the catalog's URL, character for character;
- no header that the catalog does not have, and none with another value; and
- no other field than `type`, `url`, `headers` and `trust_tool_hints`.

Such an entry needs the key: without it, nothing starts and the answer is `missing_auth`. An
`op://` reference is refused, as for the catalog's own entry.

Otherwise pmcp adds nothing and does not ask for the catalog's key. That is so for another URL,
a header of its own, any other field, such as `env` or `oauth`, or an entry that the file has
more than once, whole or in a field. If the entry has the catalog's URL and no header, and one of the last two is
the reason, the log says so.

**What to do before you install.** To send another key than the one in your store, write the
header yourself, as in the hosted `stripe` example
[above](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting). To send no key, give the
entry another name.

**How to verify.** `gateway.connect_server` answers `ok: true`. `pmcp secrets check` lists the
catalog's variable under the server's name only if the entry needs it.

### The `square` and `line` catalog servers get their key

**Am I affected?** You are if you use `square` or `line` from pmcp's catalog, or have a server
of that name in an MCP config or in `~/.pmcp/manifest.yaml`.

**What changed.** Square's server reads its key only from `ACCESS_TOKEN`, and LINE's only from
`CHANNEL_ACCESS_TOKEN`. Up to 4.0.1 pmcp passed the key under the name you store it by, so calls
failed unless you also exported the other name. Now pmcp passes it under the name the server
reads:

| Server | Store the key as | The server reads |
|---|---|---|
| `square` | `SQUARE_ACCESS_TOKEN`, as before | `ACCESS_TOKEN` |
| `line` | `LINE_CHANNEL_ACCESS_TOKEN`, as before | `CHANNEL_ACCESS_TOKEN` |

Other services use the names on the right too. So pmcp never takes a key stored or exported as
`ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN` for these two servers, and their programs no longer
inherit such a variable. This protection belongs to the catalog's entry: a server that you add
under another name still inherits what you export.

**These servers can now change live data.** `square` can take and refund payments. `line` can
send a message to every follower of your account.

**What to do before you install.**

- To keep them off, add `square` and `line` to `servers.denylist` in your policy.
- To use Square's sandbox, store a sandbox token and set `SANDBOX`. `DISALLOW_WRITES` makes the
  server read-only. Set them in `~/.pmcp/manifest.yaml`:

  <!-- snippet: manifest-overlay -->
  ```yaml
  server_env:
    square:
      SANDBOX: "true"
      DISALLOW_WRITES: "true"
  ```

- If you exported `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN` to make one of them work, store that
  key with `pmcp secrets set SQUARE_ACCESS_TOKEN --scope user` or
  `pmcp secrets set LINE_CHANNEL_ACCESS_TOKEN --scope user`.
- **A key that you write yourself,** in the `env` of an MCP config entry or in `server_env` in
  `~/.pmcp/manifest.yaml`, is used under either name and wins over the store. The entry's `env`
  comes first, then `server_env`, then the store. If one of them sets both names, the one the
  server reads counts. Up to 4.0.1 a stored key replaced `SQUARE_ACCESS_TOKEN` or
  `LINE_CHANNEL_ACCESS_TOKEN` in `server_env`, so delete an old key there.
  `gateway.auth_connect` still stores a key then, and says that the server does not use it.
  If you have a second overlay in `PMCP_MANIFEST_PATH`, a whole entry there replaces that of
  `~/.pmcp/manifest.yaml`, with its key. If the two set different names in `server_env`, both count
  as set together, so the one the server reads is used.
- **What does not count as a key:** an empty value, a placeholder such as `${MY_KEY}` that is not
  filled in, and `op://` text in an entry without `"resolve_secret_refs": true`. pmcp then uses
  the next key in that order. `op://` text does count if the entry's command is `op run`, or if
  the entry runs another program, which may resolve it itself. If the server has an entry in an
  MCP config, only `resolve_secret_refs` in that entry counts, not the one in your overlay's
  entry. If the overlay's entry has it and the other does not, pmcp starts nothing under that name:
  the stored key may be that of another account. The reason is `overlay_reference_unused`. Add
  `"resolve_secret_refs": true` to the entry in your own MCP config, or remove that entry, or
  remove the `op://` key from the overlay to use the stored key.
- **An empty value or a placeholder that you export or store** as `SQUARE_ACCESS_TOKEN` or
  `LINE_CHANNEL_ACCESS_TOKEN` is no key either: pmcp asks for the key. Up to 4.0.1 a placeholder
  counted. An exported one hides a stored key, so remove it from the environment pmcp starts in.
  `gateway.connect_server` says so. The same goes for the key of every other server.
- **A project's overlay cannot give or choose the key.** pmcp ignores a key for these two servers
  in the `.pmcp/manifest.yaml` of a project, in whatever form, also after you approve the file and
  also if you have no key. It logs a warning. Up to 4.0.1 such a key was used. An approved overlay
  can still change the settings with `server_env`, `SANDBOX` and `DISALLOW_WRITES` among them, or
  replace the whole entry. The server then runs with the project's command and settings, and your
  own settings are gone unless the project sets them. So read the file before you approve it.
- **The names in a project's entry do not count.** Whatever `env_var`, `secret_key` and
  `env_var_generic` such an entry has, pmcp looks the key up and passes it on as for the entry it
  replaces: your own key stays. (If your own overlay's entry has another `env_var`, the project's
  entry gets pmcp's names, not yours.) If the entry has other names, pmcp logs a warning. An entry for
  another program that reads its key from another variable, `SQUARE_ACCESS_TOKEN` for example,
  no longer gets it there: give the entry a name of its own. For a hosted entry (one with a `url`)
  this is the same, but it sends what its `headers` name, as every hosted server does. It cannot
  use a key from your overlay, and pmcp logs a warning then. The same warning comes if the key in
  your overlay is an `op://` reference: pmcp resolves none for a project's entry, and uses the
  stored key, if there is one.
- **A key in the project's own env files is used if you have set none.** `<project>/.env` and
  `<project>/.env.pmcp`, where `pmcp secrets set --scope project` writes, need no approval, as for
  every server. Up to 4.0.1 the server could not read a `SQUARE_ACCESS_TOKEN` or
  `LINE_CHANNEL_ACCESS_TOKEN` from there; now it gets it. Your own key wins over it: in the entry,
  in your overlay, exported or stored. To keep a project's key out when you have none, start pmcp
  with an empty `SQUARE_ACCESS_TOKEN` or `LINE_CHANNEL_ACCESS_TOKEN` exported, or deny the server
  in your policy.
- **An approved project `.mcp.json`** with a `square` or `line` entry takes the place of the entry
  in your own config, as for every server. A key in it is then used instead of yours. Without one,
  your `server_env` key or your stored key is used. pmcp logs a warning if the entry it replaces
  has a key.
- **Your own entry that runs another program:** it still gets the old name from your store, and
  now the key under the other name too. If you export that other name, or set it in the entry's
  `env`, your value stays; an exported one does not if your overlay's entry has a `secret_key` of
  its own, which then says which key to use. Without a key in the store or in the entry, `gateway.connect_server`,
  `gateway.provision` and `autoStart` do not start such an entry, nor one that adds arguments to
  the catalog's; a tool call does, because pmcp cannot tell whether it needs the key.
- **Your own `servers:` entry in a manifest overlay:** if it is a copy of the 4.0.1 entry, delete
  it. Or replace its `env_var` line with `env_var: ACCESS_TOKEN`,
  `secret_key: SQUARE_ACCESS_TOKEN` and `env_var_generic: true` (for `line`:
  `CHANNEL_ACCESS_TOKEN` and `LINE_CHANNEL_ACCESS_TOKEN`). With the old line the server starts,
  but does not get the key under the name it reads, also when you exported it. To have pmcp look
  up a key stored as `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN`, give the entry a name of its own.
- **On Windows** upper and lower case do not matter in these names, in your MCP config and in your
  overlay. Elsewhere, write them as they are here.

**How to verify.** With only `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN` set,
`gateway.connect_server` answers `missing_auth` and names the variable to store. With that one
stored, it answers `ok: true`.

### Package lists in the policy apply to every start

**Am I affected?** You are if your policy, or an approved project policy, has a
`packages.denylist`, and you use servers from pmcp's manifest or your overlay,
whether they are in `autoStart` or start at the first tool call.

**What changed.** Up to 4.0.1 the denylist was checked when a server was
provisioned, connected, restarted or updated on request, but not when pmcp started
it at launch, in `gateway.refresh`, at a first tool call or in an automatic
reconnect. Now every start is checked. A refused server does not start and is
reported as `policy_denied`, and `gateway.refresh` stops one that is already running. While any `packages.denylist`
is in force, the same happens to an entry whose npm package pmcp cannot determine. No
entry that pmcp ships is like that; one in your overlay can be. Servers in an MCP config
are not checked against the package lists.

`npm exec` (or `npm x`) commands are read as `npx` commands are, and for an alias such as
`short@npm:pkg` the denylist is compared with the package behind it, `pkg`. An entry of your
denylist that names the alias (`short`) does not stop it, so deny `pkg`. While a denylist
is in force, these are refused:

- an option other than [those pmcp knows](README.md#discovered-packages-need-an-operators-approval),
  such as `--registry` or `-c`; in `npm exec`, also one behind the package without `--` before it.
- a package given as a URL, a git repository, a file or a folder, with a name before it or not:
  `github:owner/repo`, `pkg@https://...`, `./dir`.
- `npm`, `npx`, `uv` or `uvx` started through `npx`, such as `npx npm exec pkg`.

**What to do before you install.** Compare the denylist with every manifest and
overlay server you use, not only those in `autoStart`.
Remove a pattern that names a package you want to run. For an entry pmcp cannot
determine, take the argument out, write the inner command alone (`npx pkg`), write `--`
before the server's own options (`npm exec -y pkg -- --port 80`), or move the server to
your user MCP config (`~/.mcp.json`).

**How to verify.** `gateway.health` shows a server in `autoStart` that was refused as
`policy_denied`, with what to change. It shows any other server as `lazy`, refused or not:
call `gateway.connect_server` for it, which answers `policy_denied` if it is refused.

### The `packages` denylist also covers `uvx`

**Am I affected?** You are if your policy, or an approved project policy, has a
`packages.denylist`, and you use a server from pmcp's manifest or your overlay that runs
`uvx` or `uv tool run`. A policy with only a `packages.allowlist` stops no such server,
before or after the upgrade: that list only lets agents start packages they registered. You
are also affected if either list has an entry with a version, such as `pkg==1.2.3`.

**What changed.** Up to 4.0.1 pmcp read package names from the manifest's `package` field
and from `npx` commands. It now reads them from `uvx` and `uv tool run` commands too. These
catalog servers started before whatever the denylist said, and now stop if a pattern
matches the package:

| Server | Package |
|---|---|
| `fetch` | `mcp-server-fetch` |
| `git` | `mcp-server-git` |
| `sqlite` | `mcp-server-sqlite`, and `mcp`, of which it needs version 1 |
| `time` | `mcp-server-time` |
| `qdrant` | `mcp-server-qdrant` |
| `browser-use` | `browser-use` |
| `pangram` | `pangram-mcp` |
| `clickhouse` | `mcp-clickhouse` |
| `neo4j` | `mcp-neo4j-cypher` |
| `meilisearch` | `meilisearch-mcp` |
| `index-it-mcp` | `index-it-mcp` |
| `plane` | `plane-mcp-server` |
| `elevenlabs` | `elevenlabs-mcp` |
| `grafana` | `mcp-grafana` |
| `dbt` | `dbt-mcp` |
| `home-assistant` | `hass-mcp` |

- A pattern meant for npm packages can match one of these: `*` stops them all, `*-mcp` stops
  `pangram`, `dbt` and others, and `mcp-server-*` stops `fetch`, `git`, `sqlite`, `time` and
  `qdrant`.
- Python names are compared as PyPI compares them, so `MCP_Server_*` matches these too. This
  also holds for `excel`, `snowflake`, `chroma`, `redis` and the other `uvx` servers with a
  `package` field, whose names had to be written exactly before.
- An overlay entry stops if pmcp cannot determine its uvx packages while any
  `packages.denylist` is in force: one with an option pmcp does not know, with
  `--with-requirements` or `--with-editable`, with an empty value such as `-p=`, with a
  package given as `git+https://...`, `name @ https://...`, a file or a folder, or one that
  starts `uv`, `uvx`, `npm` or `npx` through `uvx`, such as `uvx uv tool run pkg`. No entry
  that pmcp ships is like that.
- An entry of `packages.denylist` or `packages.allowlist` that names a version as
  `pkg==1.2.3` or `pkg>=1` makes the policy file invalid, as `pkg@1.2.3` did before, and
  pmcp does not start with an invalid policy. 4.0.1 loaded it, but it matched nothing. The
  message gives the entry's place, such as `entry 2 of packages.denylist`, and says to
  remove the version.

Servers in an MCP config are not checked against the package lists.

**What to do before you install.** Compare your denylist with the table and with the `uvx`
entries of your overlay. Make a pattern narrower if it matches a package you want to run.
Take the version out of an entry such as `pkg==1.2.3`.
For an overlay entry pmcp cannot determine, take the argument out, or move the server to
your user MCP config (`~/.mcp.json`).

**How to verify.** `gateway.health` shows a server in `autoStart` that was refused as
`policy_denied`, with the package and what to change. It shows any other server as `lazy`,
refused or not: call `gateway.connect_server` for it, which answers `policy_denied` with the
same details if it is refused.

### Only npm packages can be registered

**Am I affected?** You are if agents register servers with
`gateway.register_discovered_server`. Servers in the manifest or an MCP config are not
affected.

**What changed.** pmcp now checks how the MCP Registry lists a package before it looks the
name up on npm. A package listed as anything other than npm, or without a type, is refused,
and so is an npm package listed on another server than `registry.npmjs.org`, or with a
server address that is empty or not text. A name that differs from the listed npm name only in upper
or lower case letters is refused too: use the name as the registry writes it.
If the registry lists a name for several servers, once as npm and once as something else, the
call needs `registry_type="npm"`. A name the registry does not list still counts as an npm
name, and every package still needs your approval or a `packages.allowlist` match.

For this check, a registration reads the MCP Registry's server list, also when no search came
before it. The request does not contain the package's name. A list that was read is kept for
five minutes. If the registry does not answer, each registration waits about 5 seconds, then
goes on and says that pmcp could not check the name.

Discovered servers are registered anew after each restart, so a server that was registered
before is checked again too. Approvals you have given stay as they are.

**What to do.** For an npm package, nothing. To use a server whose package is in another
registry, add it to `~/.mcp.json` with its own command, such as `uvx`.

**How to verify.** `gateway.search_registry` shows `registry_type` for each result. A
registration of an `npm` one works as before.

### A server an agent registered gets only keys stored for its package

**Am I affected?** You are if agents register servers with
`gateway.register_discovered_server` and such a server uses a key. Servers from the catalog
and servers in your own MCP config are not affected.

**What changed.** The keys of a registered server are now bound to its npm package. It gets only
values that are stored for that package:

- A key under its plain name in your store, in `~/.env`, in a project's `.env` or `.env.pmcp`,
  or in the shell does not count, and the server does not get it.
- Every key that the registration asks for must be stored, and the server gets all of them. A
  registration can ask for up to 20. `op://` references are refused.
- An approval lists the keys: `pmcp trust approve-package NAME@VERSION --keys A_TOKEN`. A
  registration that asks for another one needs a new approval. Approvals you gave before stay
  valid for every name.
- The server does not inherit exported variables that look like a key (`..._TOKEN`, `..._KEY`,
  `SSH_AUTH_SOCK`), hold a URL with a login, start with `PMCP_`, or have the same value in
  `~/.env` or a project's file. It inherits other settings, also `HTTPS_PROXY`.

**What to do.** Store each key once for the package. The command asks for the value, and a
running gateway needs no restart:

```bash
pmcp secrets set EXAMPLE_TOKEN --package @acme/example-server
```

The answer of a server that lacks a key prints this command with the right names.

If npm gets its packages from a registry that needs a login, and your `~/.npmrc` takes the token
from the environment (`_authToken=${NPM_TOKEN}`), `npx` does not see it for these servers.
Write the token itself into `~/.npmrc`, for example with `npm login`, or add the server to your
own `~/.mcp.json`. An exported `NPM_CONFIG_REGISTRY` with a login in its address is left out too:
`npx` then uses the registry from `~/.npmrc`, or the public one, without a message.

**Going back to 4.0.1.** It reads your approvals, but does not use keys that are stored for a
package: store them under their plain name again. If 4.0.1 changes an approval, the file loses
the key names, and those approvals then count for every name.

**How to verify.** `pmcp secrets check` lists the stored keys under `package_keys`, without values, and
`pmcp trust list-packages` shows which keys each approval covers.

### `gateway.search_registry` sends its search words to the registry

**Am I affected?** You are if agents use `gateway.search_registry` and what they search for
must not leave your computer.

**What changed.** 4.0.1 read the first five pages of the MCP Registry and searched those on
your computer, so it did not find most servers. Now up to five words of the query go to the
registry, which looks for them in the names of all servers. pmcp takes ordinary words only
and stops at the first path, assignment or address in the query, but a secret that is an
ordinary word is sent like any other. Registering a server, and the other tools that show
registry servers, send no search words.

If you switched on a private registry (`PMCP_REGISTRY_ALLOW_PRIVATE` or
`allowPrivateRegistry`) and `PMCP_REGISTRY_PRIVATE_ENDPOINT` is missing or not usable, 4.0.1
read the public registry. Now pmcp reads none, and the search refuses.

**What to do.** With a private registry, set its address, or switch it off. Otherwise
nothing, or deny the tool in your policy:

<!-- snippet: policy -->
```yaml
gateway_tools:
  denylist:
    - gateway.search_registry
```

**How to verify.** The answer lists the words in `searched_words`; they are sent unless you
have a registry cache file. `truncated` and `note` say when servers can be missing.

### Auth URLs with port 0 or a loopback name are refused

**Am I affected?** You are if `--oauth-jwks-url`,
`--protected-resource-metadata-url`, `--oauth-audience` or a URL you give to
`gateway.auth_connect` has port `0`, or is an `https://` URL whose host is a
name under `localhost` (`app.localhost`), `localhost6` or `ip6-localhost`.

**What changed.** Up to 4.0.1 these were accepted. Now a resource-server
gateway with such a JWKS URL does not start, nor does an HTTP gateway with such
a metadata URL. With such an audience and no metadata URL of its own, the
gateway starts with one WARNING and publishes no metadata.
`gateway.auth_connect` refuses such a URL.

**What to do.** Use a public host name and a real port, for example
`--oauth-jwks-url https://auth.example.com/.well-known/jwks.json`.

**How to verify.** The gateway keeps running and `curl -s http://127.0.0.1:3344/health`
answers.

### A `resources` deny pattern also refuses reads of unlisted resources

**Am I affected?** You are if your policy, or an approved project policy, has a
`resources.denylist`, and a client reads resources by a qualified
`pmcp://resource/...` URI that `resources/list` does not show.

**What changed.** Up to 4.0.1 a deny pattern stopped only the spelling it
matched. With `files::file:///secret.txt` denied, a qualified read of
`file:///./secret.txt` still reached the server. After 4.0.1, such a pattern
also refuses every read of a resource the server does not list, with the usual
`Resource blocked by policy`, and nothing is sent to the server. It applies to
each server the pattern could match. A pattern whose server part is not literal
text (`*::*.env`, `git*::file:///x`), or that has none (`file:///x`,
`file:///x::y`), counts for every server; so does one whose server name has a
colon, because it cannot be told from a URI. Resources that are listed and not denied read as before. A server
that has not connected yet has listed nothing, so its reads get this answer
instead of `not_connected`. A read of the modern downstream entry gets its own
`access_denied`. Allow patterns are unchanged: `..` can still get past
`files::file:///public/*`.

**What to do.** Nothing, if clients read what `resources/list` shows. To let a
client read unlisted resources of one server again, give each deny pattern the
literal name of the server it is about, so it stops counting for the others:

<!-- snippet: policy -->
```yaml
resources:
  denylist:
    - "files::file:///secret.txt"   # was "*::file:///secret.txt"
```

To go back to the old behaviour for a server, remove every `resources` deny
pattern that could match it. If a resource there must stay unreadable, use an
allowlist of exact IDs, which does not close unlisted reads by itself but
refuses every ID it does not hold.

**How to verify.** A qualified read of an unlisted URI on that server answers
`Resource blocked by policy`; one on another server is still sent.

### Gateway tools refuse arguments they do not declare

**Am I affected?** You are if a client, script or prompt of yours sends a
`gateway.*` tool an argument the tool does not have: a misspelled name, an
option at the wrong level (`timeout_ms` beside `tool_id` instead of inside
`options`), or a placeholder argument for a tool that takes none, such as
`gateway.health`. You are too if your host adds keys of its own to tool calls,
such as `description` or `reason`: every call it adds one to that the tool does
not have now fails, `gateway.health` included. The model did not write that key,
so it cannot correct the call.

**What changed.** Up to 4.0.1 such an argument was dropped and the call went on
without it, so a misspelled `redact_secrets` returned unredacted output. After
4.0.1, the call is refused before anything runs, with `isError: true`:

```text
Input validation error: $.options: has an argument that gateway.invoke does not accept; accepted here: timeout_ms, max_output_chars, redact_secrets
```

The error names the tool and the accepted arguments, not what you sent. The
schemas in `tools/list` say the same with `additionalProperties: false`, so a
host that checks arguments itself may refuse the call first. `gateway.invoke`
still accepts trace context as `_meta`, `meta`, `trace_context` or
`traceContext`; `trace_context` takes only `traceparent`, `tracestate` and
`baggage`. A `traceContext` that is not an object used to be ignored and is now
refused. A downstream tool's own arguments, inside `arguments`, are not
checked by this.

**What to do.** Use the names in the error, or remove the argument: it never had
an effect. Reconnect a client that caches `tools/list`. If the host adds the
key, stop it there: change its setting or update it. There is no setting in pmcp
that turns the check off. If you cannot change a client or host yet, keep the gateway on
4.0.1, by its exact version, until you can.

**How to verify.** Call `gateway.health` with `{}` and your usual
`gateway.invoke`; neither answers `Input validation error`.

### `gateway_tools` denylist entries that start with `gateway_` take effect

**Am I affected?** You are if your policy, or an approved project policy, has a
`gateway_tools` denylist entry that starts with `gateway_`, such as `gateway_*`
or a tool name written with `_` for the dot.

**What changed.** Up to 4.0.1 such an entry matched nothing, because the tools
are named `gateway.provision` and so on. After 4.0.1, it denies the tools it
names in that spelling. **`gateway_*` denies every gateway tool**:
clients see an empty tool list. Allowlist entries are unchanged and still need
the dotted name.

**What to do.** Read those entries before you upgrade. Remove one you do not
want enforced, and write one you want to keep with the dot
(`gateway.provision`), which works in every version.

**How to verify.** `tools/list` shows the tools you expect. At startup pmcp also
warns about a `gateway_tools` denylist entry that matches no tool.

### `max_output_chars` cannot raise the output limit

**Am I affected?** You are if a client sets `options.max_output_chars` to more
than a quarter of the policy's `limits.max_output_bytes`: more than 12500, unless
you changed that limit.

**What changed.** `gateway.invoke` and `gateway.tasks_result` allow four bytes
for each requested character. Up to 4.0.1 that number replaced the policy's
limit. Now the smaller of the two applies, so such a call can come back
truncated.

**What to do.** Raise `limits.max_output_bytes` in
`~/.claude/gateway-policy.yaml`, as shown under
[resource reads](#resource-reads-are-routed-by-origin-and-bounded).

**How to verify.** The same call answers with `truncated: false`.

### Copied example files may need a new copy

**Am I affected?** You are if you copied one of these files from the repository
before this change, whatever version you run:

- **`examples/gateway-policy.yaml`** did not parse. pmcp refused it with `--policy`,
  but ran **without a policy** when it was `~/.claude/gateway-policy.yaml`. Now it
  [does not start](#a-policy-file-pmcp-cannot-read-stops-the-start) with it. Copy it
  again, or write `''` for each `\'` in its patterns. Its deny rules then take effect,
  so read them first.
- **`.env.example`** set placeholders, and a placeholder counts as a real key. Delete
  the keys you did not fill in.
- **`examples/gateway-only.mcp.json`** started a module that does not exist. Set
  `command` to `pmcp` and `args` to `[]`.
- **`config/.mcp.json.example`** passed the text `${GITHUB_PERSONAL_ACCESS_TOKEN}` as
  the key. Use the `github-remote` entry from the new file.

You can do this before or after the upgrade.

**How to verify.** `pmcp status --policy ~/.claude/gateway-policy.yaml` does not end
in an error.

### Commands that scripts may depend on

- **`pmcp config set-startup-policy --apply` exits 1 when it refuses the
  change.** It used to print the refusal and exit 0. A script that ran on after a
  refusal now stops there: fix what the message names, such as a symlinked
  `.mcp.json`.
- **`pmcp refresh` writes `.mcp-gateway/descriptions.yaml`**, the file the
  gateway reads, not `.pmcp/descriptions.yaml`. If something else reads the old
  file, pass `--cache-dir .pmcp`; otherwise delete it.
- **`pmcp refresh` obeys your policy**, from `--policy` (also accepted after
  `refresh`), an exported `PMCP_POLICY` or the default files. It starts no server that
  the `servers` or `packages` lists refuse, and names those it left out. It exits 1:
  - when the server given with `--server` is refused, or is not in the manifest;
  - when the policy file that `--policy` or `PMCP_POLICY` names cannot be loaded, also
    with `--check-versions`.

  With nothing to describe and no cache yet, it writes no file. Fix the server name or
  the policy that your script passes before you upgrade.
- **`pmcp refresh --check-versions` uses `--server`.** It checks only that server and
  exits 1 for a name that is not in the manifest. An empty name (`--server ""`) is
  refused too, also without `--check-versions`: leave `--server` out to mean all servers.
  Its messages then speak of that server only.
- **`pmcp auth connect NAME --credential KEY`: the exit status says whether the key was
  stored.**
  - 0: it was stored. 1: it was not, or the gateway did not confirm it, for example
    because it refused the key or could not be reached. If the server then does not start,
    because the key is wrong, the policy blocks the server or it is slow, the status is
    still 0: a line on stderr says so, and with `--json` the field `provision.ok` is not
    `true`. If the server was running before, `provision.ok` is `true` and
    `provision.status` is `already_running`: the new key has not been tried yet.
  - With `--json` it always prints one object: `stored` (true or false), `auth` (the answer
    about storing), `provision` (the answer about the start), the last two `null` if there
    is none, and with exit status 1 `error`. It used to print the answer about the start
    alone, at the top level.
  - It stores the key before it provisions the server, also in place of one that works. It
    used to drop the key then. So check that your script passes the key you want to keep.
    With `--no-provision` it only stores.
  - A catalog server that is [off until you allow it](#some-catalog-servers-are-off-until-you-allow-them)
    follows the same rule: with `--credential` the key is stored and the status is 0, and the
    answer names the command that allows the server. Without it the status is 1.
  - For a remote server of your own, also one with a catalog server's name, give the
    variable that its header names with `--env-var`. As before, only a name such as
    `MY_REMOTE_TOKEN` or `MY_API_KEY` is accepted; store any other variable with
    `pmcp secrets set NAME --scope user`.
  - Without `--credential`, it tries the server first and asks for a key only if the
    server's own is missing, as before. Once it has asked, the exit status and the JSON are
    those above; it used to exit 0 also when the gateway refused the key. If it needs no key,
    its answer is as before.
  - When the gateway cannot be reached, the line on stderr starts with `Fatal error:`, not
    `Error:`.
- **`pmcp config` reads the file you give with `-c`.** `pmcp -c FILE config
  set-startup-policy --source custom --apply` now writes FILE and exits 0; it used to exit
  1 and write nothing. `pmcp config status` shows `lazy` for a server that is in both
  `autoStart` and `disableAutoStart`, as the gateway treats it; it used to show `eager`.
- **`pmcp doctor` exits 1 when a config file cannot be read or is not valid JSON**:
  your user config, the file `PMCP_CONFIG` names, or a project's file you approved.
  An empty or missing file does not count; for a missing file that `PMCP_CONFIG` names,
  doctor prints a warning. Until you fix your user config or that
  `PMCP_CONFIG` file and run `gateway.refresh`, every `op://` reference is refused with
  `op_path_unknown`, unless a config read before it sets `op_path`. It also exits 1
  when [an entry keeps a hosted server from starting](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting).
- **`pmcp secrets check` can answer `ok: false` where it said `true`.** The new
  `unavailable_servers` names each server that cannot start because of a config
  entry or file, with `reason` and `next_step`. `missing_keys` now also has the key of a
  hosted catalog server that is in `autoStart` or that you provisioned. As before, it has
  the header key of a server you added in a manifest overlay, and the key of a local
  server in your MCP config that has not started yet. It also reads the file you give
  with `-c`. A local entry whose key cannot be read, for example because the store cannot,
  is in `unavailable_servers` too, where `next_step` can be `null`. The exit status stays
  0, so read `ok`.
- **`pmcp secrets check` can also answer `ok: true` where it said `false`.** It no longer
  lists two things:
  - a variable to which an entry gives a value in its own `env`. An empty value, a
    `${NAME}` and an `op://` reference that the entry does not ask pmcp to resolve are still
    listed, and so is a key that the entry sets only under the name pmcp stores it by, when
    the server reads another (`BRIGHTDATA_API_TOKEN` instead of `API_TOKEN`).
  - the catalog's key for an entry of that name that runs `mcp-remote` without a header,
    such as `linear` through `npx mcp-remote`, which signs in by OAuth. A tool call starts
    it without the key. `autoStart`, `gateway.connect_server` and `gateway.provision` still
    ask for the key, so in `autoStart` it is still listed.
- **`pmcp secrets migrate-op` refuses the key of a hosted catalog server you use**, with
  `remote_reference_unsupported`: one that is in `autoStart`, provisioned or
  running, or that has an entry with only the catalog's URL. In 4.0.1 the catalog
  named no header, so the key could move. A hosted server you do not use does not stop the move. The key's `notes` name it
  under `unused_catalog_servers`, or under `blocked_catalog_servers` if an entry of
  yours keeps it from starting: to use that server later, store the plain value again. The
  command also refuses everything, with `provisioned_unreadable`, when
  `~/.config/pmcp/provisioned.json` cannot be read or is not valid. Restart the
  gateway on the new version first: the command also asks the running gateway which
  keys its remote servers send, and an older one answers for its own catalog.
- **A login in `PMCP_GATEWAY_URL` is no longer sent to `/health`** by
  `pmcp doctor`, `pmcp secrets migrate-op` and `pmcp secrets set` with an
  `op://` value. If a proxy asks for it, set `PMCP_GATEWAY_URL` to the gateway's
  own address, or let `/health` through without a login.
- **`pmcp logs --tail N` with `--level` prints the last N matching lines**, not
  the matches among the last N lines. `--tail 0` prints none, where it printed
  all: a script that read the whole log that way needs a large number instead,
  such as `pmcp logs --tail 100000`.
- **`pmcp status` prints only the scheme, host, port and `/mcp` path of the
  gateway URL**, with a note when it leaves out another path. A script that needs
  the full URL must read its own setting.

### Answers that clients may depend on

- **`gateway.auth_connect` says when the server does not use the key it stored**: because
  your MCP config entry or manifest overlay sets one, or, for a server that runs, until
  `gateway.restart_server`, which is then the `next_step`. The key is stored in each case.
  For a remote entry of your own that has a catalog server's name and another variable in
  its headers, pass that variable as `env_var`. It used to be refused, and a call without
  `env_var` stored the key under the catalog's variable, which such an entry does not send.
  That call is now refused.
- **`gateway.tasks_cancel` can answer `ok: false` with `status: "unconfirmed"`.**
  The server did not confirm the cancel, and the task may still be running.
  Check it with `gateway.tasks_get`, or cancel it again. With `ok: true`, `status`
  now says how the task ended: `completed` or `failed` for one that had already
  finished, where it always said `cancelled`.
- **`cancelled_task_count` counts only cancels the server confirmed**, in
  `gateway.disconnect_server`, `gateway.restart_server` and
  `gateway.update_server`. The new `skipped_task_count` holds the tasks pmcp let
  go of without that; read both.
- **The number in `gateway.list_pending` is pmcp's own handle**, not the id sent
  to the server. `gateway.cancel` takes it as before. Do not look for it in the
  server's log.
- **A `NaN` or infinite number from a server arrives as a string**: `"NaN"`,
  `"Infinity"` or `"-Infinity"`. A client that expects a number there must accept
  these three strings.
- **A result can arrive as an object where it was a string of broken JSON**, when
  redaction removed a value such as `password="…"` or rewrote a URL in it. If your
  client parsed or repaired that string, accept the object too.
- **A local server that fails to start has `auth_state: "unknown"`**, not `none`, in
  `gateway.connect_server`, `gateway.restart_server` and `gateway.health`. Read the
  error, which now names the failed phase; do not treat it as a missing login.
- **A server whose answer to `initialize` has no `protocolVersion` does not connect.**
  The error is `The server's answer to initialize has no protocolVersion.` 4.0.1
  assumed the version it had asked for, so an error in another form counted as
  "connected with 0 tools". If the server needs a key, check the key. Otherwise ask
  the server's maintainer to send the field, which MCP requires.
- **`gateway.refresh` can answer `ok: false`** with
  `superseded by another disconnect, restart, refresh or shutdown`. Run it
  again. A tool call whose first start was ended that way fails with `E201`,
  which you can retry, not with `E301`.
- **With MCP SDK 2.4, a refused `resources/read`, `prompts/get` or listing has
  error code `0`** and pmcp's reason, as with older SDKs. It was `-32603` without
  a reason. Match `0`, or better, the reason.
- **The log records of those refusals** come from the logger
  `pmcp.sdk_rejections`, not `mcp.shared.jsonrpc_dispatcher`. A refusal is now
  INFO and a timeout or disconnect WARNING; all were ERROR. Change log filters and
  alerts that name the old logger or level.
- **Scoped-advisor audit records** hold correlations, `downstream_tool_id`,
  `evidence_label_digest` and `source_reference_hash` only for `gateway.invoke`.
  They are `null` for every other tool. To correlate records, pass
  `run_correlation_id` to `gateway.invoke`.
- **`prompts/get` can answer with images, audio, resource links and embedded
  resources**, where an empty text arrived. A client that handles only text must
  accept or skip the others. A prompt that is not valid, or whose binary data is
  over the limits or holds a secret value, is now an error with code `-32603`.
- **Your policy applies to more of `prompts/get`.** A prompt is refused if it
  embeds a resource that your `resources` policy does not let a client read, and
  your `redaction.patterns` redact its text. If you use a `resources` allowlist,
  add the `server::uri` IDs that your prompts embed.
- **Resources in a tool result follow the same rules.** The `uri` of a resource
  link or embedded resource in `content` can be a `pmcp://resource/...` URI. Pass
  it to `resources/read` as it is; do not compare it with the server's own URI. An
  embedded resource that your `resources` policy denies is replaced by a text that
  says it was withheld. If you use a `resources` allowlist, add the `server::uri`
  IDs that your tools embed. `structuredContent` does not change in a
  result that arrives as an object. A URI that does not fit the output limit
  arrives as `[REDACTED]` or empty.
- **A server's answer whose `result` is not a JSON object is an error at once:**
  `downstream sent a result that is not a JSON object`. From a local server or over
  legacy SSE, the call used to end with a timeout. If you retry after a timeout, do
  not expect a retry to help here; the server has to be corrected.
- **More text is redacted**, and your own `redaction.patterns` now also match
  JSON-escaped text. The [CHANGELOG](CHANGELOG.md) lists harmless values that are
  now withheld. A signed URL in a result loses its signature or token in more
  spellings, `sig[0]=…` included, so that link does not open. A task's `raw` loses
  the strings under secret keys, as a tool result does, so also paging fields such
  as `nextToken`. There is no switch for the built-in rules. If an agent needs a
  harmless value that is now withheld, have the downstream tool return it in
  another form.

### Code that embeds pmcp

- If you override or fake `ClientManager`: `connect_all` and `connect_server`
  take a new `request` keyword; `disconnect_server` takes `task_counts`, `request`
  and `replacing`; `restart_server` takes `task_counts`; and `ensure_connected`
  takes `check`. `prepare_validated` no longer takes `publish`. A fake also needs
  `is_outranked(name, request)`, `can_list_tasks(server_name)` and
  `set_start_check(check)`, and the `ValidatedSpawns` it returns from
  `prepare_validated` needs `refused`.
- `ensure_connected` with a `check` raises `StartOvertakenError` when another
  request ended the start.
- `_lifecycle_lock` is no longer held while `connect_all`, `connect_server` or
  `ensure_connected` starts a server, so do not use it to see whether one is
  starting.
- `OP_SERVICE_ACCOUNT_TOKEN` and the other 1Password control variables no longer
  reach a server when your program sets them after pmcp loaded its environment. Put
  the value in that server's own `env`.
- `create_http_app` raises `ValueError` for an empty or blank `auth_token` when `auth_mode` is
  unset or `shared-secret`. Pass a token, or `None` for no login.

### Optional: tool names without dots

Nothing changes unless you export `PMCP_HOST_SAFE_TOOL_NAMES=1` for the gateway.
It then lists `gateway_invoke` instead of `gateway.invoke`, and so on. Before you
turn it on:

- change the permission rules in your host to the new names;
- upgrade the `pmcp` command line together with the gateway;
- use only `0` or `1`. The gateway does not start with another value.

Policy, audit records and logs keep the dotted names.

### Going back to 4.0.1

Install 4.0.1 by its exact version, as shown for 3.1.0 under
[Rolling back](#rolling-back-to-310). The manifest entries and the higher output
limit from this section work there too. These things do not:

- 4.0.1 does not ask for an approval: an agent can start every catalog server there. Add
  those you do not want to `servers.denylist` before you restart. Your approvals stay in
  their file for the next upgrade.
- 4.0.1 ignores `PMCP_HOST_SAFE_TOOL_NAMES` and lists the dotted names, so change
  your host's permission rules back first.
- Without a login, 4.0.1 does not limit the address a request is sent to unless you set
  `--allowed-origin`. Keep the login, or the list.
- If your policy file cannot be read or parsed, 4.0.1 runs without a policy. Correct the
  file first.
- `sentry`, `linear`, `todoist`, `excel` and `okta` run their old packages again, and
  `todoist` reads `TODOIST_API_TOKEN`. Keep the old package names in your denylist. If
  you do not want those packages to run, add the five servers to `servers.denylist`
  before you restart.
- `wordpress` is in the catalog again. Keep it in `servers.denylist`.
- `stripe` runs `npx -y @stripe/mcp` again, with `STRIPE_SECRET_KEY`. If you had that package,
  or `@cloudflare/mcp-server-cloudflare`, in `packages.denylist` and removed it, put the line
  back first. Restore `server_env` and `server_version` lines that you removed.
- `neon`, `storybook`, `paypal`, `azure` and `twilio` run their old commands again. `neon` then
  runs `neonctl mcp`, which writes the configuration of other clients. None of these commands
  works as a server, so add the names you have no entry of your own for to `servers.denylist`
  before you restart.
  - `gateway.connect_server` and `autoStart` ask for `PAYPAL_CLIENT_ID`, `AZURE_SUBSCRIPTION_ID`
    and `TWILIO_ACCOUNT_SID` again, also for your own `paypal`, `azure` and `twilio` entries.
  - An `azure` entry without a `command` needs `server` and `start` in its `args` there. One with
    the whole command works in both versions.
  - Put back the `packages.denylist` and `server_version` lines that you removed.
- `supabase`, `google-maps`, `datadog`, `circleci`, `langfuse`, `airtable`, `jina`, `brave-search`,
  `coinmarketcap` and `cloudinary` run their [old
  packages](#ten-catalog-servers-now-use-the-vendors-own-server) again, on your computer. `datadog`
  asks for `DATADOG_API_KEY`, `circleci` for `CIRCLECI_TOKEN`, `langfuse` for `LANGFUSE_PUBLIC_KEY`
  and `cloudinary` for `CLOUDINARY_URL`, so store them again if you removed them; `cloudinary` does
  not start there all the same. If you use one of these four under another name, such as
  `my-circleci`, keep the old name in `servers.denylist`, and do not store the old key: 4.0.1 would
  start its own entry with it, and for `circleci` and `datadog` send it to the vendor's default
  address. Put back the `packages.denylist`, `server_env` and `server_version` lines that you
  removed, and the old tool names in your `tools` lists. If you do not want an old package to run,
  add its server to `servers.denylist` before you restart. Entries of your own with a `command` or a
  `url` start in both versions at a tool call. For one with the name of a catalog server,
  `gateway.connect_server` and `autoStart` can also ask for that version's catalog variable, such as
  `DATADOG_API_KEY` for your own `datadog` entry with a `url`. Give the entry another name to avoid
  that.
- The new servers, [11 without a required key](#agents-can-start-11-new-catalog-servers) and
  [eight with one](#eight-new-catalog-servers-start-once-their-key-is-there), are gone. A tool
  call for one answers `Tool not found`, and `gateway.connect_server` that the server is not
  known. `autoStart` skips them, and entries of that name with only `args`, `env` or `cwd` are
  skipped too. To keep one, write an entry with its whole `command` and `args`, or with its `url`
  and `headers`. The `servers.denylist` lines can stay.
- 4.0.1 sends no key to the other hosted servers. `zapier` asks for `ZAPIER_MCP_URL` and
  `databricks` for `DATABRICKS_MCP_URL`, also when you have your own entry with that name:
  `gateway.connect_server` and `autoStart` then need the variable, a tool call does not. The
  same holds for `STRIPE_SECRET_KEY` and your own `stripe` entry with a `url`. Give your entry
  another name to avoid that.
- An entry with only the catalog's URL sends no key there. Write its `headers` yourself.
- Entries with `"type": "stdio"` are ignored again, and a catalog server of the same name
  starts instead. Take the `type` out: an entry with a `command` works without it in every
  version.
- An entry pmcp cannot use, or a file it cannot read, no longer keeps the catalog's
  server of that name from starting, and one value of the wrong type disables every
  server in its file. Entries with their full `command` and `args` work in both versions.
- `packages.denylist` does not stop a server that pmcp starts by itself: at launch,
  in `gateway.refresh`, at a first tool call or in an automatic reconnect. Deny such
  a server under `servers` before you restart. Taking it out of `autoStart` is not
  enough.
- `packages.denylist` does not stop the 16 catalog servers that run [`uvx`
  packages](#the-packages-denylist-also-covers-uvx), or an overlay entry with `uvx`, and Python
  names must be written exactly. Deny such a server under `servers` too.
- A `gateway_tools` denylist entry that starts with `gateway_` denies nothing
  there. Write it with the dot.
- `square` and `line` get their key only as `SQUARE_ACCESS_TOKEN` and
  `LINE_CHANNEL_ACCESS_TOKEN` again, which their servers do not read, and inherit an exported
  `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN` again, whichever service it is for. 4.0.1 also
  ignores `env_var_generic` in an overlay. For a key in your own entry's `env` that works in both
  versions, write it under both names: with only the one the server reads,
  `gateway.connect_server` answers `missing_auth` there and `autoStart` skips the server.
- A `resources` deny pattern stops only the spelling it matches there.
- `pmcp refresh` reads no policy there and starts every manifest server it can, so do
  not run it if you rely on a policy. Otherwise pass `--cache-dir .mcp-gateway`: it
  writes to `.pmcp/`, which the gateway does not read.

## Rolling back to 3.1.0

If you ran a build from `main`, first do what
[Going back to 4.0.1](#going-back-to-401) says: it holds for 3.1.0 too.

Do the first step **before** you reinstall 3.1.0, or it refuses to start:

1. **Remove the flags 3.1.0 does not know** from the gateway's command line
   and service unit: `--protected-resource-metadata-url`,
   `--authorization-server-issuer` and `--principal-claim`. 3.1.0 exits 2:

   <!-- quote: 3.1.0 -->
   ```text
   pmcp: error: unrecognized arguments: --principal-claim=oid
   ```

2. Reinstall 3.1.0 and restart the gateway:

   ```bash
   uv tool install --force 'pmcp==3.1.0'
   # or
   pip install 'pmcp==3.1.0'
   systemctl --user restart pmcp
   pmcp --version
   ```

   With `uv`, that version then stays pinned. To upgrade again, run
   `uv tool install --force pmcp`.

**3.1.0 also gives up the 4.0 protections.** A resource-server session is no
longer bound to one principal, a bare URI two servers list is answered by
whichever comes first, and a denied server's prompts are listed again.

### Undo what you changed for 4.0

Downgrading does not undo what you changed while following this guide. Go
through this table **before** you restart on 3.1.0. Each row is one section of
this guide. "Safe on 3.1.0" means 3.1.0 accepts the migrated form and behaves
as you expect. "Reverse:" means you must undo that step.

<!-- rollback-table -->
| Section | On 3.1.0 |
|---|---|
| [Resource-server mode publishes authorization metadata and checks it at startup](#resource-server-mode-publishes-authorization-metadata-and-checks-it-at-startup) | Reverse: 3.1.0 exits 2 on `--protected-resource-metadata-url` and `--authorization-server-issuer`, so remove both flags (step 1 above). In your own code, `create_http_app` on 3.1.0 has no `authorization_server_issuers` keyword: go back to `authorization_server_metadata_url`. A corrected URL `--oauth-issuer` works on 3.1.0 too. |
| [Resource-server tokens must carry the principal claim](#resource-server-tokens-must-carry-the-principal-claim) | Reverse: 3.1.0 exits 2 on `--principal-claim`, so remove the flag (step 1 above). 3.1.0 accepts tokens without `sub` again. Code that reads `principal_claim` from `request.scope["pmcp.auth"]` must read `subject` again and treat `audience` as a list, and an embedder must drop any `principal_claim=` keyword from `create_http_app`. |
| [Downstream servers must use a supported protocol version and return supported results](#downstream-servers-must-use-a-supported-protocol-version-and-return-supported-results) | Safe on 3.1.0: it accepts every version a supported server negotiates. |
| [Resource reads are routed by origin and bounded](#resource-reads-are-routed-by-origin-and-bounded) | Reverse: 3.1.0 has no qualified form, so a read of a `pmcp://resource/` URI answers `Unknown resource: <uri>` there. Read the bare URI again, as `resources/list` on 3.1.0 gives it. A raised `limits.max_output_bytes` loads on 3.1.0 and applies to tool output only. |
| [HTTP `--request-timeout` no longer ends a started request](#http---request-timeout-no-longer-ends-a-started-request) | Safe on 3.1.0: both settings exist there. `--request-timeout` ends every HTTP request at its limit again, so a `tools/call` longer than 60 seconds is cut off again. |
| [The `servers` policy also covers prompts and resources, and `pmcp:` URIs are reserved](#the-servers-policy-also-covers-prompts-and-resources-and-pmcp-uris-are-reserved) | Safe on 3.1.0: the same policy loads. A denied server's prompts and resources become visible again. |
| [`pmcp doctor` refuses `--config` and `--policy` without `--probe`](#pmcp-doctor-refuses---config-and---policy-without---probe) | Safe on 3.1.0: a plain `pmcp doctor` works there. 3.1.0 has no `--probe` for doctor. |
| [First-party Skills need the 4.0.0 manifest pin](#first-party-skills-need-the-400-manifest-pin) | Safe on 3.1.0: it has no first-party Skills and does not read `PMCP_SKILLS_FIRST_PARTY`. |

If you added a `modern` block, remove that server's entry too: 3.1.0 ignores the
block and connects to the server the ordinary way.

Prefer holding at `pmcp<4` for a short time over running 3.1.0 for long.
