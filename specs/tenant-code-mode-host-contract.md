# Tenant Code-Mode Host Contract

## Purpose

This contract freezes the PMCP-facing expectations for hosting a separate
tenant code-mode MCP server. PMCP is the host-side broker: it discovers the
downstream server, applies gateway policy, forwards bounded metadata, invokes
tools, tracks transient task IDs, reads resources, truncates and optionally
redacts output, and reports local diagnostics.

The tenant code-mode MCP server is the execution authority. It owns sandbox
runtime selection, isolation, job scheduling, artifact persistence, tenant
authorization, and script execution semantics. PMCP must be able to broker that
server through existing MCP surfaces without becoming a code runner.

## Roles

- **PMCP host**: a local-first MCP gateway that exposes stable gateway tools,
  connects to downstream MCP servers, enforces configured host policy, and
  presents task/resource state returned by those servers.
- **Tenant code-mode server**: a separate downstream MCP server that accepts
  code-mode run requests, executes them in its own controlled environment, and
  returns task state, summaries, logs, and artifact/resource references.
- **Client**: the MCP client connected to PMCP. The client calls PMCP gateway
  tools and receives PMCP-normalized results, task metadata, resources, and
  diagnostics.

## Non-Goals

This contract does not add a new PMCP gateway tool, manifest entry, handler
branch, sandbox runtime, credential, queue, artifact store, or durable log
store. It does not make PMCP a multi-tenant authorization layer. It also does
not require live hosted infrastructure, cloud credentials, or the companion
server's final package name.

## Terminology

- **Run**: a tenant server unit of code-mode execution. PMCP treats a run as a
  downstream MCP task when the server returns task metadata.
- **PMCP request ID**: an identifier for a PMCP gateway tool invocation or
  pending gateway request. It is host-local and distinct from a downstream task
  ID.
- **Downstream MCP task ID**: the task identifier returned by the tenant server
  and used with downstream `tasks/list`, `tasks/get`, `tasks/result`, and
  `tasks/cancel`.
- **Artifact reference**: a bounded handle, URI, resource ID, or metadata record
  that lets the client fetch large outputs through MCP resources instead of
  embedding them in a tool response.
- **Requestor context**: caller-supplied, non-secret metadata forwarded for
  tenant-server visibility. It is not identity, authorization, or credential
  transport.

## Expected Tenant Tool Families

The tenant server should expose discoverable tools for these families. Exact
tool names are not frozen; names such as `run_script`, `get_run`, `get_result`,
and `cancel_run` are examples only.

- **Run submission**: accept a code-mode request, arguments, execution options,
  and optional task metadata. Long-running submissions should return a
  downstream task ID instead of blocking until all raw output is complete.
- **Run lookup**: return current task/run state, status message, timestamps,
  polling hints, and lightweight diagnostics for a known run.
- **Result retrieval**: return a summary-first result for completed or failed
  runs, with bounded raw logs and artifact/resource references for larger
  payloads.
- **Cancellation**: request cooperative cancellation and return terminal or
  still-working task state. Cancellation may be idempotent for already terminal
  tasks.
- **Artifact/resource access**: expose large logs, generated files, structured
  outputs, or debug bundles through MCP resources or resource-like references
  instead of embedding large payloads in gateway tool output.

Tenant tools intended for asynchronous execution must advertise
`execution.taskSupport` as `optional` or `required`. Tools that do not advertise
task support are treated as synchronous from PMCP's perspective.

## Task Lifecycle Contract

PMCP forwards task-augmented calls through `gateway.invoke(..., task=...)` only
when the downstream server advertises task capability and the selected tool
advertises `execution.taskSupport` as `optional` or `required`. Required-task
tools are invoked with task metadata even when the client does not explicitly
request task mode. A task request to a non-task-capable tool or server fails
before downstream dispatch.

The tenant server should return task payloads using MCP-compatible fields such
as `taskId` or `task_id`, `status`, `statusMessage`, `createdAt`, `updatedAt`,
`ttl`, and `pollInterval`. PMCP accepts at least these status values and
preserves unknown future-compatible values in raw task metadata:

- `working`
- `input_required`
- `completed`
- `failed`
- `cancelled`

PMCP records downstream tasks in transient gateway memory. `gateway.tasks_list`
proxies downstream `tasks/list` (for one `server_name`, or every connected server)
and `gateway.tasks_get` proxies `tasks/get`; both refresh the transient records.
Task results are fetched through `gateway.tasks_result`, and cancellation is
requested through `gateway.tasks_cancel`. `gateway.tasks_list` takes an optional
`server_name`; without it, servers that are not connected or do not support tasks
are skipped. `gateway.tasks_get`, `gateway.tasks_result` and
`gateway.tasks_cancel` take a `server_name` and the downstream MCP task ID, not a
PMCP request ID. `gateway.tasks_cancel` acts only on a task PMCP has already
recorded: an unknown task ID is reported as not found without a downstream call,
and a task already recorded as terminal is answered locally without a downstream
call. If the tenant server answers without confirming the cancel, the call returns
`ok: false` with status `unconfirmed`; if it answers with a JSON-RPC error, or the
request fails, the status is `error`. In both cases PMCP keeps tracking the task.

