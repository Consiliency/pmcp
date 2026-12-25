#!/usr/bin/env node
/**
 * Orchestrates the brownfield-bootstrap phases for a single repository:
 *   dispatch → clone → install → init → discovery → synthesis → ingest → complete
 *
 * Designed to run as a plain `node scripts/pipeline-bootstrap/run.mjs` step in
 * GitHub Actions. Does NOT use claude-code-action; agent CLIs are routed
 * through worker shims installed on PATH by the bootstrap workflow.
 *
 * Flags:
 *   --fixture <path>   Use path as working dir (skip git clone).
 *   --dry-run          Skip real pipeline-init; emit full event sequence with
 *                      a canned synthesis bundle. Still validates HMAC POST.
 *                      When used with --fixture, no network calls are made.
 */

import { createHash, createHmac } from "node:crypto";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { appendFile, lstat, mkdir, mkdtemp, readFile, readdir, realpath, rm, stat, symlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { emitEvent } from "./emit-event.mjs";

const execFileAsync = promisify(execFile);

export const PHASE_ORDER = [
  "dispatch",
  "clone",
  "install",
  "init",
  "discovery",
  "synthesis",
  "ingest",
  "complete",
];

// State of the current run. run() resets both.
let secretList = null;
const refusedPaths = new Set();

function signBody(body, secret) {
  return "sha256=" + createHmac("sha256", secret).update(body).digest("hex");
}

function parseArgs(argv) {
  const args = { fixturePath: null, dryRun: false };
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--fixture") args.fixturePath = argv[++i];
    else if (argv[i] === "--dry-run") args.dryRun = true;
  }
  return args;
}

export function getPayload() {
  const raw = process.env.BOOTSTRAP_PAYLOAD;
  if (!raw) {
    const specSourceKind = process.env.BOOTSTRAP_SPEC_SOURCE_KIND?.trim();
    const specSourceValue = process.env.BOOTSTRAP_SPEC_SOURCE_VALUE?.trim();
    const pipelineBranch = process.env.BOOTSTRAP_PIPELINE_BRANCH?.trim();
    // Fallback for --dry-run / --fixture local invocations
    return {
        bootstrap_job_id: process.env.BOOTSTRAP_JOB_ID ?? "dry-run-job",
        pipeline_id: process.env.BOOTSTRAP_PIPELINE_ID ?? "dry-run-pipeline",
        run_id: process.env.BOOTSTRAP_RUN_ID ?? "dry-run-run",
        repository_full_name: process.env.BOOTSTRAP_REPO ?? "Consiliency/dry-run",
        target_branch: process.env.BOOTSTRAP_TARGET_BRANCH ?? "main",
        policy_mode: process.env.BOOTSTRAP_POLICY_MODE ?? "observe",
        install_mode: process.env.BOOTSTRAP_INSTALL_MODE ?? "dispatch_existing_workflow",
        requested_mode: process.env.BOOTSTRAP_REQUESTED_MODE ?? "brownfield",
        ...(specSourceKind && specSourceValue
          ? { spec_source: { kind: specSourceKind, value: specSourceValue } }
          : {}),
        ...(process.env.BOOTSTRAP_ADOPTION_MODE?.trim()
          ? { adoption_mode: process.env.BOOTSTRAP_ADOPTION_MODE.trim() }
          : {}),
        ...(pipelineBranch ? { pipeline_branch: pipelineBranch } : {}),
        triggered_by_user_id: process.env.BOOTSTRAP_TRIGGERED_BY ?? "local",
      callback: {
        supabase_url: process.env.SUPABASE_URL ?? "",
        ingest_endpoint: process.env.BOOTSTRAP_INGEST_ENDPOINT ?? "",
        hmac_key_id: process.env.BOOTSTRAP_HMAC_KEY_ID ?? "dev",
      },
      schema_version: 2,
    };
  }
  return JSON.parse(raw);
}

const ADOPTION_MODES = new Set([
  "track_existing",
  "greenfield_single_spec",
  "greenfield_spec_bundle",
  "brownfield_existing_specs",
]);

function validAdoptionMode(value) {
  return typeof value === "string" && ADOPTION_MODES.has(value);
}

function payloadValue(payload, key) {
  const callback = payload?.callback;
  return callback && typeof callback === "object" && callback[key] !== undefined
    ? callback[key]
    : payload?.[key];
}

function specSourceValue(payload) {
  const source = payloadValue(payload, "spec_source");
  return source && typeof source === "object" && typeof source.value === "string" && source.value.trim()
    ? { kind: source.kind, value: source.value.trim() }
    : null;
}

function isBundleSpecSource(source) {
  if (!source) return false;
  const value = source.value;
  return (
    (source.kind === "operator_supplied" || source.kind === "linked_artifact") &&
    (value.endsWith("/") ||
      /(^|[-_/])spec[-_]?bundle($|[-_.])/i.test(value) ||
      /\.(zip|tgz|tar|tar\.gz)$/i.test(value))
  );
}

