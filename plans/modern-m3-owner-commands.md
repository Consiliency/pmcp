# M3 owner-only command recipe

**On hold pending review and a separately approved owner window.** This
unexecuted recipe establishes neither package support nor qualification.
Only the owner may run it on a dedicated, isolated single-user machine.
Use the [private M3 receipt](modern-m3-probe.md#owner-only-endpoint-qualification-checklist)
for SDK 2.2.0, then 2.3.0, serially with fresh directories and credentials.
Never run on shared development compute or use production credentials.

## 1. Confirm eligibility and verify bytes

First confirm owner authorization, host eligibility, egress limits, audit
obligations and approved private tracing and retention. This ordinary profile
allows only the required gateway controls and `everything::echo`. The
[advisor sink](../src/pmcp/server.py) (`--audit-jsonl`) requires the
[exact scoped advisor policy](../src/pmcp/policy/policy.py), which excludes
Everything. Preserve that policy, its sink and its separate
[audit regression evidence](../tests/test_scoped_advisor_audit.py).
If any applicable policy or audit requirement conflicts, **stop**
for review. Never bypass a required control to run this recipe.

Use the Bash blocks in order as **one non-interactive script** with a private
controlling terminal. Keep this page open at each pause. Before starting,
arrange an independent supervisor that owns only this leg and stops and
reaps the whole process tree when the script exits, including on failure,
signal or terminal loss (for example a dedicated systemd service with
`KillMode=control-group` and a bounded lifetime). Verify teardown **outside**
the script on every exit as described in step 5. Do not proceed without it.

Supply an absolute prepared `PMCP_PROBE_PYTHON`, explicit `PMCP_PROBE_SDK`
and an absolute private evidence parent `M3_EVIDENCE`. Start in a clean
ordinary environment with trusted PATH, no secrets, user stores, dotenv,
npm overrides, startup hooks or unrelated configuration. Only a reviewed
prepared SDK overlay may set `PYTHONPATH`. Check both the launching and
supervised environments, including dotenv discovery above the installed
PMCP module and the working directory. The [CLI](../src/pmcp/cli.py) can restore
`PMCP_AUDIT_JSONL` or override transport, host and port even with flags.

At every `m3_gate`, first verify and record that stage's observations,
including counts when tracing, then type the exact stage label only on success. Any
failure, unknown, absent evidence or loss of ownership means exit immediately
(EOF at a gate). Never skip ahead, substitute, retry, refresh or fall back to
legacy initialization. A new attempt needs a new owner decision.

```bash
set -euo pipefail
umask 077
m3_gate() {
  local answer
  read -r -p "After verification and recording, type $1 to proceed: " answer </dev/tty
  [[ "$answer" == "$1" ]] || exit 1
}
for key in "${!PMCP_@}" "${!npm_config_@}" "${!NPM_CONFIG_@}"; do
  case "$key" in
    PMCP_PROBE_PYTHON|PMCP_PROBE_SDK) ;;
    *) printf 'Conflicting variable %s\n' "$key" >&2; exit 1 ;;
  esac
done
[[ $PMCP_PROBE_PYTHON == /* && -x $PMCP_PROBE_PYTHON && $M3_EVIDENCE == /* ]] || exit 1
[[ $PMCP_PROBE_SDK == 2.2.0 || $PMCP_PROBE_SDK == 2.3.0 ]] || exit 1
[[ ! -v M3_PEER_TOKEN ]] || exit 1
M3_ROOT=$(mktemp -d "$M3_EVIDENCE/pmcp-m3.XXXXXXXX")
printf 'Private leg directory %s\n' "$M3_ROOT"
cd "$M3_ROOT"
mkdir package project home lock
mkdir project/.git home/config
export HOME="$M3_ROOT/home" XDG_CONFIG_HOME="$M3_ROOT/home/config"
"$PMCP_PROBE_PYTHON" -s - "$PMCP_PROBE_SDK" <<'PY' > runtime.private
import sys
from importlib.metadata import version
sdk = version('mcp')
if sdk != sys.argv[1]:
    raise SystemExit('wrong prepared SDK')
print(sys.executable, sys.version, version('pmcp'), sdk)
PY
m3_gate approved-environment-and-runtime
cd package
printf '%s\n' '{"private":true}' > package.json
npm pack --ignore-scripts --json '@modelcontextprotocol/server-everything@2.4.0' > pack.json
"$PMCP_PROBE_PYTHON" -I - <<'PY'
import base64, hashlib, json
from pathlib import Path
entry, = json.loads(Path('pack.json').read_text())
archive = Path(entry['filename'])
if archive.name != entry['filename'] or archive.is_symlink() or not archive.is_file():
    raise SystemExit('invalid local archive')
if entry['name'] != '@modelcontextprotocol/server-everything' or entry['version'] != '2.4.0':
    raise SystemExit('wrong package')
expected = 'sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA=='
actual = 'sha512-' + base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
if actual != expected:
    raise SystemExit('package integrity mismatch')
Path('integrity-receipt.txt').write_text(actual + '\n')
Path('verified-archive.txt').write_text(archive.name)
PY
archive=$(cat verified-archive.txt)
npm install --ignore-scripts --save-exact --no-audit --no-fund "./$archive"
"$PMCP_PROBE_PYTHON" -I - <<'PY'
import json
from pathlib import Path
name = '@modelcontextprotocol/server-everything'
path = 'node_modules/' + name
installed = json.loads(Path(path, 'package.json').read_text())
locked = json.loads(Path('package-lock.json').read_text())['packages'][path]
if installed['name'] != name or installed['version'] != '2.4.0' or locked['version'] != '2.4.0':
    raise SystemExit('wrong installation')
if locked['integrity'] != Path('integrity-receipt.txt').read_text().strip():
    raise SystemExit('lock integrity mismatch')
PY
m3_gate verified-package-and-dependencies
```

Compare with the [DESIGN pin](phase-plan-v14-DESIGN.md#pinned-external-pilot-inputs).
Retain the archive, lock, dependency provenance and runtime record privately.
Check the reviewed PMCP commit against the installed distribution. End
package-fetch access before launch. Allow only the approved loopback traffic.

## 2. Launch only the peer and establish the direct control

From the verified manifest, README and implementation, establish the exact
foreground command for streamable HTTP at `/mcp`, literal `127.0.0.1` and
an OS-assigned ephemeral port. Never guess flags, use a wildcard, invoke a
package runner that can fetch code, or infer a bind from logs. During the
pause below, write `$M3_ROOT/peer.argv` privately, one literal argument per
line starting with the absolute executable. Verify the installed entry point,
working directory (`package`), options and process ownership.

If bearer auth is supported, choose `bearer` and configure the peer to read
`$M3_ROOT/peer-token.private` via its documented private mechanism. Map the
file to a documented peer-only environment variable in the peer process if
needed. Never put a token in argv. Choose `none` only for verified absence
of auth support with explicit approval. Unknown or incompatible auth,
binding or tracing is a stop.

Enable approved private tracing **before launch**. Record the zero baseline
before first contact. Attribute all requests, dispatches, results and effects
to the process and stage. Record before/after counts including discovery,
list pages and tool calls separately. Exclude credential bytes from evidence.
Use bounded passive readiness checks only. At each bind gate inspect the
whole owned tree and sockets with `ss -ltnp` and the supervisor. Require a
single listener on the recorded foreground PID, no other exposed sockets
or shared ownership. The helper reads the kernel's actual address and port.

```bash
cd "$M3_ROOT"
read -r -p 'Verified peer auth (bearer or none): ' peer_auth </dev/tty
case "$peer_auth" in
  bearer)
    "$PMCP_PROBE_PYTHON" -I - <<'PY'
import secrets
from pathlib import Path
token = secrets.token_urlsafe(32)
Path('peer-token.private').write_text(token)
Path('peer-header.private').write_text('Authorization: Bearer ' + token + '\n')
PY
    ;;
  none) ;;
  *) exit 1 ;;
esac
m3_bound_port() {
  local pid=$1 snapshot=$2
  ss -H -ltnp > "$snapshot" || exit 1
  "$PMCP_PROBE_PYTHON" -I - "$pid" "$snapshot" <<'PY'
import re, sys
from pathlib import Path
pid, snapshot = sys.argv[1:]
rows = [line for line in Path(snapshot).read_text().splitlines() if f'pid={pid},' in line]
if len(rows) != 1 or rows[0].count('pid=') != 1:
    raise SystemExit('missing, extra or shared listener')
match = re.fullmatch(r'127\.0\.0\.1:([1-9][0-9]{0,4})', rows[0].split()[3])
if not match or int(match[1]) > 65535 or match[1] == '80':
    raise SystemExit('invalid or noncanonical loopback endpoint')
print(match[1])
PY
}
m3_gate peer-argv-auth-and-tracing-ready
mapfile -t M3_PEER_ARGV < peer.argv
[[ ${M3_PEER_ARGV[0]:-} == /* ]] || exit 1
(cd package && exec "${M3_PEER_ARGV[@]}") >peer.log 2>&1 &
M3_PEER_PID=$!
printf 'Peer PID %s\n' "$M3_PEER_PID"
m3_gate peer-ready-and-owned
M3_PEER_PORT=$(m3_bound_port "$M3_PEER_PID" peer-binds.private)
M3_DIRECT="http://127.0.0.1:$M3_PEER_PORT/mcp"
m3_gate peer-bind-and-zero-baseline
```

Generate the direct requests without gateway settings. Each POST uses a
fresh curl process with default config disabled, no retries, redirects,
proxies, cookies or session reuse. For each positive response verify HTTP
200 and bounded JSON or SSE with exactly one matching terminal JSON-RPC 2.0
reply, no error, `resultType: "complete"`, method-specific payload and no
contradictory state, partial result, task, input or upload request. Check
actual request metadata and headers against the request files and trace.
Stop on malformed, ambiguous or missing data, including absent counts.

```bash
"$PMCP_PROBE_PYTHON" -s - <<'PY'
import json
from importlib.metadata import version
from pathlib import Path
meta = {'io.modelcontextprotocol/protocolVersion': '2026-07-28',
        'io.modelcontextprotocol/clientInfo': {'name': 'pmcp', 'version': version('pmcp')},
        'io.modelcontextprotocol/clientCapabilities': {}}
requests = {
    'discover': ('server/discover', {}),
    'list': ('tools/list', {}),
    'direct-echo': ('tools/call', {'name': 'echo', 'arguments': {'message': 'm3-read-only-control'}}),
    'describe': ('tools/call', {'name': 'gateway.describe', 'arguments': {'tool_id': 'everything::echo'}}),
    'gateway-echo': ('tools/call', {'name': 'gateway.invoke', 'arguments': {
        'tool_id': 'everything::echo', 'arguments': {'message': 'm3-read-only-control'}}}),
}
for name, (method, params) in requests.items():
    params['_meta'] = meta
    Path(name + '.request.json').write_text(json.dumps(
        {'jsonrpc': '2.0', 'id': name, 'method': method, 'params': params}))
PY
m3_post() {
  local label=$1 url=$2 request=$3 method=$4 name=$5 auth=$6 expected=$7
  local extra=() port
  port=$(m3_bound_port "$M3_PEER_PID" "$label.peer-binds")
  [[ $port == "$M3_PEER_PORT" ]] || exit 1
  if [[ $auth != peer ]]; then
    port=$(m3_bound_port "$M3_GATEWAY_PID" "$label.gateway-binds")
    [[ $port == "$M3_GATEWAY_PORT" && $url == "$M3_GATEWAY" ]] || exit 1
  fi
  if [[ -n $name ]]; then extra+=(-H "Mcp-Name: $name"); fi
  case "$auth" in
    peer)
      [[ $url == "$M3_DIRECT" ]] || exit 1
      if [[ $peer_auth == bearer ]]; then extra+=(-H @peer-header.private); fi ;;
    gateway) extra+=(-H @gateway-header.private) ;;
    invalid) extra+=(-H 'Authorization: Bearer invalid-qualification-token') ;;
    none) ;;
    *) exit 1 ;;
  esac
  curl -q --noproxy '*' --silent --show-error --max-time 30 --max-redirs 0 \
    --max-filesize 4194304 -X POST "$url" -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' -H 'Accept-Encoding: identity' \
    -H 'MCP-Protocol-Version: 2026-07-28' -H "Mcp-Method: $method" \
    "${extra[@]}" --data-binary "@$request.request.json" \
    -D "$label.headers" -o "$label.body" -w '%{http_code}\n' > "$label.status"
  [[ $(<"$label.status") == "$expected" ]] || exit 1
}
m3_post direct-discover "$M3_DIRECT" discover server/discover '' peer 200
```

**Discovery.** Require `supportedVersions` containing `2026-07-28`, tools
capability, one discovery and no other contact. Refusal means unsupported.

```bash
m3_gate direct-discovery-complete
m3_post direct-list "$M3_DIRECT" list tools/list '' peer 200
```

**Listing.** Require one complete `tools` list with no outstanding cursor,
no tool dispatch and exactly one `echo` whose schema accepts
`{"message":"m3-read-only-control"}`. Verify read-only behavior and expected
text from installed code. Obtain explicit call approval.

```bash
m3_gate direct-list-verified-and-echo-authorized
m3_post direct-echo "$M3_DIRECT" direct-echo tools/call echo peer 200
```

**Echo.** Verify exactly one peer `tools/call`, correct name and arguments,
zero mutations, successful complete content with expected text and `isError`
absent or false. Record the entire result for comparison. Stop unless the
owner now explicitly opts this same live peer into the gateway control.

## 3. Apply the sole operator definition and account for startup

Proceed only if the owner approved this isolated ordinary policy and it
satisfies all requirements. Check the effective definition **before launch**. A rejected
opt-in can leave the entry eligible for legacy serving.

```bash
m3_gate direct-echo-complete-and-owner-opt-in
"$PMCP_PROBE_PYTHON" -I - "$M3_DIRECT" "$peer_auth" <<'PY'
import json, secrets, sys
from pathlib import Path
url, auth = sys.argv[1:]
modern = {'origin': url.removesuffix('/mcp'), 'revision': '2026-07-28',
          'route_allowlist': ['tools/call']}
if auth == 'bearer':
    modern['credential_ref'] = 'M3_PEER_TOKEN'
config = {'mcpServers': {'everything': {'type': 'http', 'url': url, 'modern': modern}}}
Path('operator.json').write_text(json.dumps(config, indent=2))
policy = {'servers': {'allowlist': ['everything']},
          'gateway_tools': {'allowlist': ['gateway.describe', 'gateway.invoke']},
          'tools': {'allowlist': ['everything::echo']},
          'resources': {'denylist': ['*']}, 'prompts': {'denylist': ['*']}}
Path('ordinary.json').write_text(json.dumps(policy, indent=2))
token = secrets.token_urlsafe(32)
Path('gateway-token.private').write_text(token)
Path('gateway-header.private').write_text('Authorization: Bearer ' + token + '\n')
PY
pmcp_args=("$PMCP_PROBE_PYTHON" -s -m pmcp --project "$M3_ROOT/project"
           --config "$M3_ROOT/operator.json" --policy "$M3_ROOT/ordinary.json")
(cd project && "${pmcp_args[@]}" config status --json) > effective.private.json
"$PMCP_PROBE_PYTHON" -I - <<'PY'
import json
from pathlib import Path
status = json.loads(Path('effective.private.json').read_text())
entry = json.loads(Path('operator.json').read_text())['mcpServers']['everything']
peer = status['modern_peer']
server, = status['servers']
if (server['name'] != 'everything' or server['source'] != 'custom'
        or status.get('modern_peer_refused') or not peer['definition_id']
        or peer['server'] != 'everything'
        or peer['credential_ref'] != entry['modern'].get('credential_ref')
        or any(peer[k] != v for k, v in entry['modern'].items())):
    raise SystemExit('unexpected effective modern definition')
PY
```

Review the private definition ID, config, policy, diagnostics and launch
arguments. Start a new trace interval now. [HTTP initialization](../src/pmcp/server.py)
can [build the catalog](../src/pmcp/client/manager.py) **before listening**.
It can also serve after installation fails. Expect one successful modern
discovery and complete tools listing on this peer, zero ordinary calls and
no `initialize`. Stop on any refusal (including `Modern downstream peer not
enabled at startup`), missing counts or unexpected traffic.

```bash
m3_gate effective-definition-and-startup-baseline
current_port=$(m3_bound_port "$M3_PEER_PID" before-startup.private)
[[ $current_port == "$M3_PEER_PORT" ]] || exit 1
(
  if [[ $peer_auth == bearer ]]; then
    M3_PEER_TOKEN=$(cat peer-token.private)
    [[ -n $M3_PEER_TOKEN && $M3_PEER_TOKEN != "$(<gateway-token.private)" ]] || exit 1
    export M3_PEER_TOKEN
  fi
  cd project
  exec "${pmcp_args[@]}" --transport http --host 127.0.0.1 --port 0 \
    --auth-mode shared-secret --auth-token-file "$M3_ROOT/gateway-token.private" \
    --lock-dir "$M3_ROOT/lock"
) >gateway.log 2>&1 &
M3_GATEWAY_PID=$!
printf 'Gateway PID %s\n' "$M3_GATEWAY_PID"
m3_gate gateway-ready-owned-and-startup-verified
M3_GATEWAY_PORT=$(m3_bound_port "$M3_GATEWAY_PID" gateway-binds.private)
[[ $M3_GATEWAY_PID != "$M3_PEER_PID" && $M3_GATEWAY_PORT != "$M3_PEER_PORT" ]] || exit 1
M3_GATEWAY="http://127.0.0.1:$M3_GATEWAY_PORT/mcp"
```

## 4. Verify admission and compare the authorized operations

Confirm distinct owned loopback listeners. Check authorized gateway
discovery for the pinned revision and tools capability. This response
describes the gateway. It cannot establish downstream admission.
Compare the peer trace with these **incremental counts** for each request.
Exclude the startup traffic recorded in step 3.

| Gateway request | Peer discoveries | Complete peer listings | Peer echo calls |
|---|---:|---:|---:|
| `server/discover` | 0 | 0 | 0 |
| `gateway.describe` | 1 | 1 | 0 |
| `gateway.invoke` | 1 | 1 | 1 |

```bash
m3_gate gateway-bind-and-discovery-approved
m3_post gateway-discover "$M3_GATEWAY" discover server/discover '' gateway 200
```

Verify live admission through a separately authorized `gateway.describe`.
Shared-secret HTTP uses request-local catalogs. Attribute fresh downstream
discovery/listing to each catalog access, separately from startup and tool
dispatches. Never substitute local config status, doctor or cached output.

```bash
m3_gate gateway-discovery-complete-and-describe-approved
m3_post gateway-describe "$M3_GATEWAY" describe tools/call gateway.describe gateway 200
```

Decode `result.content[0].text` as JSON. Require a live schema card for
`server=everything`, `tool_name=echo`, `invoke_template.tool_id=everything::echo`
and matching `message` argument, verified modern catalog traffic to the same
peer, no offline fallback and zero downstream tool calls. Check the outer
tool result for complete success and `isError` absent or false here and on
invoke. Only then authorize the one gateway echo.

```bash
m3_gate live-admission-verified-and-gateway-echo-authorized
m3_post gateway-echo "$M3_GATEWAY" gateway-echo tools/call gateway.invoke gateway 200
```

Decode the invoke text as JSON. Require `tool_id=everything::echo`,
`ok=true`, `truncated=false`, no errors or task, and an inner `result` with
`resultType: "complete"`, `isError` absent or false and the exact full
direct result including echo text. A successful transport or outer envelope
alone is insufficient.

Compare the [two peer-facing calls](../tests/test_mcp_modern_probe.py).
Require `tools/call`, `echo`, identical arguments, matching `Mcp-Method` and
`Mcp-Name`, `2026-07-28` in header and metadata, installed `pmcp` identity
and version, empty client capabilities and identical complete results.
Allow request-local IDs and the gateway's integer `_meta.progressToken`.
Verify exactly one dispatch per authorized echo, zero mutations, and only
the designated downstream credential where configured. Record discrepancies
without replay.

## 5. Denials, independent controls and teardown

For each denial start a fresh counter interval after prior traffic settles.
Require **zero incremental peer traffic**, including discovery, listing and
tool calls, and zero effects. Check missing and invalid bearer independently.

```bash
m3_gate matched-echo-verified-and-denials-approved
m3_post no-auth "$M3_GATEWAY" gateway-echo tools/call gateway.invoke none 401
m3_gate missing-bearer-401-and-zero-traffic
m3_post invalid-auth "$M3_GATEWAY" gateway-echo tools/call gateway.invoke invalid 401
m3_gate invalid-bearer-401-and-zero-traffic
```

**On every exit**, including early stops, have the supervisor stop and reap
all owned processes. Verify the empty process tree, closed listeners and
released lock independently. Stop tracing, revoke and remove temporary
tokens and header files, sanitize and retain private evidence per policy.
Record even failed or interrupted stages and cleanup results. Unconfirmed
cleanup blocks the next control or leg.

Complete these additional owner-approved controls separately on **each**
leg with the same isolation, integrity, trace, bind and cleanup requirements.

- **Policy.** In a separate ordinary gateway control use a controlled
  modern echo peer at its own verified origin and port. Keep the server ID
  `everything`, allowed server, route and `gateway.invoke`. Add
  `"denylist":["everything::echo"]` to the `tools` section. Verify effective
  opt-in and successful startup catalog traffic separately. With a valid
  gateway bearer send one fresh invoke for the denied tool. Require HTTP 200
  with JSON-RPC error
  `-31004`, `Adapter request refused`, `data={"reason":"access_denied"}`,
  no result and zero peer traffic for that request. This checks
  [denial before catalog fetch](../src/pmcp/tools/handlers.py).
- **Registered-value redaction.** Use a separate controlled modern peer.
  Set the operator environment variable named by `credential_ref` to a
  fresh synthetic sentinel of at least eight characters. Verify
  [registration](../src/pmcp/client/manager.py) and have the controlled peer
  return the sentinel in a successful text result with known surrounding
  text. Check one authorized dispatch and `[REDACTED]` in its place in
  delivered output. Check sanitized diagnostics, logs and applicable audit
  records for leaks. Record the observed surfaces and explain any inapplicable
  audit sink. Never echo a real credential or count the clean echo as proof.
- **Legacy and provenance.** Record `initialize`, `notifications/initialized`,
  negotiated version and an ordinary call for each controlled 2025-11-25,
  2025-06-18, 2025-03-26 and 2024-11-05 peer. Mix modern HTTP, legacy HTTP
  and legacy stdio in one gateway. Use same-name tools and distinct qualified
  IDs, credentials and results. Select each in turn and require only its
  dispatch and result, with unchanged legacy provenance. Require zero child
  starts for a rejected modern-stdio `doctor --probe` only. Serving may
  retain the legacy route.
- **Hygiene.** Verify fresh connections, no inbound credential forwarding,
  cookie carryover, redirect target contact, modern session propagation,
  resume or session DELETE. Keep controlled negative observations separate
  from the pinned endpoint trace.

Attach the private observations to the owner receipt. Publish metadata-only
status. Any missing, refused positive, inconsistent or unknown observation
keeps EC-MODERN-3 open. No fixture or diagnostic establishes host acceptance.