PMCP keeps at most 100 task records per server and 1000 in total, counting
finished and unfinished tasks. Over a server's cap it drops that server's oldest
finished record first, then its oldest unfinished one; over the total, the server
holding the most records gives one up. A record that a request in flight is using
is kept. `gateway.tasks_get` tracks a dropped task again. Disconnecting a server
drops its records, and PMCP refuses a task request built on a record of an earlier
connection. `gateway.list_pending` and `gateway.cancel` remain PMCP request
controls and must not be confused with tenant run/task IDs.

The tenant server should treat `pollInterval` and `ttl` as hints and lifecycle
metadata. PMCP converts a caller's values to milliseconds and forwards them
when supplied, and surfaces returned values to clients in seconds (see *Units*
below). PMCP does not persist task records past gateway process lifetime.
A returned value PMCP cannot use is surfaced as `null` and named in the task's
`unusable_fields`.

Units (Consiliency/pmcp#330). On the wire, `ttl` and `pollInterval` are in
milliseconds, as MCP 2025-11-25 defines them. The tenant server receives them in
milliseconds and must return them in milliseconds. PMCP's own interface uses
seconds, and PMCP converts at the boundary in both directions:

- Outbound: the caller's `task.ttl` and `task.poll_interval`, in seconds, are
  multiplied by 1000. A caller's `ttl: 300` reaches the tenant server as
  `ttl: 300000`.
- Inbound: a returned `ttl` or `pollInterval` is checked in milliseconds, as
  sent. `poll_interval` (snake_case), which PMCP also accepts, is in
  milliseconds too; when both are sent, `pollInterval` is used if it is usable
  after conversion, and `poll_interval` otherwise. A `ttl` must be an integer in [0, 2^63 − 1], or `null` for unlimited. A
  `pollInterval` must be a finite number greater than 0. The value is then
  divided by 1000, and PMCP reports and records it as `ttl` and `poll_interval`
  in seconds. Both are numbers that may be fractional: `ttl: 1500` becomes
  `1.5`. A `ttl` of `null` stays `null`, which means unlimited. A
  `pollInterval` so small that it divides to 0 seconds is unusable.
- The task's `raw` object, and any result PMCP relays as sent, keep the tenant
  server's own values and units. A value PMCP cannot use is left out of `raw` too,
  and secrets found in `raw` are redacted.

**Changed in Consiliency/pmcp#330.** Earlier versions of this contract described
`ttl` in seconds and PMCP passed the number through unchanged. A tenant server
built to that text now receives milliseconds (a caller's `ttl: 300` arrives as
`ttl: 300000`), and must return `ttl` and `pollInterval` in milliseconds:
seconds it returns are reported 1000× too small (`ttl: 300` shows as `0.3`).

## Metadata Forwarding Contract

PMCP can forward OpenTelemetry-style trace context through `_meta.traceparent`,
`_meta.tracestate`, and `_meta.baggage` on downstream requests. The trace keys are
read only from the `gateway.invoke` arguments; the same names sent as HTTP headers
are tolerated but not forwarded. These values are strings only and are metadata,
not authentication. PMCP silently drops a value longer than 1024 characters or one
that looks like a credential.

Task metadata supplied to `gateway.invoke` may include:

- `metadata`: a bounded object for tenant-server execution context.
- `ttl`: requested task retention in whole seconds, from 1 to 9,007,199,254,740.
  It is sent to the tenant server as `ttl` in milliseconds, which is the MCP
  `TaskMetadata.ttl`.
- `poll_interval`: polling hint in seconds, more than 0 and at most 9,007,199,254,740. It is
  forwarded on the wire as `pollInterval` in milliseconds. MCP 2025-11-25's
  `TaskMetadata` defines only `ttl`, so a tenant server may ignore this one.
- `requestor_context` or downstream `requestorContext`: non-secret context for
  host/client visibility.

Trace baggage, task metadata, and requestor context must not carry bearer
tokens, API keys, OAuth codes, tenant auth tokens, user secrets, or durable
identity assertions. The tenant server may use those fields for correlation and
diagnostics, but authorization and tenant isolation must be enforced by the
tenant server or surrounding deployment controls.

## Result, Output, and Artifact Rules

Tenant code-mode responses should be summary-first. The top-level tool or task
result should make the run outcome clear before raw logs or large diagnostics.
Raw stdout/stderr, stack traces, dependency logs, and debug bundles must be
bounded, redacted when possible, and represented as artifact/resource
references when they exceed a small response envelope.

PMCP applies gateway output truncation (`options.max_output_chars`) and secret
redaction to `gateway.invoke` and `gateway.tasks_result` responses. Redaction is
on by default for task results when the caller passes no `options` at all; when
`options` is passed, `options.redact_secrets` (default `false`) decides it. A
plain non-task `gateway.invoke` with no `options` gets no pattern-based redaction.
Whatever `options` says, exact values (8 characters or longer) that PMCP resolved
from 1Password references are always redacted, and so are the 1Password
service-account token and a modern peer's `credential_ref`. Other keys are not,
such as one that a remote header takes from the environment. That processing is a host-side safety
layer, not a substitute for tenant-server output hygiene. The tenant server should
avoid secret-bearing telemetry, secret-bearing artifact names, and unbounded
diagnostic fields.

PMCP does not provide durable sandbox-log storage. Large or durable execution
artifacts belong to the tenant server and should be exposed through MCP resources
or tenant-owned storage references. PMCP proxies the MCP `resources/read` request
(there is no `gateway.read_resource` tool) for a resource a downstream server
lists, or for an unlisted one named by its server-qualified `pmcp://resource/...`
URI, subject to the server and resource policies. The server must already be
connected: a resource read never starts it.

## Compatibility Assumptions

Streamable HTTP is the primary hosted transport path for a tenant code-mode MCP
server. Local `stdio` remains acceptable for development, mock fixtures, and
operator testing. A tenant server is registered lazily by default and starts on
first use; to connect it at gateway startup, the operator adds its name to
top-level `autoStart`. Register it as an ordinary entry, without a `modern` block:
on a modern entry PMCP refuses task requests, does not forward trace context, and
sends only the `credential_ref` bearer token, not the entry's `headers`.

Remote server headers may use PMCP's existing environment-placeholder behavior
so secrets stay in env stores or process environment instead of manifests. This
contract does not introduce tenant-specific credential storage. Hosted
deployments that need tenant auth, per-user isolation, or network controls must
provide them outside this phase's PMCP contract.

The companion runtime is vendor-neutral. The tenant server may choose its own
sandbox provider, language runtime, queue, artifact backend, and policy engine
without changing PMCP gateway APIs, provided it exposes MCP-compatible tools,
tasks, resources, and metadata.

## Host-Surface Inventory

This contract maps to current PMCP host surfaces:

- `TraceContextInfo`, `InvokeInput.trace_context`, and `_meta` handling define
  accepted trace keys.
- `TaskMetadataInput`, `McpTaskInfo`, `McpTaskRecord`, and `TaskSupportMode`
  define task metadata, transient records, and `execution.taskSupport` values.
- `_server_supports_tasks`, `_tool_task_support`, `_task_wire_metadata`,
  `list_tasks`, `get_task`, `get_task_result`, and `cancel_task` define PMCP's
  task gate and proxy behavior.
- `ResourceInfo`, `ClientManager.read_resource`, and the server's
  `resources/list` / `resources/read` handlers define host-side resource
  discovery and resource reads.
- `gateway.invoke`, `gateway.tasks_result`, policy checks, truncation,
  redaction, and the bounded (64-entry, in-memory) `audit_events` list in the
  `gateway.health` result define
  host-side output safety and diagnostics.
- README and SECURITY document the local-first trust model, streamable HTTP
  compatibility, trace metadata, transient task records, redaction, and the
  absence of durable audit storage or multi-tenant authorization in PMCP.

## Mock-Server Fixture Notes (historical)

These notes guided the v6 HOSTMETA and HOSTSOAK phases, which have shipped.
What landed is narrower than the list below: `tests/test_phase6_tenant_code_mode.py`
drives `GatewayTools` against an in-process `ClientManager` whose downstream
requests are faked, covering discovery, describe, task-mode invoke, `working` /
`input_required` statuses, task list/get/result/cancel, and policy denial
before dispatch. It
does not start a separate mock server over `stdio` or streamable HTTP. The
original guidance was that the fixture should:

- advertise server task capability and a task-capable submission tool;
- expose one synchronous metadata tool and one asynchronous code-mode run tool;
- return task IDs, `working`, `input_required`, `completed`, `failed`, and
  `cancelled` statuses through downstream task methods;
- echo only safe trace/requestor metadata presence and never echo secrets;
- provide bounded summaries plus redacted log snippets;
- expose at least one MCP resource for larger artifacts;
- support deterministic cancellation and result retrieval; and
- run over local `stdio` and streamable HTTP test configurations without cloud
  credentials or the companion repo's final package name.
