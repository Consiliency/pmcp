# M3 owner-only command recipe

This is an unexecuted recipe for the owner’s approved isolated environment.
Do not run it on shared development compute. It does not assert that the pinned
package supports modern MCP. A refused discovery blocks qualification; never
fall back to initialize or replay an operation. Use the checklist and per-leg
receipt in [the M3 packet](modern-m3-probe.md).

Run each SDK leg separately with its prepared PMCP interpreter and a fresh
private directory. Record the exact interpreter, package versions, command
lines, observed binds and raw evidence privately. No production credentials.

## Verify the package before using it

The owner may fetch the pinned package in the approved environment. The
integrity comparison below is against DESIGN’s pin, not npm’s reported digest.
Dependencies are installed only after that comparison; retain the generated
lock file to identify their bytes too.

```bash
set -euo pipefail
umask 077
M3_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/pmcp-m3-owner.XXXXXXXX")
export M3_ROOT
export PMCP_PROBE_SDK="${PMCP_PROBE_SDK:-2.2.0}" # set 2.3.0 for the candidate leg
: "${PMCP_PROBE_PYTHON:?set the absolute prepared PMCP interpreter path}"
"$PMCP_PROBE_PYTHON" -c 'import sys; from importlib.metadata import version; assert version("mcp") == sys.argv[1]' "$PMCP_PROBE_SDK"
cd "$M3_ROOT"
mkdir package project home
mkdir project/.git home/config
export HOME="$M3_ROOT/home" XDG_CONFIG_HOME="$M3_ROOT/home/config"
while IFS= read -r variable; do
  case "$variable" in npm_config_*|NPM_CONFIG_*) unset "$variable";; esac
done < <(compgen -e)
cd package
npm pack --ignore-scripts --json '@modelcontextprotocol/server-everything@2.4.0' > pack.json
"$PMCP_PROBE_PYTHON" - <<'PY'
import base64, hashlib, json
from pathlib import Path
entry, = json.loads(Path('pack.json').read_text())
archive = Path(entry['filename'])
assert archive.parent == Path('.') and archive.is_file()
assert entry['name'] == '@modelcontextprotocol/server-everything'
assert entry['version'] == '2.4.0'
expected = 'sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA=='
actual = 'sha512-' + base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
assert actual == expected, 'package integrity mismatch; stop'
Path('verified-archive.txt').write_text(str(archive))
Path('integrity-receipt.txt').write_text(actual + '\n')
PY
npm install --ignore-scripts --save-exact "./$(cat verified-archive.txt)"
```

## Derive the launch command from the verified package

Read the installed package’s own README and package manifest, then its
documented `--help` invocation if needed. Find its streamable-HTTP mode and
literal bind option. The exact flags were not available in the implementation
environment and are deliberately not guessed here. Fill the array below from
those verified instructions, including a literal `127.0.0.1` bind and ephemeral
port (`0`, if supported). If it cannot bind to loopback, **stop and report**;
never start with a wildcard bind. If ephemeral ports are unsupported, stop and
record that limitation for the owner to resolve before qualification.

```bash
# OWNER MUST FILL: executable + verified HTTP mode/bind/ephemeral-port arguments.
# Environment-variable options, if documented, can be expressed with `env`.
M3_PEER_ARGV=()
if ((${#M3_PEER_ARGV[@]} == 0)); then
  printf '%s\n' 'Fill M3_PEER_ARGV from the verified package README/help; stop.' >&2
  exit 1
fi
printf '%q ' "${M3_PEER_ARGV[@]}" > "$M3_ROOT/peer-command.private"
printf '\n' >> "$M3_ROOT/peer-command.private"
"${M3_PEER_ARGV[@]}" > "$M3_ROOT/peer.log" 2>&1 &
M3_PEER_PID=$!
ss -ltnp > "$M3_ROOT/peer-binds.private"
```

