# Contributing to PMCP

Thank you for your interest in contributing to PMCP (Progressive MCP)!

## Development Setup

```bash
# Clone the repository
git clone https://github.com/Consiliency/pmcp
cd pmcp

# Install with uv (recommended; pmcp needs Python 3.12 or newer, and CI runs
# the full suite on 3.12)
uv sync --all-extras -p 3.12

# Or with pip (the tests need the http extra as well as dev)
pip install -e ".[all]"

# Install Node.js too (CI uses 22): without it the npm identity tests are skipped
```

## Running Tests

Use the scratch-owning runner below in new plans and local runs. It invokes
pytest with the same Python interpreter, so use the prepared project environment.
Each invocation creates a private `pmcp-pytest-*` directory under `$TMPDIR`
(default `/var/tmp`, or the system temp directory on Windows), owns pytest's
`--basetemp` and child temp variables, and removes that directory
after success, failure or interruption once pytest and the processes it left
behind have exited (see `plans/verification-template.md` for platform coverage).
Do not supply a fixed `--basetemp`, including through `PYTEST_ADDOPTS`.

```bash
# The full-suite commands below are for ai or CI. On the shared dev0 host,
# never use -n auto or run the full suite: see AGENTS.md.

# Run all tests (live and slow tests are deselected by default)
uv run --locked python scripts/pytest_temp.py --

# Full suite, parallel with coverage (coverage must stay at or above 60%).
# Hosted CI's exact commands, including its extra reporting flags, live in
# .github/workflows/test.yml and release.yml; windows.yml runs selected tests
# only. So does sdk-qualification.yml, on the newest MCP SDK that pyproject.toml
# allows; it is advisory and can fail when a new SDK comes out.
uv run --locked python scripts/pytest_temp.py -- tests/ -v --tb=short -n auto --dist loadfile --cov --cov-report=xml --cov-report=term-missing

# Run with coverage
uv run --locked python scripts/pytest_temp.py -- --cov=pmcp --cov-report=term-missing

# Run specific test file
uv run --locked python scripts/pytest_temp.py -- tests/test_policy.py -v

# Run the live integration tests (deselected by default). They need network and
# a config file named by absolute path: each test gets its own HOME and
# working directory, so ~/.mcp.json and the project's .mcp.json are not read.
PMCP_CONFIG=/abs/path/mcp.json uv run --locked python scripts/pytest_temp.py -- tests/test_integration.py -m live -v

# Run the slow tier (excluded by default: the redactor's large differentials
# and regex sweeps, and production-limit tests for Skills, resources and the
# modern adapter)
uv run --locked python scripts/pytest_temp.py -- -m 'slow and not live'
```

Put required logs, JUnit and coverage reports in an owned evidence directory
outside scratch. Only if scratch itself is required evidence, opt in with
`scripts/pytest_temp.py --keep-temp -- ...`; record the printed retained path,
purpose, owner and retention deadline, then remove it after archiving when no
active/open thread or PR needs it. See [the plan verification template](plans/verification-template.md).
Do not use broad cleanup globs. Host crashes and power loss cannot run cleanup,
and SIGKILL of the runner is cleaned up after only on Linux, unless its supervisor
process is killed too (elsewhere pytest also keeps running); those cases require
a later ownership/liveness check of the printed path.

CI runs test files across separate worker processes. `--dist loadfile` keeps
each file's tests and module fixtures together. Each worker runs its tests
sequentially, with its own environment, cwd, module globals and temporary files.
The local runner remains sequential unless you supply `-n`.

### Timing in tests

Never assert an upper bound on elapsed wall time (`assert elapsed < 0.2`) — it
fails on a loaded runner even when the code is correct, and it has repeatedly
made this suite flaky. Wait for the property instead: `eventually` from
`tests/_timing.py` polls until it holds, and `Rendezvous` proves that several
coroutines were in flight together. A `timeout=` on either is a hang guard so a
broken test fails loudly, never a measurement to tighten. Lower bounds on a real
timer (`assert elapsed > 8` after `sleep(8.2)`) are safe. See the module
docstring in `tests/_timing.py`.

## Adding a Server to the Manifest

The manifest (`src/pmcp/manifest/manifest.yaml`) contains 90+ MCP servers
that can be provisioned on-demand via `gateway.provision`.

### Steps to Add a New Server

1. Edit `src/pmcp/manifest/manifest.yaml`
2. Add an entry under `servers:`:

