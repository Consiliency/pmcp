# Detailed plan: isolate the test suite's filesystem context (cwd + ancestor chain) — #261 and the ~107-test npm artifact

> **Status (2026-12-26):** done (Consiliency/pmcp#266). Unticked boxes below
> were never updated.

## Task
Close the *filesystem-context* half of the hermeticity work in Consiliency/pmcp#235 — the part where a test's **cwd and its ancestor chain** leak the developer's real filesystem into assertions:

- **#261** — `tests/test_refusal_remedies.py::test_a_consent_refusal_reaches_the_operator_as_one_warning_naming_its_remedy` sees **two** consent-refusal warnings instead of one, the extra naming the developer's real `~/.pmcp/manifest.yaml`.
- **The ~107-test npm-identity artifact** — on a host where an ancestor of the effective cwd contains `package.json` or `node_modules`, ~107 npm-identity tests flip from resolving to refusing.

This is **slice A of three**. #235 exceeds the bounded-plan threshold (~4 concerns / ~35 files), so it is split; slices B (module-state resets) and C (deterministic time / #226) get their own plans. See *Out of scope* below.

## Execution Policy
- execute: effort=medium, reason=small diff but subtle ordering/opt-out semantics in an autouse fixture that every test inherits

## Research summary
Three Explore surveys plus direct reads. The two symptoms share one root: **production walks up from the effective cwd, and no fixture isolates cwd.**

- **#261's real mechanism** (not what the issue guessed): `manifest/loader.py::_find_project_manifest` anchors on `current = Path.cwd().resolve()` (`:633`) and stops at `home_root = Path.home().resolve()` (`:637`) — a guard added by #243 so a startup under `$HOME` doesn't prompt the operator to approve their own config. `tests/conftest.py:62 isolate_trust_store` is autouse and redirects `HOME` to a fake sibling of `tmp_path`, so `home_root` is **not an ancestor of the real cwd**; the guard never fires, the walk climbs past the real `/home/<user>`, finds the real `~/.pmcp/manifest.yaml`, and gates it as a **project** overlay (hence "Ignoring *project* manifest overlay"). **The isolation fixture causes the failure.** The walk already stops at `temp_root` (`:636`), so starting under tempdir fixes it. It is *not* import-time capture: `DEFAULT_USER_MANIFEST_PATHS` (`manifest/loader.py:27`) has no consumers, and `_overlay_manifest_paths()` (`:684`) resolves `Path.home()` at call time deliberately.
- **The npm walk is correct and must not change.** `npm_resolver.py::_has_local_prefix` (`:158`) iterates `(start, *start.parents)` (`~:178-186`) with **no** temp or home stop — deliberately, because its docstring replicates npm's own rule (`@npmcli/config/lib/index.js:695-716`, verified empirically). `/tmp/package.json` really would give npm a local prefix. Adding a stop would diverge pmcp from npm and weaken an S-01-adjacent guarantee. **The fix belongs in the test layer.**
- **Two distinct pollution entry points**, which is why this reproduces inconsistently: (1) tests that `monkeypatch.chdir(tmp_path)` walk up through `/tmp` — `conftest.py:14-16` records `/tmp/package.json` *and* `/tmp/node_modules` present on the dev host for #195; (2) tests that do **not** chdir walk up from the rootdir — in a `/mnt/<volume>/worktrees/...` checkout that reaches a `node_modules` at the volume root, which is the observed ~107-failure case. This host is currently clean at both `/tmp` and every ancestor of the repo, so the artifact is invisible here and glaring elsewhere.
- **No cwd-isolation fixture exists.** `tests/conftest.py` has exactly three autouse fixtures — `isolate_trust_store` (`:62`), `_reset_dotenv_provenance` (`:151`), `_no_live_npm_registry` (`:168`) — and none chdir. The `/tmp` hazard is captured only as a module docstring (`:3-28`): "documentation is not isolation."
- **Two constraints any autouse chdir must respect**: `conftest.py:89-92` records that `test_registry.py::test_default_cache_path_is_not_cwd_relative` uses `tmp_path` as its **stand-in for cwd** and asserts a `~`-derived path is not under it (this is why the fake home is a *sibling* of `tmp_path`, measured not stylistic); and `conftest.py:18-22` states a test asserting a refusal "must not rely on cwd unless cwd IS its subject." Both need an opt-out.
- **Already closed, do not plan work for it**: #235's "mark or stub the network test" (T-01) is done suite-wide — `conftest.py:169` `_no_live_npm_registry` is autouse and its finalizer (`:188-191`) *fails* any test reaching `registry.npmjs.org`; `:196` `fake_npm_registry` stubs the packument fetch; the only real-network tests (`test_integration.py:219/281/341`) carry `@pytest.mark.live` + `skip_no_servers` with the marker registered at `pyproject.toml:188`.

## Changes

### `tests/conftest.py` (modify)
- `isolate_cwd` — **add** — a new **autouse** fixture that `monkeypatch.chdir(...)` into a per-test directory that is a **SIBLING** of `tmp_path`, obtained via `tmp_path_factory.mktemp("cwd")` — **never** a child such as `tmp_path / "cwd"` (panel finding, grok). A child makes every `package.json` / `.mcp.json` / `pyproject.toml` a test writes into `tmp_path` an **ancestor of cwd**, re-creating the exact ambient-prefix hazard this slice removes; the fake home is a sibling of `tmp_path` for the same measured reason (`conftest.py:89-92`). This makes `_find_project_manifest`'s existing `temp_root` stop (`manifest/loader.py:636`) fire immediately, which is the whole #261 fix. **Declare the `isolate_trust_store` dependency explicitly** (request it as a fixture argument) — pytest does not guarantee autouse ordering, so "must run after" is not enforceable by declaration order alone.
- `isolate_cwd` opt-out — **add** — honour a marker (e.g. `@pytest.mark.real_cwd`) that skips the chdir, scoped **narrowly to tests whose subject is the invocation cwd**. Register it in `pyproject.toml` alongside `live`. Two corrections to the original rationale (panel finding, grok): (i) `test_registry.py::test_default_cache_path_is_not_cwd_relative` does **not** need the marker — it already `monkeypatch.chdir(tmp_path)` itself (`test_registry.py:231-236`), so an autouse chdir does not break it; what broke it historically was nesting the fake HOME under `tmp_path`, a different thing. (ii) `conftest.py:18-22` is a **writing rule** for refusal tests, not a list of tests to exempt — exempting refusal tests from `isolate_cwd` would PRESERVE the "green for the wrong reason" ambient-prefix hazard that docstring warns about. Such tests should construct their own local prefix (as `GATE_CASES` / `test_the_local_prefix_walk_starts_at_the_effective_cwd` already do).
- `assert_clean_ancestor_chain` — **add** — a session-scoped guard that walks **ONLY the chain the tests will actually use after `isolate_cwd`** — i.e. the ancestors of `tmp_path_factory.getbasetemp()` / `tempfile.gettempdir()` — and fails **once**, naming the polluting path and the consequence ("npm-identity tests invert to refusals"). **It must NOT walk `Path.cwd()`** (panel finding, grok — this was a blocking defect in the first draft): a session-scoped fixture observes the *invocation* directory (the repo), never the per-test isolated cwd, so walking it would fail the whole session on a host with a volume-root `node_modules` **even though `isolate_cwd` has already moved every test off that chain** — keeping red exactly the hosts this slice exists to fix, and contradicting Verification 5. Detection is the honest answer only for the `/tmp` case, which `isolate_cwd` genuinely cannot escape (pytest's `tmp_path` lives under `tempfile.gettempdir()`) — **an assumption worth stating: this holds only under pytest's default temp layout. If `--basetemp` or `TMPDIR` relocates the temp root, the guard's chain and `isolate_cwd`'s escape-hatch both move with it, and the guard must follow `tmp_path_factory.getbasetemp()` rather than assume `/tmp` (re-panel note, grok). This repo sets no `basetemp` override today**; repo/volume-root pollution is *isolated*, not detected. The production walk is untouched either way.
- module docstring (`:3-28`) — **modify** — replace the "documentation is not isolation" caveat with a pointer to the two new fixtures, keeping the #195 history note.

### `pyproject.toml` (modify)
- `[tool.pytest.ini_options] markers` — **add** — register `real_cwd` (mirroring how `live` is registered at `:188`) so the opt-out marker does not warn.

### Out of scope (deliberately — separate bounded plans)
- **Slice B — module-state resets**: new `clear_*` helpers for `registry.py:26/27 _IN_PROCESS_CACHE/_IN_PROCESS_TASKS`, `transport/http.py:55/67/103 _metrics/_rl_store/_prom_counters`, `npm_resolver.py:615 _resolver`; wire existing `clear_version_cache()` (`version_checker.py:2000`) and `reset_pmcp_introduced_keys()` (`env_store.py:305`, currently reset only in three per-file fixtures) into an autouse fixture.
- **Slice C — deterministic time / #226**: a `poll_until`/`eventually` helper (none exists), the #226 barrier fix (`test_client_manager.py:2156`, assertion `:2176`; sibling `:2235`), and the wall-clock threshold class.
- **#262** — policy discovery freezes `Path.home()` at import (`policy/policy.py:83-88`); latent, filed separately.
- **`npm_resolver._has_local_prefix`** — must NOT be changed; it faithfully replicates npm.

## Documentation impact
- `tests/conftest.py` module docstring — modify — as above; it is the suite's canonical hermeticity note and would otherwise describe a hazard that is now fixed.
- `CHANGELOG.md` — **none**. Test-only isolation change with no user-visible behaviour change; production code is untouched. (Conscious decision: the `changelog` CI gate requires an entry only for `src/` changes, and this plan touches no `src/`.)

## Dependencies & order
1. Register the `real_cwd` marker **before** the fixture uses it, or the opt-out warns.
2. `isolate_cwd` must run **after** `isolate_trust_store` (fixture ordering), since the fake home must exist before the chdir for the `$HOME`-vs-cwd relationship to be the intended one.
3. The ancestor guard is independent and can land first — it is the cheapest way to make the ~107-failure mode self-explaining even before the chdir lands.
4. No dependency on slice C. **Not file-disjoint from slice B**: B adds autouse module-state resets to this same `tests/conftest.py`, so whichever lands second rebases (panel finding, grok — the earlier "all three are file-disjoint" claim was wrong).

## Verification
`automation.suite_command`: `uv run pytest -q -p no:cacheprovider`

1. **#261 closes** — **the cwd precondition is load-bearing** (panel finding, grok): run from a working directory that is a **descendant of the real `$HOME`** and that real home must contain `~/.pmcp/manifest.yaml`. e.g. `cd ~/code/pmcp && uv run pytest -q -p no:cacheprovider "tests/test_refusal_remedies.py::test_a_consent_refusal_reaches_the_operator_as_one_warning_naming_its_remedy"`. Run from a cwd already under `tempfile.gettempdir()` the test **passes even on `main`** (the `$HOME` escape never happens), so a green run from the wrong cwd proves nothing.
2. **Mutation for #261**: with that same cwd precondition, remove the `chdir` from `isolate_cwd` → the test goes red with `assert 2 == 1`. State the precondition in the test/plan; the mutation will NOT go red from a tempdir cwd, on CI, or in a `/mnt/...` worktree.
3. **Ancestor guard fires**: create `$(python -c 'import tempfile;print(tempfile.gettempdir())')/package.json`, run any npm-identity test, and assert the suite fails with the single named guard message rather than ~107 scattered refusals; remove the file and confirm green. (Reproduces the exact condition `conftest.py:14-16` documents.)
4. **Opt-out preserved**: `uv run pytest -q -p no:cacheprovider tests/test_registry.py::test_default_cache_path_is_not_cwd_relative` passes — the cwd-subject test must be unaffected (this is the `conftest.py:89-92` regression that a naive autouse chdir would cause).
5. **Entry point (2) — isolation, not detection** (panel finding, grok; previously unverified): plant `node_modules` on an ancestor of the **repo** that is NOT an ancestor of `tempfile.gettempdir()` (mimicking the `/mnt/<volume>` worktree case), then assert (a) the npm-identity tests **pass**, and (b) `assert_clean_ancestor_chain` stays **silent**. This is the case `isolate_cwd` must isolate and the guard must not trip on.
6. **No regression**: full suite on this host shows **no new failures** versus a pre-change baseline captured on the same host in the same session. Expect the count to *drop* if the tempdir chain is polluted.
7. `uv run ruff check tests/conftest.py` and `uv run ruff format --check tests/conftest.py`.

## Acceptance criteria
- [ ] Run from a cwd that is a **descendant of the real `$HOME`** (which holds `~/.pmcp/manifest.yaml`), `test_a_consent_refusal_reaches_the_operator_as_one_warning_naming_its_remedy` passes, and removing the `chdir` from `isolate_cwd` turns it red (`assert 2 == 1`). A run from a tempdir cwd does not exercise this and must not be used as evidence.
- [ ] With `package.json` planted at the tempdir root, the suite fails with ONE guard message naming that path — not a cascade of npm-identity refusals. With `node_modules` planted on a repo-ancestor that is NOT an ancestor of tempdir, npm-identity tests **pass** and the guard stays **silent** (isolated, not detected).
- [ ] `test_registry.py::test_default_cache_path_is_not_cwd_relative` still passes **without needing the `real_cwd` marker**, `real_cwd` is registered in `pyproject.toml`, and the isolated cwd is a **sibling** of `tmp_path` (not a child).
- [ ] `src/` is untouched — in particular `npm_resolver._has_local_prefix` is unchanged, preserving fidelity to npm's local-prefix rule.
- [ ] Full suite shows no new failures against a same-host baseline.
