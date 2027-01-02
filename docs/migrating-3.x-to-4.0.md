# Upgrading from 3.x to 4.0

> **Archived guide.** This is the 3.x → 4.0 upgrade guide, with short notes where
> 5.0.0 changed something. To upgrade from 4.x, read
> [MIGRATING.md](../MIGRATING.md): it has the guides for 5.0, 6.0, 7.0, 7.1, 8.0, 8.1,
> 8.2 and 9.0.

pmcp 4.0.0 is a major release because it refuses some things 3.1.0 accepted.
Most of them affect only a gateway that serves HTTP in resource-server mode
(`--auth-mode resource-server`). Such a gateway can refuse to start, or refuse
tokens it used to accept, until you change one setting. The rest change what
downstream servers, resource reads and long HTTP requests are allowed to do.

This guide has a section for every item in the CHANGELOG's *Upgrade notes* for
4.0.0, in the same order. Each breaking change answers four questions: **Am I affected?**,
**What changed**, **What to do**, and **How to verify**. The
[CHANGELOG](../CHANGELOG.md) has the full detail.

Examples use `~` for your home directory. A gateway started by a systemd user
service writes its log to `~/.pmcp/logs/gateway.log`; one started from a
checkout writes it to `.pmcp/logs/gateway.log` there.

## Which steps apply to you

| You run now | Read and do, in this order |
|---|---|
| 2.x | The archived [2.x → 3.0 guide](migrating-2.x-to-3.0.md), then the row for 3.1.0 |
| 3.0.x | [From 3.0.x: what 3.1.0 changed](#from-30x-what-310-changed), then the row for 3.1.0 |
| 3.1.0 | [Breaking changes](#breaking-changes), then the [Upgrade checklist](#upgrade-checklist) |
| 4.0.0 or 4.0.1 | Not this guide: go on with [MIGRATING.md](../MIGRATING.md) |

You can also go from 3.1.0 to the newest version in one step. Then change the settings
that this guide and the guides in [MIGRATING.md](../MIGRATING.md) name before you
install, and follow the checklists there.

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
   - install in step 3, add the flags to the service, and only then restart.

3. **Install the new version.** Use whichever matches how you installed pmcp:

   ```bash
   uv tool install --force 'pmcp>=4,<5'
   # or
   pip install 'pmcp>=4,<5'
   ```

   Don't use `pmcp upgrade`, `uv tool upgrade pmcp` or
   `pip install --upgrade pmcp` for this step: they can install a later version, or stay below
   4.0 if you installed with a limit such as `'pmcp>=3,<4'`.

   To stay on 3.x for now, use `uv tool install --force 'pmcp<4'` or
   `pip install 'pmcp<4'`, and pin `pmcp<4` in any requirements file or
   lockfile that installs pmcp.

4. **Restart the gateway**, with `systemctl --user restart pmcp`.
   Check that `pmcp --version` prints `pmcp 4.0.1`. Its predecessor 4.0.0 does not
   start on Python 3.14.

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

7. When 4.x works, read [MIGRATING.md](../MIGRATING.md) to go on. With `uv`,
   `pmcp upgrade` stays on 4.x until you lift the limit from step 3; that guide says
   how.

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
  [Steps](migrating-2.x-to-3.0.md#1password-secret-references-optional).
- **Writing the user store takes a lock**, `pmcp.env.lock`, beside
  `~/.config/pmcp/pmcp.env`. `pmcp secrets set` and `gateway.auth_connect`
  refuse if that name is a link, a directory or another user's file.
  [Steps](migrating-2.x-to-3.0.md#1password-secret-references-optional).
- **A user store that cannot be read stops the servers that need it.** They
  report `credential_unavailable` instead of starting without a key. Run
  `chmod 600 ~/.config/pmcp/pmcp.env`, then `pmcp doctor`.
- **A rotated or deleted key counts at the server's next restart**, without a
  gateway restart, and `gateway.auth_connect` no longer replaces a value from
  your shell or `~/.env`.
  [Steps](migrating-2.x-to-3.0.md#a-rotated-user-store-key-is-used-at-the-next-server-restart).
- **`certifi` must be 2026.10.19 or later.** Raise an older pin. A client that
  lists every `auth_state` value also needs the new `credential_rejected`.
  [Steps](migrating-2.x-to-3.0.md#bright-datas-key-is-checked-with-the-provider).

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
one; from 5.0.0 on it [does not connect](../MIGRATING.md#answers-that-clients-may-depend-on) either.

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
  Being absent from `resources/list` does not protect a resource. From 5.0.0
  on, a `resources` deny pattern closes such reads: see
  [the 5.0 guide](../MIGRATING.md#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources).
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
  as the same resource, and a `*` in an allow pattern also matches `..`. From
  5.0.0 on, a deny pattern stops the unlisted spellings too: see
  [the 5.0 guide](../MIGRATING.md#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources).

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
release has its own, so print it for the version you install.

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

## Rolling back to 3.1.0

If you run 5.0.0 or later, first do what
[Rolling back to 4.0.1](../MIGRATING.md#rolling-back-to-401) says: it holds for 3.1.0 too.
If you run 6.0.0 or later, also do what the
[table for 5.0.0](../MIGRATING.md#undo-what-you-changed-for-60) says.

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

   With `uv`, that version then stays pinned. To upgrade again, repeat step 3 of the
   [Upgrade checklist](#upgrade-checklist).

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