```yaml
my-server:
  description: "Brief description of what this server does"
  keywords: [keyword1, keyword2, keyword3]
  risk: {can: [], why: "It only looks up documentation."}  # Required; see below
  install:
    mac: ["npx", "-y", "@scope/server-name"]
    linux: ["npx", "-y", "@scope/server-name"]
    windows: ["npx", "-y", "@scope/server-name"]
  command: "npx"
  args: ["-y", "@scope/server-name"]
  requires_api_key: true          # Set to false if no API key needed
  env_var: "MY_SERVER_API_KEY"    # Required if requires_api_key is true
  # If env_var is a generic name such as API_TOKEN, also set a store key of its
  # own, so two servers do not share one stored credential:
  # secret_key: "MY_SERVER_API_TOKEN"
  # In a new entry with a generic env_var, also mark it. pmcp then never looks
  # up or asks for the generic name, and the server does not inherit it: another
  # service's key may be stored or exported under it.
  # env_var_generic: true
  # Optional: other variables that the package reads. pmcp looks them up in the
  # user's store and passes them to this server only. "required" only if the
  # server cannot work without it and has no other way to get it:
  # further_vars: {MY_SERVER_URL: required, MY_SERVER_REGION: optional}
  # Optional: other variables that the package itself reads and whose name looks
  # like a key's (pmcp.package_keys.looks_like_a_key), also settings such as
  # MAX_TOKENS. pmcp does not look them up, store or ask for them. From
  # pmcp 9.0 on, a server of the catalog inherits no other exported key; until
  # then the list only keeps a name out of the preview in `pmcp doctor`. Look them up in the published source, and
  # leave out what only HTTP mode or another program reads. A name may end in
  # "_*" after the service's own prefix, for example MY_SERVER_SECRET_*:
  # also_reads: [MY_SERVER_PASSWORD]
  env_instructions: "Get your API key from https://..."
  # Optional: names of extra_env variables whose presence (e.g. a self-hosted
  # base URL) makes the credential above unnecessary. Both parties must act —
  # you declare the field here, and an operator must separately supply the
  # named variable via extra_env or an overlay server_env patch — so the field
  # alone never relaxes anything. An unset, self-referencing, or placeholder
  # value fails closed and the credential stays required. It never applies
  # to a remote entry (one with a url).
  api_key_optional_when: ["MY_SERVER_BASE_URL"]
  auto_start: false               # Leave false; see Auto-Start below
```