export function buildPipelineInitArgs(payload, { harnesses }) {
  const requestedMode = payloadValue(payload, "requested_mode");
  const isGreenfield = requestedMode === "greenfield";
  const isBrownfield = requestedMode === "brownfield";
  const args = [isGreenfield ? "--greenfield" : "--brownfield"];

  const source = specSourceValue(payload);
  let derivedAdoptionMode = null;
  if (isGreenfield && source) {
    const specFlag = isBundleSpecSource(source) ? "--spec-bundle" : "--spec";
    args.push(specFlag, source.value);
    derivedAdoptionMode = specFlag === "--spec-bundle" ? "greenfield_spec_bundle" : "greenfield_single_spec";
  } else if (isBrownfield) {
    derivedAdoptionMode = "track_existing";
  }

  const payloadAdoptionMode = payloadValue(payload, "adoption_mode");
  const adoptionMode = validAdoptionMode(payloadAdoptionMode)
    ? payloadAdoptionMode
    : derivedAdoptionMode;
  if (adoptionMode && (isGreenfield || isBrownfield)) {
    args.push("--adoption-mode", adoptionMode);
  }

  args.push("--yes", "--harnesses", harnesses);
  return args;
}

function modeFallbackWarning(payload) {
  const requestedMode = payloadValue(payload, "requested_mode");
  if (requestedMode === "greenfield" || requestedMode === "brownfield") return null;
  return {
    requested_mode: requestedMode ?? null,
    fallback_mode: "brownfield",
  };
}

function cannedSynthesisBundle() {
  return {
    discovery: {
      harnessRuns: [
        {
          harness: "claude",
          role: "discovery",
          toolCalls: [],
          output: { consensusSet: ["ARCHITECTURE.md"] },
        },
      ],
      consensusSet: ["ARCHITECTURE.md"],
    },
    synthesis: {
      architecture: {
        markdown: "# Architecture\n\nCanned dry-run architecture.",
        sidecar: {},
      },
      pipelineReadme: {
        markdown: "# Pipeline README\n\nCanned dry-run.",
        sidecar: {},
      },
      specRegistry: {
        markdown: "# Spec Registry\n\nCanned dry-run.",
        sidecar: {},
      },
      harnessConsensus: ["ARCHITECTURE.md"],
    },
  };
}

function sha256Json(value) {
  return createHash("sha256").update(JSON.stringify(value)).digest("hex");
}

function artifactSha256({ kind, path, payload }) {
  return sha256Json({ kind, path, ...payload });
}

function buildSynthesisArtifacts(bundle) {
  const documentArtifacts = [
    {
      kind: "architecture",
      path: ".pipeline/artifacts/roadmap/ARCHITECTURE.md",
      doc: bundle.synthesis.architecture,
    },
    {
      kind: "pipeline_readme",
      path: ".pipeline/artifacts/roadmap/PIPELINE-README.md",
      doc: bundle.synthesis.pipelineReadme,
    },
    {
      kind: "spec_registry",
      path: ".pipeline/specs/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.md",
      doc: bundle.synthesis.specRegistry,
    },
  ].map(({ kind, path, doc }) => {
    const payload = {
      markdown: doc?.markdown ?? "",
      sidecar: doc?.sidecar ?? {},
    };
    return {
      kind,
      path,
      sha256: artifactSha256({ kind, path, payload }),
      payload,
    };
  });

  const bootstrapArtifacts = Array.isArray(bundle?.synthesis?.bootstrapArtifacts)
    ? bundle.synthesis.bootstrapArtifacts
    : [];

  return [
    ...documentArtifacts,
    ...bootstrapArtifacts.map((artifact) => ({
      kind: artifact.kind,
      path: artifact.path,
      sha256: artifactSha256(artifact),
      payload: artifact.payload,
    })),
  ];
}

/**
 * @param {{
 *   emitFn?: typeof import("./emit-event.mjs").emitEvent,
 *   fetchFn?: typeof fetch,
 *   execFn?: typeof execFileAsync,
 *   markFailedFn?: typeof markBootstrapFailure,
 * }} deps
 */