Wait for readiness using the verified package’s instructions, then rerun
`ss -ltnp`. Confirm the listener belongs to this process tree, has a literal
loopback address and no wildcard/external listener. Record its assigned port
as `M3_PEER_PORT` and the exact command/bind in the receipt. Do not infer a
successful bind from a startup log alone. Keep the process handle for cleanup.

## Configure and start the gateway

The matched operation is `echo` with `{"message":"m3-read-only-control"}`.
Verify the pinned peer advertises that tool/schema and that its verified
implementation is read-only; otherwise stop and record unsupported/unknown,
without selecting a different operation silently.

```bash
: "${M3_PEER_PORT:?set the observed ephemeral loopback port}"
export M3_PEER_PORT
"$PMCP_PROBE_PYTHON" - <<'PY'
import json, os, secrets
from pathlib import Path
root = Path(os.environ['M3_ROOT'])
port = int(os.environ['M3_PEER_PORT'])
assert 0 < port < 65536
origin = f'http://127.0.0.1:{port}'
config = {'mcpServers': {'everything': {
    'type': 'http', 'url': origin + '/mcp',
    'modern': {'origin': origin, 'revision': '2026-07-28',
               'route_allowlist': ['tools/call']}
}}}
(root / 'operator.json').write_text(json.dumps(config, indent=2))
token = secrets.token_urlsafe(32)
(root / 'gateway-token.private').write_text(token)
(root / 'gateway-header.private').write_text('Authorization: Bearer ' + token + '\n')
PY
"$PMCP_PROBE_PYTHON" -m pmcp --project "$M3_ROOT/project" \
  --config "$M3_ROOT/operator.json" --transport http --host 127.0.0.1 --port 0 \
  --auth-mode shared-secret --auth-token-file "$M3_ROOT/gateway-token.private" \
  --audit-jsonl "$M3_ROOT/audit.private.jsonl" --lock-dir "$M3_ROOT/lock" \
  > "$M3_ROOT/gateway.log" 2>&1 &
M3_GATEWAY_PID=$!
ss -ltnp > "$M3_ROOT/gateway-binds.private"
```

Confirm readiness, rerun `ss -ltnp`, and record the gateway’s actual loopback
port as `M3_GATEWAY_PORT`. It must differ from the peer’s port. The snippet
uses an unauthenticated loopback peer and a synthetic gateway bearer. If the
verified peer supports authentication, configure its documented option and
use a **separate literal** operator credential via `credential_ref`; add that
peer-only bearer to direct requests. Never reuse the gateway token downstream.

## Direct and gateway wire controls

Generate exact requests using the installed PMCP identity, with empty client
capabilities. Each command is a single POST with no redirect, retry, cookie
jar or session reuse. Raw bodies may be JSON or SSE; retain the media type and
interpret the bounded envelope before advancing. Missing/unknown result form,
non-200 status or failed direct discovery blocks the next operation.