3. Check that the package is the one the vendor (or the project's author) tells
   people to run, then add it to
   `tests/fixtures/reviewed_manifest_packages.yaml`. The steps are at the top of
   that file, and `tests/test_manifest_packages.py` fails until it is listed.
4. Decide what the server can do (next section). `tests/test_server_risk.py`
   fails until the entry says it.
5. Add tests in `tests/test_manifest.py`
6. Run tests and submit a PR

### Decide What the Server Can Do

Every entry has a `risk` with two parts:

- `can`: a list of `send`, `spend`, `delete` and `computer`. Leave it empty if
  none of them fits.
- `why`: one short sentence for the user, from "It" to a full stop. If `can` is
  not empty, say what can happen: "It can post messages in your Slack channels."

Read the tool list on the vendor's own page or in the published package. Do not
decide from the description alone. Then use these rules:

1. Judge the entry as listed, with its address, options and package. A read-only
   address or option means an empty list. So does a setting in the entry that
   offers only harmless tools, if the vendor documents it and it also holds for
   tools the vendor adds later: a list of allowed tools does, a list of
   forbidden tools does not.
2. In doubt, name it.
3. `send`: messages, posts, comments, invitations and public pages that other
   people see. Also a browser or an agent that can click, type and send forms on
   websites, on the user's computer or in a vendor's cloud.
4. `delete`: also overwriting or closing the user's content. A server that
   changes and deletes only notes of its own, like `memory`, stays unmarked, but
   its sentence must say so.
5. `spend`: buying, paying, creating things that cost money, and starting a run
   or a job with a price of its own, such as an agent run with a budget or a data
   collection billed per record. The normal price of a search, a read request or
   a browser session does not count.
6. `computer`: wide access to the files or the system of the user's computer, or
   to real devices such as phones and door locks. Also a browser that can use the
   user's own logins: every browser on the user's computer, and a browser in a
   vendor's cloud if the entry lets it use logins saved there. A cloud browser
   without saved logins is only `send`.

If `can` is not empty, add the name under the same kinds in
`tests/test_server_risk.py`, and name your source in the pull request. Check the
decision again when you change the address, the options or the package of an
entry.

Only the shipped manifest decides this. A `risk` in an overlay is ignored, with a
line in the log. A server whose `can` is not empty stays off until the user runs
`pmcp trust approve-server NAME`, and the refusal quotes `why`. If you mark a
server that an earlier release shipped unmarked, or add a marked one, say so in
the changelog.

### Auto-Start Servers

No shipped manifest entry sets `auto_start: true`, and new entries should not:
servers start lazily, on first use. The manifest's `auto_start` field is a
legacy switch that is honoured only when `PMCP_LEGACY_MANIFEST_AUTOSTART=1` is
set. An operator who wants a server started eagerly lists it under `autoStart`
in their `.mcp.json` (or runs
`pmcp config set-startup-policy add <server> --source user --apply`).

## Code Style

- **Formatting**: Use `ruff format` for consistent formatting
- **Linting**: Use `ruff check` for linting
- **Type hints**: Required for all public functions. CI runs mypy, but it does
  not reject a missing annotation
- **Tests**: Required for new features
- **Dependency bounds**: Set them by installing, not by reading source. `uv.lock`
  pins development checkouts, so the full suite can pass while a declared bound
  is wrong in both directions. Two CI jobs cover this: `install-smoke` resolves
  fresh with no lockfile (the ceiling), and `min-version-smoke` installs `mcp`
  at exactly its declared floor and serves a real downstream tool call through
  the booted gateway. No job tests the floor of any other dependency, so install
  that floor yourself. If you change a bound in `pyproject.toml`, run
  `uv lock` in the same commit.

```bash
# Format code
uv run ruff format src/ tests/ scripts/image_*.py

# Check formatting and linting (as CI does)
uv run ruff format --check src/ tests/ scripts/image_*.py
uv run ruff check src/ tests/ scripts/image_*.py

# Check types (as CI does)
uv run mypy src/pmcp --exclude baml_client
```

## Architecture Overview

See the [README Architecture section](README.md#architecture) for a visual overview.

### Key Modules

| Module | Purpose |
|--------|---------|
| `server.py` | MCP server: receives client requests and passes tool calls to the gateway tools |
| `client/manager.py` | Downstream server connections (parallel, retry) |
| `config/loader.py` | Config discovery from `.mcp.json` files |
| `manifest/loader.py` | Server manifest loading |
| `manifest/installer.py` | On-demand server provisioning |
| `manifest/matcher.py` | Keyword matching of capability requests |
| `policy/policy.py` | Allow/deny lists (servers, tools, gateway tools, resources, prompts, packages), output limits, redaction |
| `tools/handlers.py` | Gateway tool implementations |

### Request Flow

1. Claude Code calls `gateway.invoke({ tool_id, arguments })`
2. Gateway parses tool_id to extract server name and tool name
3. Gateway checks policy for tool access
4. Gateway starts the server if it is not running yet, and checks that required arguments are present
5. Gateway forwards the request to the downstream server
6. Known secret values are removed and the response is cut to the policy's size limit. Pattern redaction runs with `options.redact_secrets: true`, and for a task's result unless that is `false`
7. Result returned to Claude Code

## Pull Request Guidelines

1. **Create a branch** from `main`
2. **Write tests** for new functionality
3. **Run the full test suite** before submitting, but never on dev0 (see [AGENTS.md](AGENTS.md))
4. **Update documentation** if adding features
5. **Keep PRs focused** - one feature or fix per PR
6. **Update `CHANGELOG.md`** under `## [Unreleased]` when you change anything in `src/`. If users will not notice the change, ask a maintainer for the `skip-changelog` label, then re-run the check
7. **Release files**: a change to the release, test, Docker or image workflows, the `Dockerfile`, or the release and image scripts needs a maintainer's `release-change-approved` label (exact list: job `release-diff-ack` in `.github/workflows/test.yml`)

## Reporting Issues

Do not open a public issue for a security vulnerability: follow [SECURITY.md](SECURITY.md#reporting-a-vulnerability).

For other issues, please include:
- Python version
- OS and version
- Steps to reproduce
- Expected vs actual behavior
- Relevant logs (`pmcp logs --tail 200`, run in the directory the gateway was started in). For more detail, reproduce the problem with `pmcp --debug` first

## License

By contributing, you agree that your contributions will be licensed under the MIT License.