export async function run(deps = {}) {
  const { emitFn = emitEvent, fetchFn = fetch, execFn = execFileAsync, markFailedFn = markBootstrapFailure } = deps;
  secretList = secretTexts();
  refusedPaths.clear();

  const args = parseArgs(process.argv.slice(2));
  const payload = getPayload();
  const {
    bootstrap_job_id,
    run_id,
    repository_full_name,
    target_branch = "main",
    callback: { supabase_url, ingest_endpoint, hmac_key_id },
  } = payload;

  const hmacSecret = process.env.BOOTSTRAP_HMAC_SECRET;

  async function emitRedacted({ phase, level, message, data }) {
    return emitFn({
      bootstrap_job_id,
      phase,
      level,
      message: redactSecrets(message),
      data: redactSecretsDeep(data),
    });
  }

  async function emit(phase, message, data) {
    return emitRedacted({ phase, level: "info", message, data });
  }

  async function emitError(phase, message, data) {
    return emitRedacted({ phase, level: "error", message, data });
  }

  async function emitWarn(phase, message, data) {
    return emitRedacted({ phase, level: "warn", message, data });
  }

  let workDir;
  let tempDir = null;
  let npmInstall = "skipped";

  try {
    // ── dispatch ─────────────────────────────────────────────────────────────
    await emit("dispatch", `Bootstrap job ${bootstrap_job_id} received for ${repository_full_name}`);

    // ── clone ────────────────────────────────────────────────────────────────
    if (args.fixturePath) {
      workDir = path.resolve(args.fixturePath);
      await emit("clone", `Using fixture directory: ${workDir}`);
    } else {
      assertCloneTarget(repository_full_name, target_branch);
      tempDir = await mkdtemp(path.join(await bootstrapTempParent(), "bootstrap-"));
      workDir = path.join(tempDir, repository_full_name.split("/")[1]);
      await emit("clone", `Cloning ${repository_full_name} into ${workDir}`);

      const cloneToken = process.env.BOOTSTRAP_CLONE_TOKEN || process.env.GITHUB_TOKEN;
      if (!cloneToken) throw cloneError("BOOTSTRAP_CLONE_TOKEN or GITHUB_TOKEN required for clone");

      await cloneTarget({ execFn, repository: repository_full_name, branch: target_branch, workDir, cloneToken });

      await emit("clone", `Clone complete`, { target_branch });
    }

    // ── install ──────────────────────────────────────────────────────────────
    await emit("install", "Installing dependencies");
    if (!args.dryRun) {
      try {
        // The flags outrank the target repository's own .npmrc.
        await execFn("npm", ["install", "--ignore-scripts", "--git=git"], { cwd: workDir, env: minimalEnv() });
        npmInstall = "ok";
      } catch (error) {
        // Some repos may use pnpm or yarn; pipeline-init handles its own install.
        npmInstall = "failed";
        const exit = exitReason(error);
        const npm_code = /^npm (?:error|ERR!) code ([A-Z0-9_]{1,40})$/m.exec(error?.stderr ?? "")?.[1] ?? null;
        await emitWarn("install", "npm install failed — continuing without it", { exit, npm_code });
        await appendStepSummary(
          `:warning: npm install failed (${[exit, npm_code].filter(Boolean).join(", ")}); the bootstrap went on without it.`,
        );
      }
    }
    await emit("install", "Install step complete", { npm_install: npmInstall });

    // ── init ─────────────────────────────────────────────────────────────────
    const pipelineInitBin = process.env.PIPELINE_INIT_BIN || "pipeline-init";
    const pipelineInitHarnesses = process.env.PIPELINE_INIT_HARNESSES || "claude";
    const pipelineInitArgs = buildPipelineInitArgs(payload, { harnesses: pipelineInitHarnesses });
    const fallbackWarning = modeFallbackWarning(payload);
    if (fallbackWarning) {
      await emitWarn("init", "Unknown requested_mode; falling back to pipeline-init --brownfield", fallbackWarning);
    }
    await emit("init", `Running pipeline-init ${pipelineInitArgs[0]}`);
    if (!args.dryRun) {
      await linkGovernedPipelineInternals(workDir);
      const workerPreflight = await preflightWorkerRelay({ fetchFn });
      await emit("init", "Worker relay preflight passed", workerPreflight);
      const initResult = await execFn(pipelineInitBin, pipelineInitArgs, {
        cwd: workDir,
        env: { ...minimalEnv(PIPELINE_INIT_ENV), PIPELINE_NONINTERACTIVE: "1" },
      }).catch((error) => {
        throw new Error(`pipeline-init failed: ${summarizeProcessError(error)}`);
      });
      await emit("init", "pipeline-init command exited", {
        stdout_bytes: initResult?.stdout?.length ?? 0,
        stderr_bytes: initResult?.stderr?.length ?? 0,
        harnesses: pipelineInitHarnesses.split(",").map((item) => item.trim()).filter(Boolean),
      });
    }
    await emit("init", "pipeline-init complete");

    // ── discovery ────────────────────────────────────────────────────────────
    await emit("discovery", "Discovery phase starting");
    // Discovery runs inside pipeline-init; this event marks the completion boundary.
    await emit("discovery", "Discovery complete");

    // ── synthesis ────────────────────────────────────────────────────────────
    await emit("synthesis", "Synthesis phase starting");
    const bundle = args.dryRun
      ? cannedSynthesisBundle()
      : redactSecretsDeep(await readSynthesisBundle(workDir));
    if (!args.dryRun) {
      const summary = summarizeSynthesisBundle(bundle);
      await emit("synthesis", "Synthesis artifacts inspected", summary);
      if (summary.pipeline_phase_count === 0) {
        const refused = [...refusedPaths].slice(0, 10).map(printableName).join(", ");
        throw new Error(
          `pipeline-init did not produce canonical roadmap phases${refused && `; not read because of a link: ${refused}`}`,
        );
      }
    }
    await emit("synthesis", "Synthesis complete");

    // ── ingest ───────────────────────────────────────────────────────────────
    await emit("ingest", "POSTing synthesis bundle to ingest endpoint");

    const ingestBody = JSON.stringify({
      bootstrap_job_id,
      run_id,
      bundle,
      artifacts: buildSynthesisArtifacts(bundle),
    });

    if (ingest_endpoint && hmacSecret) {
      const signature = signBody(ingestBody, hmacSecret);
      const response = await fetchFn(ingest_endpoint, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Bootstrap-Signature": signature,
          "X-Bootstrap-Key-Id": hmac_key_id,
          ...(process.env.VERCEL_AUTOMATION_BYPASS_SECRET
            ? { "x-vercel-protection-bypass": process.env.VERCEL_AUTOMATION_BYPASS_SECRET }
            : {}),
        },
        body: ingestBody,
      });

      if (!response.ok) {
        const detail = await response.text();
        throw new Error(`Ingest endpoint returned ${response.status}: ${detail}`);
      }
    } else if (args.dryRun) {
      // Validate HMAC signing path even in dry-run
      if (hmacSecret) {
        const sig = signBody(ingestBody, hmacSecret);
        if (!sig.startsWith("sha256=")) throw new Error("HMAC signature format wrong");
      }
      await emit("ingest", "Dry-run: ingest POST skipped");
    } else {
      await emit("ingest", "No ingest endpoint configured — skipping POST", { warn: true });
    }

    await emit("ingest", "Ingest complete");

    // ── complete ─────────────────────────────────────────────────────────────
    await emit("complete", `Bootstrap job ${bootstrap_job_id} succeeded`, { npm_install: npmInstall });
  } catch (err) {
    // Neither report may stop the other; what could not be reported joins the error.
    const notes = [];
    try {
      const { message, stack } = reportableError(err, notes);
      await emitError(err?._phase ?? "complete", `Bootstrap failed: ${message}`, { stack });
    } catch (error) {
      notes.push(`the failure could not be recorded as an event: ${error?.message}`);
    }
    try {
      await markFailedFn({ bootstrap_job_id, run_id, error: reportableError(err, notes) });
    } catch (error) {
      notes.push(`the job could not be marked failed: ${error?.message}`);
    }
    throw reportableError(err, notes);
  } finally {
    if (tempDir) {
      await rm(tempDir, { recursive: true, force: true }).catch(() => {});
    }
  }
}

