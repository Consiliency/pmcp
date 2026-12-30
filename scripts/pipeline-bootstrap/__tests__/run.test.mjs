// Offline tests for run.mjs. Every credential here is synthetic. The clone runs
// against a local bare repository and Supabase is a recording stub, so nothing
// needs an install or the network.
import assert from "node:assert/strict";
import { execFile, execFileSync, spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { cp, mkdir, mkdtemp, readFile, readdir, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { after, before, beforeEach, test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const SOURCE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const TOKEN = "synthetic-clone-credential-0123456789";
const HMAC = "synthetic-hmac-secret-0123456789";
const ENCODED = Buffer.from(`x-access-token:${TOKEN}`).toString("base64");
const REPO = "example-owner/example.repo";
const REMOTE = `https://github.com/${REPO}.git`;

const STUB = `
export function createClient() {
  const rows = (globalThis.__rows ??= []);
  return {
    from: (table) => ({
      select: () => ({ eq: () => ({ order: () => ({ limit: async () => ({ data: [], error: null }) }) }) }),
      insert: async (row) => {
        if (globalThis.__down?.events) throw new Error("event endpoint is down");
        rows.push({ table, row });
        return { error: null };
      },
      update: (row) => ({
        eq: async () => {
          if (globalThis.__down?.jobs) return { error: { message: "job table is down" } };
          rows.push({ table, row });
          return { error: null };
        },
      }),
    }),
  };
}
`;

let root;
let scripts;
let run;
let readSynthesisBundle;
let baseEnv;

function git(...args) {
  return execFileSync("git", args, {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
    env: { PATH: process.env.PATH, HOME: path.join(root, "home") },
  });
}

before(async () => {
  root = await mkdtemp(path.join(tmpdir(), "bootstrap-test-"));
  scripts = path.join(root, "scripts");
  const stubDir = path.join(scripts, "node_modules", "@supabase", "supabase-js");
  await mkdir(stubDir, { recursive: true });
  await writeFile(
    path.join(stubDir, "package.json"),
    JSON.stringify({ name: "@supabase/supabase-js", type: "module", exports: "./index.mjs" }),
  );
  await writeFile(path.join(stubDir, "index.mjs"), STUB);
  for (const name of ["run.mjs", "emit-event.mjs", "package.json"]) {
    await cp(path.join(SOURCE, name), path.join(scripts, name));
  }

  const home = path.join(root, "home");
  const bare = path.join(root, "bare.git");
  const seed = path.join(root, "seed");
  await mkdir(home);
  // Only the example repository maps to local disk; any other address stays
  // unreachable because the https transport is refused.
  await writeFile(
    path.join(home, ".gitconfig"),
    `[user]\n\tname = t\n\temail = t@example.invalid\n[url "${pathToFileURL(bare)}"]\n\tinsteadOf = ${REMOTE}\n` +
      `[protocol "https"]\n\tallow = never\n`,
  );
  git("init", "-q", "-b", "main", seed);
  await writeFile(path.join(seed, "package.json"), "{}\n");
  await writeFile(path.join(seed, "docs"), "a file that shares a name with a missing branch\n");
  await writeFile(
    path.join(seed, ".npmrc"),
    "init-author-name=${BOOTSTRAP_HMAC_SECRET}|${BOOTSTRAP_CLONE_TOKEN}\ngit=./planted-git\nignore-scripts=false\n",
  );
  git("-C", seed, "add", "-A");
  git("-C", seed, "commit", "-qm", "seed");
  git("-C", seed, "branch", "feature/one");
  git("-C", seed, "tag", "only-a-tag");
  // A branch whose expected documents are links that leave the checkout.
  git("-C", seed, "switch", "-qc", "linked");
  await mkdir(path.join(seed, ".pipeline", "artifacts", "roadmap"), { recursive: true });
  await symlink("/proc/self/environ", path.join(seed, ".pipeline", "artifacts", "roadmap", "ARCHITECTURE.md"));
  await symlink("/proc/self", path.join(seed, ".pipeline", "events"));
  git("-C", seed, "add", "-A");
  git("-C", seed, "commit", "-qm", "links");
  git("-C", seed, "switch", "-q", "main");
  git("clone", "-q", "--bare", seed, bare);

  baseEnv = { PATH: process.env.PATH, HOME: home, TMPDIR: root };
  ({ run, readSynthesisBundle } = await import(pathToFileURL(path.join(scripts, "run.mjs"))));
});

after(async () => {
  await rm(root, { recursive: true, force: true });
});

beforeEach(() => {
  globalThis.__down = {};
});

/** Runs the bootstrap with a fake exec and returns everything it emitted. */
async function bootstrap({ target_branch = "main", repository_full_name = REPO, requested_mode = "brownfield", env = {}, onExec, ingest }) {
  const saved = { env: process.env, argv: process.argv };
  globalThis.__rows = [];
  const calls = [];
  const posted = [];
  const workspace = await mkdtemp(path.join(root, "workspace-"));
  process.argv = ["node", "test"];
  process.env = {
    ...baseEnv,
    GITHUB_WORKSPACE: workspace,
    GITHUB_STEP_SUMMARY: path.join(workspace, "summary.md"),
    SUPABASE_URL: "http://supabase.invalid",
    SUPABASE_SERVICE_ROLE_KEY: "synthetic-service-role",
    BOOTSTRAP_CLONE_TOKEN: TOKEN,
    BOOTSTRAP_HMAC_SECRET: HMAC,
    WORKER_BASE_URL: "http://worker.invalid",
    WORKER_API_KEY: "synthetic-worker-key",
    BOOTSTRAP_PAYLOAD: JSON.stringify({
      bootstrap_job_id: "job",
      run_id: "run",
      repository_full_name,
      target_branch,
      requested_mode,
      callback: { supabase_url: "", ingest_endpoint: "http://ingest.invalid", hmac_key_id: "v1" },
    }),
    ...env,
  };
  let environmentListings = 0;
  process.env = new Proxy(process.env, {
    ownKeys: (target) => (environmentListings++, Reflect.ownKeys(target)),
  });
  let error = null;
  try {
    await run({
      fetchFn: async (url, options) => {
        if (url === "http://ingest.invalid") {
          posted.push(options.body);
          if (ingest) return ingest();
        }
        return { ok: true, status: 200 };
      },
      execFn: async (command, args, options) => {
        calls.push({ command, args, options });
        return onExec(command, args, options ?? {});
      },
    });
  } catch (caught) {
    error = caught;
  } finally {
    process.env = saved.env;
    process.argv = saved.argv;
  }
  const summary = await readFile(path.join(workspace, "summary.md"), "utf8").catch(() => "");
  const rows = globalThis.__rows;
  return { calls, error, rows, summary, posted, environmentListings, events: rows.filter((r) => r.table === "bootstrap_events").map((r) => r.row) };
}

function describeError(error) {
  // The runner prints the whole error object, so include its hidden fields.
  const seen = [];
  for (let e = error; e; e = e.cause) {
    seen.push(...Object.getOwnPropertyNames(e).map((key) => String(e[key])));
  }
  return seen.join("\n");
}

function assertNoCredential(label, value) {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  for (const secret of [TOKEN, ENCODED]) {
    assert.ok(!text.includes(secret), `${label} holds the clone credential`);
  }
}

const isClone = (command, args) => command === "git" && args.includes("clone");
const nodeFailure = (command, args, stderr, code = 128) =>
  Object.assign(new Error(`Command failed: ${command} ${args.join(" ")}\n${stderr}`), {
    code,
    cmd: `${command} ${args.join(" ")}`,
    stdout: "",
    stderr,
  });

/** Real git, a passing npm, and a pipeline-init that writes one roadmap phase. */
function passing({ npm = async () => ({ stdout: "", stderr: "" }), init = async () => {}, phases = true } = {}) {
  return async (command, args, options) => {
    if (command === "git") return execFileAsync(command, args, options);
    if (command === "npm") return npm(args, options);
    await init(options);
    if (!phases) return { stdout: "", stderr: "" };
    const dir = path.join(options.cwd, ".pipeline", "artifacts", "roadmap");
    await mkdir(dir, { recursive: true });
    await writeFile(path.join(dir, "PIPELINE-README.md"), "# readme\n");
    await writeFile(path.join(dir, "PIPELINE-README.json"), JSON.stringify({ phases: [{ id: "P1" }] }));
    return { stdout: "", stderr: "" };
  };
}

async function readTree(dir) {
  const parts = [];
  for (const entry of await readdir(dir, { recursive: true, withFileTypes: true })) {
    if (entry.isFile()) parts.push(await readFile(path.join(entry.parentPath ?? entry.path, entry.name), "latin1"));
  }
  return parts.join("\n");
}

test("a failing clone emits the credential nowhere", async () => {
  const result = await bootstrap({
    onExec: async (command, args, options) => {
      // Git may repeat its input, so the fake does so in every form it was given.
      throw nodeFailure(command, args, `fatal: ${JSON.stringify(options.env ?? {})} ${TOKEN} ${ENCODED}`);
    },
  });
  assert.match(result.error.message, /clone of example-owner\/example\.repo failed \(exit 128\)/);
  assert.equal(result.calls.length, 1, "a failed clone is not tried again another way");
  assertNoCredential("a command argument", result.calls.map((c) => [c.command, c.args]));
  assertNoCredential("the error", describeError(result.error));
  assertNoCredential("an event or job row", result.rows);
  assertNoCredential("the summary", result.summary);
  assert.ok(result.rows.some((r) => r.table === "bootstrap_jobs" && r.row.status === "failed"));
});

test("a failing clone leaves the credential out of the job log", async () => {
  // Real git, real process: the https transport is refused before any connection.
  const proc = spawnSync(process.execPath, [path.join(scripts, "run.mjs"), "--dry-run"], {
    encoding: "utf8",
    env: { ...baseEnv, BOOTSTRAP_REPO: "example-owner/unmapped", BOOTSTRAP_CLONE_TOKEN: TOKEN },
  });
  assert.equal(proc.status, 1);
  assert.match(proc.stderr, /clone of example-owner\/unmapped failed/);
  assertNoCredential("the job log", proc.stdout + proc.stderr);
});

test("a successful clone authenticates by header and leaves nothing on disk", async () => {
  let checkout = "";
  let remote = "";
  let initEnv;
  const result = await bootstrap({
    target_branch: "feature/one",
    onExec: passing({
      init: async (options) => {
        initEnv = options.env;
        checkout = await readTree(options.cwd);
        // pipeline-init reads the repository name from this remote.
        remote = git("-C", options.cwd, "remote", "get-url", "origin").trim();
        assert.equal(git("-C", options.cwd, "symbolic-ref", "--short", "HEAD").trim(), "feature/one");
      },
    }),
  });
  assert.equal(result.error, null);
  assert.ok(checkout.includes("[remote \"origin\"]"), "the git config was read");
  assertNoCredential("the checkout", checkout);
  assert.match(git("config", "--get", `url.${pathToFileURL(path.join(root, "bare.git"))}.insteadOf`), /github/);
  assert.match(remote, /bare\.git$/);
  assert.ok(checkout.includes(`url = ${REMOTE}`));
  assertNoCredential("a command argument", result.calls.map((c) => [c.command, c.args]));
  assertNoCredential("an event", result.rows);

  const clones = result.calls.filter((c) => isClone(c.command, c.args));
  assert.equal(clones.length, 1);
  const env = clones[0].options.env;
  const config = Object.fromEntries(
    Array.from({ length: Number(env.GIT_CONFIG_COUNT) }, (_, i) => [env[`GIT_CONFIG_KEY_${i}`], env[`GIT_CONFIG_VALUE_${i}`]]),
  );
  assert.deepEqual(config, { "http.https://github.com/.extraheader": `AUTHORIZATION: basic ${ENCODED}` });
  for (const call of result.calls.filter((c) => c !== clones[0])) {
    assertNoCredential(`the environment of ${call.command}`, call.options.env ?? process.env);
  }
  assertNoCredential("the pipeline-init environment", initEnv);
  assert.equal(initEnv.WORKER_API_KEY, "synthetic-worker-key", "pipeline-init keeps the rest");
});

test("inherited git settings cannot trace or redirect the clone", async () => {
  const result = await bootstrap({
    env: { GIT_TRACE_CURL: "1", GIT_TRACE: "/tmp/x", GIT_DIR: "/nowhere" },
    onExec: passing(),
  });
  assert.equal(result.error, null);
  const { env } = result.calls.find((c) => isClone(c.command, c.args)).options;
  assert.deepEqual(Object.keys(env).filter((k) => /^GIT_(TRACE|DIR)/.test(k)), []);
});

for (const [label, branch] of [
  ["absent", "missing"],
  ["absent but named like a file", "docs"],
  ["only a tag", "only-a-tag"],
]) {
  test(`a target branch that is ${label} fails and nothing else runs`, async () => {
    const result = await bootstrap({ target_branch: branch, onExec: passing() });
    assert.match(result.error.message, new RegExp(`branch "${branch}" does not exist in example-owner/example\\.repo`));
    assert.deepEqual([...new Set(result.calls.map((c) => c.command))], ["git"]);
    const failure = result.events.at(-1);
    assert.deepEqual([failure.phase, failure.level], ["clone", "error"]);
  });
}

test("unsafe repository and branch names are refused before git runs", async () => {
  const repositories = [
    "", "name", "a/b/c", "-o/name", "o/-name", "o/..", "o/.", "../name", "o/na me", "o/name\n", "o/name.git",
    "o\\p/name", "o@evil.invalid/name", "o/name?x", 7, null,
  ];
  const branches = [
    "", "-b", "--upload-pack=x", "a..b", "a b", "a\nb", "/a", "a/", "a//b", "a/.b", "a.lock", "a.lock/b", "a.",
    "a~1", "a^", "a:b", "a?", "a*", "a[", "a\\b", "a@{1}", "@", 7, null,
  ];
  const onExec = async () => assert.fail("a command ran");
  for (const repository_full_name of repositories) {
    const { error, calls } = await bootstrap({ repository_full_name, onExec });
    assert.match(error.message, /repository_full_name/, JSON.stringify(repository_full_name));
    assert.equal(calls.length, 0);
  }
  for (const target_branch of branches) {
    const { error, calls } = await bootstrap({ target_branch, onExec });
    assert.match(error.message, /target_branch/, JSON.stringify(target_branch));
    assert.equal(calls.length, 0);
  }
});

test("ordinary repository and branch names are accepted", async () => {
  const seen = [];
  const onExec = async (command, args) => {
    seen.push(args);
    throw nodeFailure(command, args, "fatal: stop here");
  };
  for (const repository_full_name of ["Consiliency/pmcp", "o/.github", "o_corp/a_b-c.d", "0/1"]) {
    await bootstrap({ repository_full_name, onExec });
    assert.ok(seen.at(-1).includes(`https://github.com/${repository_full_name}.git`));
  }
  for (const target_branch of ["main", "release/1.2.x", "user/fix-#12", "a@b", "dépôt"]) {
    await bootstrap({ target_branch, onExec });
    assert.ok(seen.at(-1).includes(target_branch));
  }
});

test("the target repository's .npmrc cannot read job variables or choose the git program", async () => {
  // `npm config get` expands .npmrc exactly as an install does, without one.
  const read = (key, flags, cwd, env) =>
    execFileAsync("npm", ["config", "get", key, ...flags], { cwd, env }).then((r) => r.stdout.trim());
  const got = {};
  const result = await bootstrap({
    onExec: passing({
      npm: async (args, options) => {
        assert.equal(args[0], "install");
        const flags = args.slice(1);
        got.control = await read("init-author-name", [], options.cwd, {
          ...options.env, BOOTSTRAP_HMAC_SECRET: HMAC, BOOTSTRAP_CLONE_TOKEN: TOKEN,
        });
        got.author = await read("init-author-name", flags, options.cwd, options.env);
        got.git = await read("git", flags, options.cwd, options.env);
        got.ignoreScripts = await read("ignore-scripts", flags, options.cwd, options.env);
        got.env = options.env;
        return { stdout: "", stderr: "" };
      },
    }),
  });
  assert.equal(result.error, null);
  assert.equal(got.control, `${HMAC}|${TOKEN}`, "the planted .npmrc does expand a variable it can see");
  assert.equal(got.author, "${BOOTSTRAP_HMAC_SECRET}|${BOOTSTRAP_CLONE_TOKEN}");
  assert.equal(got.git, "git");
  assert.equal(got.ignoreScripts, "true");
  const values = Object.values(got.env).join("\n");
  assert.ok(!/synthetic-/.test(values));
  assert.deepEqual(Object.keys(got.env).filter((k) => !["PATH", "HOME", "TMPDIR"].includes(k)), []);
});

test("a failed npm install is reported and the run goes on", async () => {
  const result = await bootstrap({
    onExec: passing({
      npm: async (args) => {
        throw nodeFailure("npm", args, "npm error code ERESOLVE\nnpm error planted text", 1);
      },
    }),
  });
  assert.equal(result.error, null);
  const warning = result.events.find((e) => e.phase === "install" && e.level === "warn");
  assert.match(warning.message, /npm install failed/);
  assert.deepEqual(warning.data, { exit: "exit 1", npm_code: "ERESOLVE" });
  assert.equal(result.events.find((e) => e.phase === "complete").data.npm_install, "failed");
  assert.match(result.summary, /npm install failed \(exit 1, ERESOLVE\)/);
  assert.ok(!JSON.stringify(result.events).includes("planted text"));
});

test("a passing npm install is reported as such", async () => {
  const result = await bootstrap({ onExec: passing() });
  assert.equal(result.error, null);
  assert.equal(result.events.find((e) => e.phase === "complete").data.npm_install, "ok");
  assert.deepEqual(result.events.filter((e) => e.level !== "info"), []);
  assert.equal(result.summary, "");
});

test("a failing pipeline-init cannot pass the credential on", async () => {
  for (const env of [{}, { BOOTSTRAP_CLONE_TOKEN: "", GITHUB_TOKEN: TOKEN }]) {
    const result = await bootstrap({
      env,
      onExec: passing({
        init: async () => {
          throw nodeFailure("pipeline-init", [], `boom ${TOKEN}`, 1);
        },
      }),
    });
    assert.match(result.error.message, /pipeline-init failed: boom/);
    assertNoCredential("the error", describeError(result.error));
    assertNoCredential("an event or job row", result.rows);
  }
});

test("documents are read only from plain files inside the checkout", async () => {
  const dir = await mkdtemp(path.join(root, "bundle-"));
  const outside = await mkdtemp(path.join(root, "outside-"));
  const roadmap = path.join(dir, ".pipeline", "artifacts", "roadmap");
  const events = path.join(dir, ".pipeline", "events");
  const doc = JSON.stringify({ phase: "OUTSIDE", markdown: "OUTSIDE" });
  await mkdir(roadmap, { recursive: true });
  await mkdir(events, { recursive: true });
  for (const name of ["a.md", "a.json", "a.jsonl", "current.json", "current-state-discovery.code.json"]) {
    await writeFile(path.join(outside, name), doc);
  }
  await writeFile(path.join(roadmap, "PIPELINE-README.md"), "INSIDE");
  await writeFile(path.join(dir, "elsewhere.json"), doc);
  await writeFile(path.join(events, "kept.jsonl"), JSON.stringify({ phase: "KEPT" }));
  // Links as the last part of the path: markdown, sidecar inside the checkout, event log.
  await symlink(path.join(outside, "a.md"), path.join(roadmap, "ARCHITECTURE.md"));
  await symlink("../../../elsewhere.json", path.join(roadmap, "PIPELINE-README.json"));
  await symlink(path.join(outside, "a.jsonl"), path.join(events, "linked.jsonl"));
  // Links as a parent directory.
  await symlink(outside, path.join(dir, ".pipeline", "state"));
  await symlink(outside, path.join(dir, ".pipeline", "artifacts", "synthesis"));

  const text = JSON.stringify(await readSynthesisBundle(dir));
  assert.ok(!text.includes("OUTSIDE"), text);
  assert.ok(text.includes("INSIDE") && text.includes("KEPT"));

  const linked = await mkdtemp(path.join(root, "bundle-"));
  await symlink(path.join(dir, ".pipeline"), path.join(linked, ".pipeline"));
  assert.ok(!/INSIDE|KEPT/.test(JSON.stringify(await readSynthesisBundle(linked))));

  // The checkout itself may be reached through a link.
  await symlink(dir, path.join(root, "alias"));
  assert.ok(JSON.stringify(await readSynthesisBundle(path.join(root, "alias"))).includes("INSIDE"));
});

test("committed links add nothing to the posted bundle", async () => {
  const result = await bootstrap({ target_branch: "linked", onExec: passing() });
  assert.equal(result.error, null);
  const bundle = JSON.parse(result.posted[0]).bundle.synthesis;
  assert.equal(bundle.architecture.markdown, "");
  assert.deepEqual(bundle.bootstrapArtifacts, []);
  assert.equal(bundle.pipelineReadme.markdown, "# readme\n");
});

const JOB_SECRETS = {
  SUPABASE_URL: "http://supabase-host.invalid",
  SUPABASE_SERVICE_ROLE_KEY: "synthetic service role value",
  BOOTSTRAP_HMAC_SECRET: "synthetic-hmac+value/9",
  BOOTSTRAP_CLONE_TOKEN: TOKEN,
  GITHUB_TOKEN: "ghs_12345.synthetic-part.second-part",
  GH_TOKEN: "synthetic-gh-token-value",
  WORKER_BASE_URL: "http://worker-host.invalid/",
  WORKER_API_KEY: "synthetic-worker-key\n",
  OPENAI_API_KEY: "synthetic-openai-key",
  ANTHROPIC_API_KEY: "synthetic-anthropic-key",
  VERCEL_AUTOMATION_BYPASS_SECRET: "synthetic-bypass-value",
  ACTIONS_ID_TOKEN_REQUEST_TOKEN: "synthetic-id-token-value",
  ANOTHER_PASSWORD: "synthetic\"quoted",
};

/** Each secret as it is, in a URL, in JSON and in a git header. */
const secretForms = () =>
  Object.values(JOB_SECRETS).flatMap((raw) => {
    const value = raw.trim().replace(/\/$/, "");
    return [
      value,
      encodeURIComponent(value),
      JSON.stringify(value).slice(1, -1),
      Buffer.from(`x-access-token:${value}`).toString("base64"),
    ];
  });

function assertNoJobSecret(label, value) {
  const strings = [];
  (function walk(node) {
    if (typeof node === "string") strings.push(node);
    else if (node && typeof node === "object") Object.entries(node).forEach((entry) => entry.forEach(walk));
  })(value);
  const text = strings.join("\n");
  for (const form of secretForms()) assert.ok(!text.includes(form), `${label} holds ${form}`);
}

const everySecret = () => secretForms().map((form) => `x ${form} y`);

test("a failure message holds no secret of the job, whatever surrounds it", async () => {
  const result = await bootstrap({
    env: { ...JOB_SECRETS, EMPTY_SECRET: "", SHORT_TOKEN: "v1" },
    onExec: passing({
      init: async () => {
        // The last twelve lines are kept, so put everything on one.
        throw nodeFailure("pipeline-init", [], `boom v1 ${everySecret().join(" ")}`, 1);
      },
    }),
  });
  assert.match(result.error.message, /pipeline-init failed: boom v1 x \[redacted/);
  assertNoJobSecret("the error", describeError(result.error));
  assertNoJobSecret("an event or job row", result.rows);
});

test("an ingest reply cannot carry a secret into an event", async () => {
  const result = await bootstrap({
    env: JOB_SECRETS,
    onExec: passing(),
    ingest: () => ({ ok: false, status: 500, text: async () => everySecret().join(" ") }),
  });
  assert.match(result.error.message, /Ingest endpoint returned 500/);
  assertNoJobSecret("the error", describeError(result.error));
  assertNoJobSecret("an event or job row", result.rows);
});

test("a secret in the payload does not reach an event", async () => {
  const result = await bootstrap({ repository_full_name: `o/${TOKEN}?`, onExec: async () => assert.fail("a command ran") });
  assert.match(result.events[0].message, /received for o\/\[redacted\]/);
  assertNoCredential("an event or job row", result.rows);
});

test("collected documents hold no secret of the job", async () => {
  const result = await bootstrap({
    env: JOB_SECRETS,
    onExec: passing({
      init: async ({ cwd }) => {
        const write = async (relative, text) => {
          const file = path.join(cwd, ".pipeline", relative);
          await mkdir(path.dirname(file), { recursive: true });
          await writeFile(file, text);
        };
        const values = JSON.stringify({ note: everySecret(), [`x ${TOKEN}`]: 1, message: everySecret().join(" ") });
        await write("artifacts/roadmap/ARCHITECTURE.md", `KEPT ${everySecret().join(" ")}`);
        await write("artifacts/roadmap/ARCHITECTURE.json", values);
        await write("artifacts/synthesis/current-state-discovery.code.json", values);
        await write("state/current.json", values);
        await write("events/a.jsonl", values);
      },
    }),
  });
  assert.equal(result.error, null);
  const body = JSON.parse(result.posted[0]);
  assert.equal(body.bundle.discovery.harnessRuns.length, 1);
  assert.match(body.bundle.synthesis.architecture.markdown, /^KEPT x \[redacted/);
  assertNoJobSecret("the bundle", body);
  const { markdown, digest } = body.bundle.synthesis.architecture;
  assert.equal(digest, createHash("sha256").update(markdown).digest("hex"), "the digest is of the posted text");
});

test("the job is marked failed when no event can be written", async () => {
  globalThis.__down = { events: true };
  const result = await bootstrap({ onExec: async () => assert.fail("a command ran") });
  const job = result.rows.find((r) => r.table === "bootstrap_jobs");
  assert.equal(job.row.status, "failed");
  assert.ok(result.rows.some((r) => r.table === "agent_runs" && r.row.status === "failed"));
  assert.match(result.error.message, /event endpoint is down/);
});

test("both the failure and the event outage are reported", async () => {
  const result = await bootstrap({
    onExec: async (command, args) => {
      globalThis.__down = { events: true };
      throw nodeFailure(command, args, "fatal: no");
    },
  });
  const both = /clone of .* failed .*could not be recorded as an event: event endpoint is down/s;
  assert.match(result.error.message, both);
  assert.match(describeError(result.error), both);
  assert.match(result.rows.find((r) => r.table === "bootstrap_jobs").row.error.message, both);
});

test("a job that cannot be marked failed is reported", async () => {
  const result = await bootstrap({
    onExec: async (command, args) => {
      globalThis.__down = { events: true, jobs: true };
      throw nodeFailure(command, args, "fatal: no");
    },
  });
  assert.match(result.error.message, /clone of .* event endpoint is down.*could not be marked failed: .*job table is down/s);
});

test("pipeline-init receives only the variables it reads", async () => {
  let env;
  const capture = passing({ init: async (options) => (env = options.env) });
  const given = {
    ...JOB_SECRETS,
    CI: "true",
    PHASE_LOOP_CLAUDE_ROUTE: "claude_print",
    ACTIONS_ID_TOKEN_REQUEST_URL: "http://id.invalid",
    GITHUB_ENV: "/tmp/env",
    GITHUB_PATH: "/tmp/path",
    NODE_OPTIONS: "",
  };
  assert.equal((await bootstrap({ env: given, onExec: capture })).error, null);
  assert.deepEqual(Object.keys(env).sort(), [
    "ANTHROPIC_API_KEY", "CI", "GH_TOKEN", "HOME", "OPENAI_API_KEY", "PATH", "PHASE_LOOP_CLAUDE_ROUTE",
    "PIPELINE_NONINTERACTIVE", "TMPDIR", "WORKER_API_KEY", "WORKER_BASE_URL",
  ]);
  assert.equal(env.GH_TOKEN, JOB_SECRETS.GH_TOKEN);
  assert.equal(env.WORKER_API_KEY, JOB_SECRETS.WORKER_API_KEY);
});

test("clone errors say what to check", async () => {
  const failing = async (command, args) => {
    throw nodeFailure(command, args, "fatal: no");
  };
  const refused = await bootstrap({ onExec: failing });
  assert.match(refused.error.message, /check the repository name and the clone token's access/);
  for (const target_branch of ["refs/heads/main", "refs/tags/v1"]) {
    const full = await bootstrap({ target_branch, onExec: async () => assert.fail("a command ran") });
    assert.match(full.error.message, /target_branch must be the short branch name/);
  }
  const none = await bootstrap({ env: { BOOTSTRAP_CLONE_TOKEN: "" }, onExec: failing });
  assert.match(none.error.message, /BOOTSTRAP_CLONE_TOKEN or GITHUB_TOKEN required/);
  assert.equal(none.events.at(-1).phase, "clone");
});

test("the secrets of the job are listed once per run", async () => {
  const events = (count) =>
    passing({
      init: async ({ cwd }) => {
        const dir = path.join(cwd, ".pipeline", "events");
        await mkdir(dir, { recursive: true });
        await writeFile(path.join(dir, "a.jsonl"), `${JSON.stringify({ phase: "p", message: `m ${TOKEN}` })}\n`.repeat(count));
      },
    });
  for (const count of [1, 300]) {
    const result = await bootstrap({ onExec: events(count) });
    assert.equal(result.error, null);
    assert.equal(result.environmentListings, 1);
  }
  // The next run holds other secrets.
  const next = await bootstrap({ env: { BOOTSTRAP_CLONE_TOKEN: "another-synthetic-value" }, repository_full_name: "o/another-synthetic-value?" });
  assert.match(next.events[0].message, /received for o\/\[redacted\]/);
});

test("missing roadmap phases name the documents that were refused", async () => {
  const outside = await mkdtemp(path.join(root, "outside-"));
  await writeFile(path.join(outside, "unrelated.jsonl"), "{}");
  const link = passing({
    phases: false,
    init: async ({ cwd }) => {
      const roadmap = path.join(cwd, ".pipeline", "artifacts", "roadmap");
      await mkdir(roadmap, { recursive: true });
      await symlink("nowhere.json", path.join(roadmap, "ARCHITECTURE.json"));
      await writeFile(path.join(cwd, "plain.json"), JSON.stringify({ phases: [{ id: "P1" }] }));
      await symlink("../../../plain.json", path.join(roadmap, "PIPELINE-README.json"));
      await symlink(outside, path.join(cwd, ".pipeline", "events"));
    },
  });
  const odd = passing({
    phases: false,
    init: async ({ cwd }) => {
      await mkdir(path.join(cwd, ".pipeline", "events"), { recursive: true });
      await symlink("nowhere", path.join(cwd, ".pipeline", "events", "a##[error]\u202e\u0085.jsonl"));
    },
  });
  const oddName = (await bootstrap({ onExec: odd })).error.message;
  assert.ok(oddName.includes('".pipeline/events/a\\u0023\\u0023[error]\\u202e\\u0085.jsonl"'), oddName);
  const { error } = await bootstrap({ onExec: link });
  assert.match(error.message, /did not produce canonical roadmap phases; not read because of a link: /);
  assert.ok(error.message.includes('".pipeline/artifacts/roadmap/PIPELINE-README.json"'));
  assert.ok(error.message.includes('".pipeline/artifacts/roadmap/ARCHITECTURE.json"'), "a dangling link is named");
  assert.ok(error.message.includes('".pipeline/events"'));
  assert.ok(!error.message.includes("unrelated"), "a linked directory is not even listed");

  // Nothing carries over into the next run.
  const clean = await bootstrap({ onExec: passing({ phases: false }) });
  assert.match(clean.error.message, /did not produce canonical roadmap phases$/);
});

test("a linked markdown file does not discard its plain sidecar", async () => {
  const dir = await mkdtemp(path.join(root, "bundle-"));
  const roadmap = path.join(dir, ".pipeline", "artifacts", "roadmap");
  await mkdir(roadmap, { recursive: true });
  await writeFile(path.join(dir, "outside.md"), "LINKED");
  await symlink("../../../outside.md", path.join(roadmap, "PIPELINE-README.md"));
  await writeFile(path.join(roadmap, "PIPELINE-README.json"), JSON.stringify({ phases: [{ id: "P1" }] }));
  const { pipelineReadme } = (await readSynthesisBundle(dir)).synthesis;
  assert.deepEqual(pipelineReadme.sidecar.phases, [{ id: "P1" }]);
  assert.equal(pipelineReadme.markdown, "");
});

test("a named pipe is not read as a document", async () => {
  const dir = await mkdtemp(path.join(root, "bundle-"));
  const pipe = path.join(dir, ".pipeline", "state", "current.json");
  await mkdir(path.dirname(pipe), { recursive: true });
  execFileSync("mkfifo", [pipe]);
  // The writer waits for a reader, so a read would return its text.
  const writer = spawn("sh", ["-c", 'echo "{}" > "$0"', pipe], { stdio: "ignore" });
  try {
    assert.deepEqual((await readSynthesisBundle(dir)).synthesis.bootstrapArtifacts, []);
  } finally {
    writer.kill();
  }
});

test("a secret that starts another one does not leave its tail", async () => {
  const result = await bootstrap({
    env: { FIRST_TOKEN: "synthetic-start", SECOND_TOKEN: "synthetic-start-and-tail" },
    onExec: passing({
      init: async () => {
        throw nodeFailure("pipeline-init", [], "boom synthetic-start-and-tail.", 1);
      },
    }),
  });
  assert.match(result.error.message, /boom \[redacted\]\.$/);
});

test("a secret does not reach the data of an event", async () => {
  const result = await bootstrap({ requested_mode: `mode ${TOKEN}`, onExec: passing() });
  const warning = result.events.find((e) => e.level === "warn");
  assert.equal(warning.data.requested_mode, "mode [redacted]");
});

test("the cause of a failure is reported without secrets", async () => {
  const result = await bootstrap({
    onExec: passing(),
    ingest: () => {
      throw new TypeError("fetch failed", { cause: new Error(`refused for ${TOKEN}`) });
    },
  });
  assert.match(result.error.message, /^fetch failed \(cause: refused for \[redacted\]\)$/);
  assertNoCredential("an event or job row", result.rows);
});