```bash
: "${M3_GATEWAY_PORT:?set the observed gateway loopback port}"
export M3_GATEWAY_PORT
"$PMCP_PROBE_PYTHON" - <<'PYPORT'
import os
ports = [os.environ[k] for k in ('M3_PEER_PORT', 'M3_GATEWAY_PORT')]
assert all(p.isascii() and p.isdecimal() and str(int(p)) == p and 0 < int(p) < 65536 for p in ports)
assert ports[0] != ports[1]
PYPORT
M3_DIRECT="http://127.0.0.1:$M3_PEER_PORT/mcp"
M3_GATEWAY="http://127.0.0.1:$M3_GATEWAY_PORT/mcp"
"$PMCP_PROBE_PYTHON" - <<'PY'
import json, os
from importlib.metadata import version
from pathlib import Path
root = Path(os.environ['M3_ROOT'])
meta = {'io.modelcontextprotocol/protocolVersion': '2026-07-28',
        'io.modelcontextprotocol/clientInfo': {'name': 'pmcp', 'version': version('pmcp')},
        'io.modelcontextprotocol/clientCapabilities': {}}
requests = {
    'discover': ('server/discover', {}),
    'list': ('tools/list', {}),
    'direct-echo': ('tools/call', {'name': 'echo', 'arguments': {'message': 'm3-read-only-control'}}),
    'gateway-echo': ('tools/call', {'name': 'gateway.invoke', 'arguments': {
        'tool_id': 'everything::echo', 'arguments': {'message': 'm3-read-only-control'}}}),
}
for name, (method, params) in requests.items():
    params['_meta'] = meta
    (root / (name + '.request.json')).write_text(json.dumps(
        {'jsonrpc': '2.0', 'id': name, 'method': method, 'params': params}))
PY
m3_post() {
  local label=$1 url=$2 request=$3 method=$4 name=$5 auth=$6
  local extra=()
  if [[ -n $name ]]; then extra+=(-H "Mcp-Name: $name"); fi
  if [[ $auth == gateway ]]; then extra+=(-H "@$M3_ROOT/gateway-header.private"); fi
  if [[ $auth == invalid ]]; then extra+=(-H "Authorization: Bearer invalid-qualification-token"); fi
  curl --noproxy '*' --silent --show-error --max-time 30 --max-redirs 0 \
    -X POST "$url" -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -H 'MCP-Protocol-Version: 2026-07-28' -H "Mcp-Method: $method" \
    "${extra[@]}" --data-binary "@$M3_ROOT/$request.request.json" \
    -D "$M3_ROOT/$label.headers" -o "$M3_ROOT/$label.body" \
    -w '%{http_code}\n' > "$M3_ROOT/$label.status"
}
m3_post direct-discover "$M3_DIRECT" discover server/discover '' none
```

Stop here until direct discovery is verified complete at the pinned revision.
Then list and verify `echo` before sending its one read-only call:

```bash
m3_post direct-list "$M3_DIRECT" list tools/list '' none
# Verify the advertised echo schema and read-only implementation before proceeding.
m3_post direct-echo "$M3_DIRECT" direct-echo tools/call echo none
m3_post gateway-discover "$M3_GATEWAY" discover server/discover '' gateway
# Verify authorized gateway discovery before proceeding.
m3_post gateway-echo "$M3_GATEWAY" gateway-echo tools/call gateway.invoke gateway
```

Compare direct and gateway wire revision, method/metadata, complete-result
classification, returned echo text and observed dispatch/effect counts. Expect
one downstream tool call per authorized echo; discovery/listing traffic is
counted separately. Capture counts with approved private peer tracing rather
than assuming one response means one dispatch. Missing counts remain unknown.

For explicit authentication denial, repeat the gateway request **without** its
bearer (and separately with an invalid synthetic bearer). Require HTTP 401 and
zero additional peer dispatches. This is distinct from server-policy denial.

```bash
m3_post no-auth "$M3_GATEWAY" gateway-echo tools/call gateway.invoke none
test "$(cat "$M3_ROOT/no-auth.status")" = 401
m3_post invalid-auth "$M3_GATEWAY" gateway-echo tools/call gateway.invoke invalid
test "$(cat "$M3_ROOT/invalid-auth.status")" = 401
```

Finally run the four controlled legacy-revision ordinary-call cases and the
same-gateway HTTP/stdio coexistence control. For legacy provenance, advertise
the same tool name from two controlled peers and require distinct qualified
IDs and exactly the selected peer’s dispatch/result. Record authentication
denial, policy denial and registered-secret redaction separately per SDK leg.
These remaining synthetic controls and owner receipts are still open M3 work.

Stop the two recorded process trees, confirm their listeners and children are
gone, and retain the private evidence under the owner’s retention policy.
Repeat with the other prepared SDK leg and a fresh private directory. Do not
publish raw tokens, endpoint locations, payloads or host receipts.