function cloneError(message) {
  return Object.assign(new Error(message), { _phase: "clone" });
}

/** Both names come from the dispatch payload and end up in a path, a URL and git arguments. */
function assertCloneTarget(repository, branch) {
  if (
    typeof repository !== "string" ||
    !/^[A-Za-z0-9][A-Za-z0-9_-]*\/(?!-|\.{1,2}$)[A-Za-z0-9._-]+$/.test(repository) ||
    repository.endsWith(".git")
  ) {
    throw cloneError("repository_full_name must be a plain owner/name");
  }
  if (typeof branch === "string" && branch.startsWith("refs/")) {
    throw cloneError("target_branch must be the short branch name, for example main and not refs/heads/main");
  }
  // The rules of git check-ref-format, plus no leading dash.
  if (
    typeof branch !== "string" ||
    !branch ||
    branch === "@" ||
    /^-|[\x00-\x20\x7f~^:?*[\\]|\.\.|@\{|\.$/.test(branch) ||
    branch.split("/").some((part) => !part || part.startsWith(".") || part.endsWith(".lock"))
  ) {
    throw cloneError("target_branch must be a valid branch name");
  }
}

/**
 * What pipeline-init and the harness shims read besides the basics. GH_TOKEN
 * and the two model keys serve its preflight; without CI it would pick another
 * Claude route.
 */
const PIPELINE_INIT_ENV = [
  "CI",
  "PHASE_LOOP_CLAUDE_ROUTE",
  "GH_TOKEN",
  "ANTHROPIC_API_KEY",
  "OPENAI_API_KEY",
  "WORKER_BASE_URL",
  "WORKER_API_KEY",
];

/** What every command needs to start (programs, home, scratch space), plus the named extras. */
function minimalEnv(extra = []) {
  return Object.fromEntries(
    ["PATH", "HOME", "TMPDIR", ...extra].filter((name) => process.env[name]).map((name) => [name, process.env[name]]),
  );
}

function basicCredential(token) {
  return Buffer.from(`x-access-token:${token}`).toString("base64");
}

function exitReason(error) {
  if (Number.isInteger(error?.code)) return `exit ${error.code}`;
  return error?.signal ?? error?.code ?? "unknown failure";
}

/**
 * Clones one branch. The credential reaches git only through this command's
 * environment, so git stores the plain URL as the remote. Errors are written
 * here: a failed command's own message repeats its arguments and output.
 */
async function cloneTarget({ execFn, repository, branch, workDir, cloneToken }) {
  const url = `https://github.com/${repository}.git`;
  const missing = `branch "${branch}" does not exist in ${repository}`;
  try {
    await execFn("git", ["clone", "--depth", "1", "--branch", branch, "--", url, workDir], {
      env: {
        ...minimalEnv(),
        GIT_TERMINAL_PROMPT: "0",
        GIT_CONFIG_COUNT: "1",
        GIT_CONFIG_KEY_0: "http.https://github.com/.extraheader",
        GIT_CONFIG_VALUE_0: `AUTHORIZATION: basic ${basicCredential(cloneToken)}`,
      },
    });
  } catch (error) {
    if (/Remote branch .* not found in upstream/.test(error?.stderr ?? "")) throw cloneError(missing);
    throw cloneError(
      `clone of ${repository} failed (${exitReason(error)}); check the repository name and the clone token's access`,
    );
  }
  // `--branch` also accepts a tag, which leaves HEAD detached.
  try {
    await execFn("git", ["symbolic-ref", "--quiet", "HEAD"], { cwd: workDir, env: minimalEnv() });
  } catch {
    throw cloneError(missing);
  }
}

async function appendStepSummary(line) {
  const file = process.env.GITHUB_STEP_SUMMARY;
  if (file) await appendFile(file, `${line}\n`).catch(() => {});
}

async function linkGovernedPipelineInternals(workDir) {
  const source = process.env.GOVERNED_PIPELINE_NODE_MODULES;
  if (!source) return false;
  await mkdir(path.join(workDir, "node_modules"), { recursive: true });
  await symlink(path.join(source, "@internal"), path.join(workDir, "node_modules", "@internal"), "dir")
    .catch((error) => {
      if (error?.code !== "EEXIST") throw error;
    });
  return true;
}

async function bootstrapTempParent() {
  const parent = process.env.GITHUB_WORKSPACE
    ? path.join(process.env.GITHUB_WORKSPACE, ".pipeline-bootstrap-work")
    : tmpdir();
  await mkdir(parent, { recursive: true });
  return parent;
}

function workerEndpoint(baseUrl) {
  return `${baseUrl.replace(/\/+$/, "")}/jobs/agent-invoke`;
}

async function preflightWorkerRelay({ fetchFn }) {
  const baseUrl = process.env.WORKER_BASE_URL?.trim();
  const apiKey = process.env.WORKER_API_KEY?.trim();
  if (!baseUrl) {
    throw Object.assign(new Error("WORKER_BASE_URL is required for worker relay preflight"), { _phase: "init" });
  }
  if (!apiKey) {
    throw Object.assign(new Error("WORKER_API_KEY is required for worker relay preflight"), { _phase: "init" });
  }

  let endpoint;
  try {
    endpoint = workerEndpoint(new URL(baseUrl).toString());
  } catch {
    throw Object.assign(new Error("WORKER_BASE_URL must be an absolute URL for worker relay preflight"), { _phase: "init" });
  }

  let response;
  try {
    response = await fetchFn(endpoint, {
      method: "POST",
      headers: {
        "Authorization": `Bearer ${apiKey}`,
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
      },
      body: JSON.stringify({
        harness: "codex",
        prompt: "bootstrap worker relay preflight",
        args: [],
      }),
    });
  } catch {
    throw Object.assign(new Error("worker relay preflight failed: network error"), { _phase: "init" });
  }

  if (!response.ok) {
    throw Object.assign(new Error(`worker relay preflight failed: HTTP ${response.status}`), { _phase: "init" });
  }
  return { endpoint: "/jobs/agent-invoke", harness: "codex", status: response.status };
}

function summarizeProcessError(error) {
  const lines = [
    ...(error?.stdout ? String(error.stdout).split(/\r?\n/) : []),
    ...(error?.stderr ? String(error.stderr).split(/\r?\n/) : []),
  ]
    .map((line) => redactLogLine(line.trim()))
    .filter(Boolean);
  const tail = lines.slice(-12).join(" | ");
  return tail || redactLogLine(error?.message ?? "unknown failure");
}

/** Every text a secret of this job could appear as, longest first. Listed once per run: logs can be long. */
function secretTexts() {
  const texts = new Set();
  for (const [name, raw] of Object.entries(process.env)) {
    // The workflow also keeps these two addresses as secrets.
    const address = ["SUPABASE_URL", "WORKER_BASE_URL"].includes(name);
    const trimmed = raw?.trim() ?? "";
    const value = address ? trimmed.replace(/\/+$/, "") : trimmed;
    // A very short value would blank out ordinary text.
    if (!(address || /TOKEN|SECRET|PASSW|CREDENTIAL|KEY$/i.test(name)) || value.length < 8) continue;
    texts
      .add(value)
      .add(encodeURIComponent(value))
      .add(JSON.stringify(value).slice(1, -1))
      .add(basicCredential(value));
  }
  return [...texts].sort((a, b) => b.length - a.length);
}

function redactSecrets(text) {
  secretList ??= secretTexts();
  return secretList.reduce((result, secret) => result.replaceAll(secret, "[redacted]"), text);
}

function redactSecretsDeep(value) {
  if (typeof value === "string") return redactSecrets(value);
  if (!value || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(redactSecretsDeep);
  return Object.fromEntries(
    Object.entries(value).map(([key, nested]) => [redactSecrets(key), redactSecretsDeep(nested)]),
  );
}

/** A copy that is safe to print and store: no secrets and no fields a failed command adds. */
function reportableError(err, notes) {
  const cause = err?.cause?.message ? ` (cause: ${err.cause.message})` : "";
  const message = redactSecrets([`${err?.message ?? String(err)}${cause}`, ...notes].join("; "));
  const frames = String(err?.stack ?? "").split("\n").filter((line) => /^\s+at /.test(line));
  const error = new Error(message);
  error.stack = redactSecrets([`Error: ${message}`, ...frames].join("\n"));
  return error;
}

function redactLogLine(line) {
  return redactSecrets(line)
    .replace(/(token|secret|key|authorization|password)=\S+/gi, "$1=[redacted]")
    .replace(/gh[pousr]_[A-Za-z0-9_]{20,}/g, "[redacted-token]")
    .replace(/[A-Za-z0-9+/]{80,}={0,2}/g, "[redacted-blob]");
}

async function markBootstrapFailure({ bootstrap_job_id, run_id, error }) {
  const url = process.env.SUPABASE_URL;
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!url || !key) return;

  const { createClient } = await import("@supabase/supabase-js");
  const supabase = createClient(url, key, { auth: { persistSession: false } });
  const failure = {
    code: "bootstrap_runner_failed",
    message: error?.message ?? "Bootstrap runner failed",
  };

  // The client returns most errors instead of throwing them.
  const problems = [];
  async function update(table, row, id) {
    try {
      const { error: problem } = await supabase.from(table).update(row).eq("id", id);
      if (problem) problems.push(`${table}: ${problem.message}`);
    } catch (problem) {
      problems.push(`${table}: ${problem?.message}`);
    }
  }

  await update("bootstrap_jobs", { status: "failed", error: failure }, bootstrap_job_id);
  if (run_id) await update("agent_runs", { status: "failed", end_time: new Date().toISOString() }, run_id);
  if (problems.length) throw new Error(problems.join("; "));
}

function summarizeSynthesisBundle(bundle) {
  const sidecar = bundle?.synthesis?.pipelineReadme?.sidecar;
  const phases = Array.isArray(sidecar?.phases) ? sidecar.phases : [];
  return {
    discovery_artifact_count: bundle?.discovery?.harnessRuns?.length ?? 0,
    architecture_present: Boolean(bundle?.synthesis?.architecture?.markdown),
    pipeline_readme_present: Boolean(bundle?.synthesis?.pipelineReadme?.markdown),
    pipeline_phase_count: phases.filter((phase) => phase?.id || phase?.phase_id).length,
    spec_registry_present: Boolean(bundle?.synthesis?.specRegistry?.markdown),
    harness_consensus_count: bundle?.synthesis?.harnessConsensus?.length ?? 0,
  };
}

/**
 * Reads the synthesis output written by pipeline-init from the working directory.
 * Pipeline-init writes .pipeline/synthesis/ after a brownfield run.
 */
export async function readSynthesisBundle(workDir) {
  async function readDoc(candidates) {
    for (const candidate of candidates) {
      const doc = await readDocCandidate(workDir, candidate);
      if (doc) return doc;
    }
    return { markdown: "", sidecar: {} };
  }

  async function readDiscoveryArtifact(name) {
    try {
      const raw = await readCheckoutFile(workDir, `.pipeline/artifacts/synthesis/${name}`);
      return JSON.parse(raw);
    } catch {
      return null;
    }
  }

  const codeDiscovery = await readDiscoveryArtifact("current-state-discovery.code.json");
  const docsDiscovery = await readDiscoveryArtifact("current-state-discovery.docs.json");
  const diagramsDiscovery = await readDiscoveryArtifact("current-state-discovery.diagrams.json");
  const gitDiscovery = await readDiscoveryArtifact("current-state-discovery.git.json");
  const testsDiscovery = await readDiscoveryArtifact("current-state-discovery.tests.json");
  const bootstrapArtifacts = await readBootstrapArtifacts(workDir);

  return {
    discovery: {
      harnessRuns: [
        ["code", codeDiscovery],
        ["docs", docsDiscovery],
        ["diagrams", diagramsDiscovery],
        ["git", gitDiscovery],
        ["tests", testsDiscovery],
      ]
        .filter(([, output]) => Boolean(output))
        .map(([role, output]) => ({
          harness: "pipeline-init",
          role,
          toolCalls: [],
          output,
        })),
      consensusSet: ["ARCHITECTURE.md", "PIPELINE-README.md", "SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.md"],
    },
    synthesis: {
      architecture: await readDoc([
        { path: ".pipeline/artifacts/roadmap/ARCHITECTURE.html", sidecar: ".pipeline/artifacts/roadmap/ARCHITECTURE.json", source_role: "pipeline_specs_canonical" },
        { path: ".pipeline/artifacts/roadmap/ARCHITECTURE.json", source_role: "generated_sidecar" },
        { path: ".pipeline/artifacts/roadmap/ARCHITECTURE.jsonl", source_role: "generated_sidecar" },
        { markdown: ".pipeline/artifacts/roadmap/ARCHITECTURE.md", sidecar: ".pipeline/artifacts/roadmap/ARCHITECTURE.json" },
        { markdown: ".pipeline/synthesis/ARCHITECTURE.md", sidecar: ".pipeline/synthesis/ARCHITECTURE.json" },
      ]),
      pipelineReadme: await readDoc([
        { path: ".pipeline/artifacts/roadmap/PIPELINE-README.html", sidecar: ".pipeline/artifacts/roadmap/PIPELINE-README.json", source_role: "pipeline_specs_canonical" },
        { path: ".pipeline/artifacts/roadmap/PIPELINE-README.json", source_role: "generated_sidecar" },
        { path: ".pipeline/artifacts/roadmap/PIPELINE-README.jsonl", source_role: "generated_sidecar" },
        { markdown: ".pipeline/artifacts/roadmap/PIPELINE-README.md", sidecar: ".pipeline/artifacts/roadmap/PIPELINE-README.json" },
        { markdown: ".pipeline/synthesis/PIPELINE-README.md", sidecar: ".pipeline/synthesis/PIPELINE-README.json" },
      ]),
      specRegistry: await readDoc([
        {
          path: ".pipeline/specs/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.html",
          sidecar: ".pipeline/specs/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.json",
          source_role: "pipeline_specs_canonical",
        },
        {
          path: ".pipeline/specs/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.json",
          source_role: "generated_sidecar",
        },
        {
          path: ".pipeline/specs/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.jsonl",
          source_role: "generated_sidecar",
        },
        {
          markdown: ".pipeline/specs/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.md",
          sidecar: ".pipeline/specs/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.json",
        },
        {
          markdown: ".pipeline/synthesis/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.md",
          sidecar: ".pipeline/synthesis/SPEC-GOVERNANCE-CANONICAL-SPEC-REGISTRY.json",
        },
      ]),
      harnessConsensus: ["pipeline-init"],
      bootstrapArtifacts,
    },
  };
}

async function readDocCandidate(workDir, candidate) {
  if (candidate.markdown) {
    return readMarkdownDocCandidate(workDir, candidate);
  }

  if (!isAllowedPipelinePath(candidate.path)) return null;
  if (await hasLegacyMarkdownPair(workDir, candidate.path)) return null;
  let raw;
  try {
    raw = await readCheckoutFile(workDir, candidate.path);
  } catch {
    return null;
  }

  const sidecar = await readStructuredSidecar(workDir, candidate);
  const payload = {
    markdown: "",
    sidecar,
    content_type: contentTypeForPath(candidate.path),
    canonical_path: candidate.path,
    digest: sha256Bytes(raw),
    source_role: candidate.source_role ?? "pipeline_specs_canonical",
  };
  const displaySummary = sanitizedDisplaySummary(sidecar);
  if (displaySummary) payload.display_summary = displaySummary;
  return payload;
}

async function hasLegacyMarkdownPair(workDir, candidatePath) {
  if (!candidatePath.endsWith(".json") && !candidatePath.endsWith(".jsonl")) return false;
  const markdownPath = candidatePath.replace(/\.(json|jsonl)$/i, ".md");
  try {
    const entry = await lstat(path.join(workDir, markdownPath));
    // A link is not read, so it must not hide the plain file beside it either.
    if (entry.isSymbolicLink()) noteRefused(markdownPath);
    return entry.isFile();
  } catch {
    return false;
  }
}

async function readMarkdownDocCandidate(workDir, candidate) {
  if (!isAllowedPipelinePath(candidate.markdown)) return null;
  try {
    const markdown = await readCheckoutFile(workDir, candidate.markdown);
    const sidecar = await readStructuredSidecar(workDir, candidate);
    const payload = {
      markdown,
      sidecar,
      content_type: "text/markdown; charset=utf-8",
      canonical_path: candidate.markdown,
      digest: sha256Bytes(markdown),
      source_role: "legacy_markdown",
    };
    const displaySummary = sanitizedDisplaySummary(sidecar);
    if (displaySummary) payload.display_summary = displaySummary;
    return payload;
  } catch {
    return null;
  }
}

async function readStructuredSidecar(workDir, candidate) {
  const sidecarPath = candidate.sidecar ?? (candidate.path?.endsWith(".json") ? candidate.path : null);
  if (!sidecarPath || !isAllowedPipelinePath(sidecarPath)) return {};
  try {
    if (sidecarPath.endsWith(".jsonl")) {
      return await readJsonlArtifactSummary(workDir, sidecarPath);
    }
    const raw = await readCheckoutFile(workDir, sidecarPath);
    return redactArtifactValue(JSON.parse(raw));
  } catch {
    return {};
  }
}

function isAllowedPipelinePath(candidatePath) {
  return (
    typeof candidatePath === "string" &&
    candidatePath.startsWith(".pipeline/") &&
    !candidatePath.includes("..") &&
    !candidatePath.includes("\\") &&
    /\.(md|html|json|jsonl)$/i.test(candidatePath)
  );
}

function contentTypeForPath(candidatePath) {
  if (candidatePath.endsWith(".html")) return "text/html; charset=utf-8";
  if (candidatePath.endsWith(".jsonl")) return "application/x-ndjson";
  if (candidatePath.endsWith(".json")) return "application/json";
  return "text/markdown; charset=utf-8";
}

function sanitizedDisplaySummary(sidecar) {
  const value = sidecar && typeof sidecar === "object" && !Array.isArray(sidecar)
    ? sidecar.display_summary ?? sidecar.summary
    : null;
  return typeof value === "string" && !forbiddenArtifactString(value) ? value.slice(0, 500) : null;
}

function sha256Bytes(raw) {
  return createHash("sha256").update(raw).digest("hex");
}

// Redacted before it is escaped, so that a value is still found. `#` is escaped
// because the runner reads `##[` anywhere in a line as a command.
function printableName(name) {
  return JSON.stringify(redactSecrets(name)).replace(/[^ -~]|#/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);
}

function noteRefused(relative) {
  if (refusedPaths.has(relative)) return;
  refusedPaths.add(relative);
  console.error(`bootstrap: did not read ${printableName(relative)}: it is or passes through a link`);
}

/**
 * The real path of an entry in the checkout. The repository decides what is in
 * there, so a link anywhere below the checkout is refused, wherever it points.
 */
async function checkoutPath(workDir, relative) {
  const root = await realpath(workDir);
  const target = path.join(root, relative);
  // A dangling link has no real path but is still a link; a missing file stays an error.
  const real = await realpath(target).catch(async () => ((await lstat(target)).isSymbolicLink() ? null : target));
  if (!target.startsWith(root + path.sep) || real !== target) {
    noteRefused(relative);
    throw new Error("not a plain path inside the checkout");
  }
  return target;
}

async function readCheckoutFile(workDir, relative) {
  const target = await checkoutPath(workDir, relative);
  if (!(await stat(target)).isFile()) throw new Error("not a regular file");
  return redactSecrets(await readFile(target, "utf8"));
}

async function readBootstrapArtifacts(workDir) {
  const artifactSpecs = [
    {
      kind: "state",
      path: ".pipeline/state/current.json",
      reader: readJsonArtifact,
    },
    {
      kind: "portal_projection",
      path: ".pipeline/state/portal-projection.v1.json",
      reader: readJsonArtifact,
    },
    {
      kind: "portal_projection_events",
      path: ".pipeline/events/portal-projection-events.v1.jsonl",
      reader: readJsonlArtifactSummary,
    },
  ];
  const artifacts = [];

  for (const spec of artifactSpecs) {
    const payload = await spec.reader(workDir, spec.path);
    if (payload) {
      artifacts.push({ kind: spec.kind, path: spec.path, payload });
    }
  }

  let eventNames = [];
  try {
    eventNames = await readdir(await checkoutPath(workDir, ".pipeline/events"));
  } catch {}

  for (const name of eventNames.sort()) {
    if (!name.endsWith(".jsonl") || name === "portal-projection-events.v1.jsonl") continue;
    const artifactPath = `.pipeline/events/${name}`;
    const payload = await readJsonlArtifactSummary(workDir, artifactPath);
    if (payload) {
      artifacts.push({ kind: "events", path: artifactPath, payload });
    }
  }

  return artifacts;
}

async function readJsonArtifact(workDir, relative) {
  try {
    const raw = await readCheckoutFile(workDir, relative);
    return redactArtifactValue(JSON.parse(raw));
  } catch {
    return null;
  }
}

async function readJsonlArtifactSummary(workDir, relative) {
  try {
    const raw = await readCheckoutFile(workDir, relative);
    const events = raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
      .map((line) => {
        try {
          return summarizeEventLine(JSON.parse(line));
        } catch {
          return { malformed: true };
        }
      });
    return {
      line_count: events.length,
      first_event: events[0] ?? null,
      last_event: events.at(-1) ?? null,
    };
  } catch {
    return null;
  }
}

function summarizeEventLine(value) {
  const event = value && typeof value === "object" && !Array.isArray(value) ? value : {};
  return redactArtifactValue({
    schema: event.schema,
    phase: event.phase,
    level: event.level,
    status: event.status,
    lifecycle_status: event.lifecycle_status,
    transition: event.transition,
    message: event.message,
    artifact_path: event.artifact_path,
    sha256: event.sha256,
    at: event.at ?? event.timestamp,
  });
}

function redactArtifactValue(value) {
  if (typeof value === "string") return redactLogLine(value);
  if (!value || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(redactArtifactValue);
  return Object.fromEntries(
    Object.entries(value).map(([key, nested]) => [
      key,
      /authorization|token|secret|private_key|service_role|webhook_secret|hmac|ciphertext|nonce|raw_spec|raw_diff|provider_payload|local_env/i.test(key)
        ? "[redacted]"
        : redactArtifactValue(nested),
    ])
  );
}

function forbiddenArtifactString(value) {
  return /Bearer|Authorization|ghp_|service_role|private_key|webhook_secret|hmac|ciphertext|nonce|raw_spec|raw_diff|provider_payload|local_env|\/home\/|\/mnt\/|\/Users\/|[A-Za-z]:\\/i.test(value);
}

// Emit function that logs to stdout — used in dry-run mode when no Supabase is available
let _consoleSeq = 0;
export async function consoleEmitEvent({ bootstrap_job_id, phase, level = "info", message, data }) {
  _consoleSeq += 1;
  const row = { bootstrap_job_id, seq: _consoleSeq, phase, level, message, at: new Date().toISOString() };
  console.log(JSON.stringify(row));
  return row;
}

// Run when invoked directly
if (process.argv[1] && process.argv[1].endsWith("run.mjs")) {
  const args = parseArgs(process.argv.slice(2));
  const canEmitToSupabase = Boolean(process.env.SUPABASE_URL && process.env.SUPABASE_SERVICE_ROLE_KEY);
  const emitFn = args.dryRun && !canEmitToSupabase ? consoleEmitEvent : emitEvent;
  run({ emitFn }).catch((err) => {
    console.error(err);
    process.exit(1);
  });
}
