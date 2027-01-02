# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [9.0.0] - 2027-01-02

### Upgrade notes

Most people need to do nothing. This concerns you if you export keys and a server of pmcp's catalog uses
one that the catalog does not list for it (most likely `dbt`, `kubernetes`, `serena` or `browser-use`),
if you use `google-drive` with `GDRIVE_CREDENTIALS`, if an entry of yours runs `npx` without `-y` and
without a version, or if you use first-party Skills. `pmcp doctor` names the variables, in 8.2.0 already.
[MIGRATING.md](MIGRATING.md#upgrading-from-8x-to-90) shows how to find out, what to do, and the way back to
8.2.0. If you come from 8.1 or older, the [older guides](MIGRATING.md#which-guides-you-need-for-80) in it
apply too.

- **Servers of the catalog inherit only the exported keys that are meant for them.** A server that runs a package of pmcp's catalog no longer gets every key that you export, but those that the catalog lists for it, and those that the `env` of its entry names. If it needs another one, write `"NAME": "${NAME}"` in the `env` of its entry. Files that you approved with such a line stay approved. [Steps](MIGRATING.md#catalog-servers-inherit-only-their-own-exported-keys)
- **`google-drive` uses `GDRIVE_CREDENTIALS_PATH`.** pmcp asked for `GDRIVE_CREDENTIALS`, which the server's program does not read. Store or export `GDRIVE_CREDENTIALS_PATH`, with the full path of the file that the program's sign-in saved. [Steps](MIGRATING.md#google-drive-uses-gdrive_credentials_path)
- **`npx` with a name alone asks which program you mean.** An entry such as `npx my-server`, without `-y` and without a version, no longer runs what the directory has of that name: write `-y`, or a `cwd`. [Steps](MIGRATING.md#npx-needs--y-or-a-version-if-the-directory-has-that-program)
- **First-party Skills need the 9.0.0 manifest pin.** The pin changes with every release, this time without a change to the text of the packaged `gateway-health` skill. If you set `PMCP_SKILLS_FIRST_PARTY=1`, review the packaged files and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `64f3c8d2bb967daf564ac7573d3ff3eaf35d9a3b34f5ebb4fa8c24d956d80954`. With the old pin, `skills/list` is empty. [Steps](MIGRATING.md#what-to-do-for-90)

### Changed

- **BREAKING: a server of pmcp's catalog inherits only the exported keys that are meant for it.** These are the variables that its catalog entry names, in `env_var`, `further_vars`, `also_reads` or its instructions, and those that the `env` of its entry or an overlay names, also as `"NAME": "${NAME}"`. This holds for each start: by the gateway, an install and its check, an update, and the check of a stored key. A server is recognized by the package in its command, also with `npx -yq`, `--yes=true`, `--no-audit` or `--no-fund`, and with `npx` after `env NAME=value`. Variables that do not look like a key, paths, proxies and the settings of the package managers stay. Servers that are not in the catalog, and programs that you installed, inherit what they did before, and beside an address from a project's `.env` files the stricter limit of 8.1.0 stays as it is. [README](README.md#exported-keys-and-the-servers-of-the-catalog)
- **BREAKING: the variable of `google-drive` is `GDRIVE_CREDENTIALS_PATH`**, the name that the server's program reads. pmcp no longer asks for `GDRIVE_CREDENTIALS`, and does not look for it.
- **BREAKING: `npx my-server`, without `-y` and without a version, no longer runs what the directory has of that name.** You are affected if your `~/.mcp.json` or your own manifest overlay has such an entry without a `cwd`, and you start pmcp in or below a directory with a program or package of that name, for example `npx tsx /path/to/server.ts` in a project that has `tsx`. pmcp does not start the server then, and the error says what to write: `-y` for the package from the registry or your `npm install -g`, or a `cwd` for the one in the folder. Elsewhere the server starts as with `-y`, and does not read the directory's `.npmrc` either. Nothing changes for an entry in a project's own `.mcp.json`, and for what is installed in your home directory itself. [README](README.md#adding-custom-servers), [what to do](MIGRATING.md#npx-needs--y-or-a-version-if-the-directory-has-that-program)
- `pmcp doctor` has the line `exported-keys` in place of `coming in 9.0`: which servers in use do not get which exported keys, and how to pass one on. The log says so once per server when it starts, and again beside the error if it does not start. The line about 9.0 at the start of the gateway is gone.
- If a server that does not get some of your exported keys does not start, also after `gateway.provision`, or its tool answers that it has no login, the answer to the agent says that there are some and that `pmcp doctor` names them. It has no names and no values.
- `npx` gets the login that your `~/.npmrc` takes from an exported variable for each catalog server that it starts, as it did in 8.2.0 beside an address from a project's `.env` files, and the server does not. An update's download gets it too. An approved entry in a project's `.mcp.json` counts if it is `npx -y` with a package of the catalog, without a `cwd`, and sets only variables that the catalog lists for that package. [README](README.md#exported-keys-beside-a-projects-address)
- The download of an update no longer gets the exported keys that the server itself does not get.

## [8.2.0] - 2027-01-02

### Upgrade notes

Most people need to do nothing. This concerns you if the `env` of a local server has a line such as
`"PGPASSWORD": "${PGPASSWORD}"`, which now passes on the variable that you exported, if you export a
variable whose name ends in `_HEADERS`, `_PW` or `_CREDS` for a server whose address is in a project's
`.env` or `.env.pmcp`, or that an agent registered, or if you use first-party Skills. If a script reads
`ok` from `pmcp secrets check`: with such a line, and the variable only in your store, it was `true` in
8.1.0 and is `false` now, because the server does not get the variable. Everyone else can upgrade
without any step. From 9.0 on, a server of pmcp's catalog will get only the exported keys that are
meant for it. Nothing of that changes now, and `pmcp doctor` names the variables that it is about.
[MIGRATING.md](MIGRATING.md#upgrading-from-81-to-82) shows how to find these servers, what to do, how to
prepare for 9.0, and the way back to 8.1.0. If you come from 8.0 or older, the
[older guides](MIGRATING.md#which-guides-you-need-for-80) in it apply too.

- **First-party Skills need the 8.2.0 manifest pin.** The pin changes with every release, this time without a change to the text of the packaged `gateway-health` skill. If you set `PMCP_SKILLS_FIRST_PARTY=1`, review the packaged files and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `0686571e75586c3f17702f216ffee37da50911ff90c51f67168133659e3e477e`. With the old pin, `skills/list` is empty. [Steps](MIGRATING.md#what-to-do-for-82)

### Changed

- **Exported variables with names that end in `_HEADERS`, `_PW` or `_CREDS` count as keys.** You are affected if you export one, such as `GRAFANA_EXTRA_HEADERS`, `OTEL_EXPORTER_OTLP_HEADERS`, `ANTHROPIC_CUSTOM_HEADERS` or `DB_PW`, and the server that reads it gets its address from a project's `.env` or `.env.pmcp`, or an agent registered it. Such a server does not inherit keys that you export, and now starts without these variables too. If you trust the address, write it in the `env` of the server's entry in the project's `.mcp.json` and approve that file, or export it; add a server that an agent registered to your own `~/.mcp.json`. For every other server nothing changes. [README](README.md#exported-keys-beside-a-projects-address), [steps](MIGRATING.md#more-exported-variables-count-as-a-key)

### Added

- **An entry can pass on a variable that you exported.** `"PGPASSWORD": "${PGPASSWORD}"` in the `env` of a local server, or in `server_env` or `extra_env` of a manifest overlay, now gives the server the exported variable of the same name. Before, the server got this text. Only the variable's own name as the whole value counts, and only what is exported where pmcp starts, not your store or a `.env` file. If it is not exported, the server does not get it and the log names it once. Any other `${...}` stays text, and the log says so. The line gives a server nothing that it would not inherit without it, so files that you approved stay approved, and a key is still not passed beside an address from a project's `.env` files. `pmcp trust approve` shows such a line as your own exported variable, and `pmcp secrets check` counts it as present only if it is exported and the server gets it, no longer asks for the `B` in `"A": "${B}"`, and says in the new `env_notes` which lines give a server nothing. [README](README.md#passing-on-an-exported-variable), [what to check](MIGRATING.md#name-in-env-passes-on-an-exported-variable)
- A catalog entry can list `also_reads`: further keys that its server reads if you export them, such as `PGPASSWORD` for `postgres`. 37 entries have such a list. No server gets more or less because of it yet: pmcp does not look these keys up, and uses the list only for the preview of 9.0. Only pmcp's own catalog can have the list; in a manifest overlay it is ignored, and the log says so.
- **`npx` signs in with the login that your `~/.npmrc` takes from an exported variable, and the server does not get it.** With `//registry.example.com/:_authToken=${CI_JOB_TOKEN}`, a server beside an address from a project's `.env` files did not start in 8.1.0, because `npx` did not see the variable either. Now `npx` gets the exported variables that a login line of your own npm settings names, and passes them neither to the server nor to an install script of its package. A login line starts with `//`. npm gives most other settings to what it starts, so a variable that is also in one of them, such as in the address of `registry` or `https-proxy`, is not passed. The log and `pmcp doctor` say so. Not on Windows, not with an `npx` that is not npm's own program, such as that of asdf or volta, and not for a server that a project configures: these start as in 8.1.0. [README](README.md#exported-keys-beside-a-projects-address), [what to check](MIGRATING.md#npx-gets-the-login-that-your-npmrc-names)
- **`pmcp doctor` and the gateway's log say what 9.0 will change for the keys that you export.** From 9.0 on, a server that runs a package of pmcp's catalog will get only the exported keys that the catalog, or the `env` of its entry, names. Nothing changes in this version. If a server that you use will lose one, doctor has one line `coming in 9.0` with the names, and the gateway logs their number when it starts. Most people need to do nothing. If a server needs such a key, write `"NAME": "${NAME}"` in the `env` of its entry. [README](README.md#exported-keys-and-the-servers-of-the-catalog), [how to prepare](MIGRATING.md#prepare-for-90)

### Fixed

- **`gateway.config_status` works again if `autoStart` names a server that pmcp does not know.** One such name, for example a misspelled one, made the whole status fail with a validation error. Now all entries come back. The one for this name has the source `auto_start`, and its `diagnostics` say that no server definition was found, as do those of the whole status. `gateway.health` and `gateway.get_startup_policy` did not have this problem.
- `pmcp secrets check` no longer lists a setting such as `NODE_OPTIONS` as missing if an entry passes it on with `"NODE_OPTIONS": "${NODE_OPTIONS}"` and it is exported empty: the server gets it. An empty key is still missing. For an empty value of a variable that is not exported, the new `env_notes` says what to do.

## [8.1.0] - 2027-01-01

### Upgrade notes

This concerns you if a project's `.env` or `.env.pmcp` has the address of a server, and that server
signs in with a key or password that you export, or your `~/.npmrc` takes the login for a registry
from an exported variable such as `${GITHUB_TOKEN}` (`${NPM_TOKEN}` works as before). It also concerns
you if a project has settings, packages or programs of npm that a server used, or a Node version of its
own, if you run an agent or a shell as a server, or if you use first-party Skills. Everyone else can
upgrade without any step.
[MIGRATING.md](MIGRATING.md#upgrading-from-80-to-81) shows how to find these servers, what to do, and
the way back to 8.0.0. If you come from 7.x or older, the
[older guides](MIGRATING.md#which-guides-you-need-for-80) in it apply too.

- **First-party Skills need the 8.1.0 manifest pin.** The packaged `gateway-health` skill explains a new note in `next_step`, so the pin changes, as with every release. If you set `PMCP_SKILLS_FIRST_PARTY=1`, review the packaged files and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `36143386a0d73db3cbc687f8a851ab6b78761bdb67b99803b432bfc6b128b93b`. With the old pin, `skills/list` is empty. [Steps](MIGRATING.md#what-to-do-for-81)

### Changed

- **A local server does not inherit your exported keys beside an address from a project's `.env` files.** You are affected if a project's `.env` or `.env.pmcp` has an address for a server, such as `POSTGRES_URL` without a password, `MYSQL_HOST`, `REDIS_URL`, `GRAFANA_URL` or `SENTRY_HOST`, and the server reads a key or password that you export and that its catalog entry does not name, such as `PGPASSWORD`, `MYSQL_PWD`, `GRAFANA_PASSWORD` or `OPENAI_API_KEY`. The server starts without it and may fail to sign in. If your `~/.npmrc` takes the login for a registry from such a variable, `npx` does not get it for such a server either, apart from `NPM_TOKEN` and `NODE_AUTH_TOKEN`. The log and `pmcp doctor` name the variables and say what to do: for this project, write the address in the `env` of the server's entry in the project's `.mcp.json` and approve it, or put the password in the address; for every project, export the address or store it with `--scope user`. An ID such as `AZURE_SUBSCRIPTION_ID`, a key of the project's, and an address that you export, store or write in an entry change nothing, and for every other server nothing changes: it still inherits what you export, unless an agent registered it. [README](README.md#exported-keys-beside-a-projects-address), [steps](MIGRATING.md#exported-keys-beside-an-address-from-a-projects-env-files)
- **A server that `npx` fetches takes nothing from the directory pmcp happens to start in.** You are affected if the `.npmrc` of a project sets the registry or the login for a server's package, if an entry with `npx -y` or with a version ran the copy that the project has in `node_modules`, if such a server calls programs from the project's `node_modules/.bin`, or if a version manager such as asdf, mise, volta or nodenv has a Node version only for the project. npm no longer reads the `.npmrc`, `package.json` and `node_modules` of pmcp's working directory, or of those above it, for a server of the catalog, one that an agent registered, or an entry without a `cwd` whose `command` is `npx` or `npm` and whose `args` have `-y` or name a version. `yes=true` in `~/.npmrc` does not count as `-y`. The server still starts in that directory. Your `~/.npmrc`, npm's global settings, exported `npm_config_*` variables and globally installed packages count as before. Move the registry and the login to your `~/.npmrc`, set a default Node version, or give the entry a `cwd`. An entry with a `cwd`, one without `-y` and without a version, such as `npx my-server`, and one that names a folder are as before. npm 7 or newer is needed. [Details](README.md#adding-custom-servers), [steps](MIGRATING.md#npx-takes-nothing-from-the-directory-pmcp-runs-in)
- **No server inherits `PMCP_AUTH_TOKEN` or `PMCP_FEEDBACK_TOKEN`,** nor does another program that pmcp starts. You are affected if a server that is itself an agent or a shell signs in to this gateway with the inherited token. Write the token in the `env` of its entry. [Steps](MIGRATING.md#pmcps-own-tokens-are-not-passed-on)
- `pmcp update`, `gateway.update_server` and the version checks work for such servers also when pmcp runs inside a Node project. They answered that they could not determine a registry package.
- `pmcp trust approve` says that programs also get exported keys and passwords.

## [8.0.0] - 2027-01-01

### Upgrade notes

This concerns you if pmcp runs on Python 3.10 or 3.11, if a project's `.env` has an address or an ID
for a server for which you have settings or an exported key of your own, if you run pmcp in a
container or from a checkout, or if you use first-party Skills. 7.x gets no more fixes.
[MIGRATING.md](MIGRATING.md) has the steps for each note, a checklist, and the way back to 7.1.0. If
you come from 6.x or older, the [older guides](MIGRATING.md#which-guides-you-need-for-80) in it apply too.

- **pmcp needs Python 3.12 or newer.** This concerns you if pmcp runs on Python 3.10 or 3.11, for example the system Python of Debian 12 or Ubuntu 22.04. There, `pip install --upgrade pmcp`, `uv tool upgrade pmcp` and `uvx pmcp` report no error and stay on the last 7.x, which gets no more fixes. For a uv tool, run `uv tool install --python 3.12 pmcp`, and instead of `uvx pmcp` write `uvx --python 3.12 pmcp`; uv downloads that Python if you have none. For pip, make a new environment with Python 3.12 or newer. [Steps](MIGRATING.md#pmcp-needs-python-312-or-newer)
- **A project's `.env` files count less beside your own settings and keys.** For a local server for which you have arguments or variables of your own, or export a key that goes to its address, they give the key and nothing else. An address, an ID or an account from there does not count. The first two items under *Changed* say which servers and variables this is about. If you stored another value yourself, it can count now where the project's did. `pmcp doctor` of 8.0.0 names each value that is not used, unless you have one of your own that counts instead: compare the two. To use the project's value, export it, store it for yourself, or write it in the approved file of the project. [Steps](MIGRATING.md#a-projects-env-files-count-less-beside-your-own-settings-and-keys)
- **The container image and checkouts get MCP Python SDK 2.4.1.** Some error answers have another code, and the limit for the size of an event counts for every streamable HTTP server. The third item under *Changed* has the details. [Steps](MIGRATING.md#the-container-image-and-checkouts-get-mcp-python-sdk-241)
- **First-party Skills need the 8.0.0 manifest pin.** The packaged `gateway-health` skill says where an address goes if a project configures the server, so the pin changes, as with every release. If you set `PMCP_SKILLS_FIRST_PARTY=1`, review the packaged files and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `05d7cf9e412b832843c88fc268762d91d4c523a811754401040e58a6931e22fa`. With the old pin, `skills/list` is empty. [Steps](MIGRATING.md#first-party-skills-need-the-800-manifest-pin)

### Changed

- **A project's address does not meet a key of yours.** You are affected if you exported the further key of `argocd`, `clickhouse`, `dbt`, `grafana`, `meilisearch`, `mysql`, `neo4j`, `qdrant` or `snowflake`, such as `GRAFANA_SERVICE_ACCOUNT_TOKEN` or `MYSQL_PASS`, and the address or account that belongs to it, such as `GRAFANA_URL` or `MYSQL_HOST`, is only in a project's `.env` or `.env.pmcp`. The server does not get that value, nor another [further variable](README.md#servers-that-need-more-than-one-variable) from there, and one that runs without the address may use a default address of its own. Export it or run `pmcp secrets set NAME --scope user`; or put the project's own key beside it, and do not export yours. If you stored another value yourself for a further variable, such as `SNOWFLAKE_ACCOUNT`, that value counts now, also where the project's did because the server's key was from there too; `pmcp doctor` does not say so. This is also so if an approved `.mcp.json` or manifest overlay of the project configures the server. 7.0.0 advised to export the key for such a server; if its address is in the project's `.env`, write the address in the `env` of the server's entry in the project's `.mcp.json` and approve the file again, or export it too; your store does not count for such a server. An address in the approved file counts as before. A stored key, one in `~/.env`, or an exported ID or limit changes nothing. [Details](README.md#your-own-settings-and-a-projects-env-files)
- **A project's `.env` files give a server with settings of your own only its key.** You are affected if your `~/.mcp.json`, `-c` file or `~/.pmcp/manifest.yaml` has arguments other than the catalog's, apart from a version, or variables for a local server, and an address, an ID or a [further variable](README.md#servers-that-need-more-than-one-variable) of that server, such as `GRAFANA_URL`, `MYSQL_HOST` or `SENTRY_HOST`, is only in the project's `.env` or `.env.pmcp`. The server then starts without it, or does not start if it needs it, and a value that you stored or exported counts. A server such as `mysql` that runs without the project's host may use a default address of its own; the log and `pmcp doctor` say that the project's value is not used. Write it in your own entry, export it, or run `pmcp secrets set NAME --scope user`. If you stored another value yourself for a further variable, such as `SENTRY_HOST` or `SLACK_TEAM_ID`, that value counts now, also where the project's did because the server's key was from there too; `pmcp doctor` does not say so. A key, such as `SENTRY_AUTH_TOKEN`, still comes from the project's files if you have none. So does everything for a server without such settings or keys of your own. [Details](README.md#your-own-settings-and-a-projects-env-files)
- pmcp needs the MCP Python SDK 2.4.1 or newer, and `httpx2` 2.10 or newer. A new installation on Python 3.11 or newer already got this SDK; the container image and a checkout with `uv.lock` had 2.2.0. There, three things change. `PMCP_MAX_SSE_EVENT_SIZE_BYTES` now counts for every streamable HTTP server, where the log said `enforcement=unsupported`: an event over it closes the connection to that server, so other calls running on it fail too, and the next call connects again. Over HTTP, a request on an `initialize` connection that is JSON but no JSON-RPC message is refused with the code `-32600`, the text `Body must be a single JSON-RPC message` and, if it has a `method` too, its `id`; it was `-32602` with a list of errors. Over stdio, a malformed request with a `method` and an `id` got no answer; now it gets `-32600` with the text `Invalid request`. And the answer to `initialize` has no empty `experimental` in its `capabilities` any more.

### Removed

- Support for Python 3.10 and 3.11. Python 3.10 has reached its end of life.

## [7.1.0] - 2026-12-31

### Upgrade notes

This concerns you if you approved a project's `.mcp.json` or `.pmcp/manifest.yaml` and your own
`~/.pmcp/manifest.yaml`, `~/.mcp.json` or `-c` file says something about the same server, if you
use a `registry-cache.json`, or if you use first-party Skills. If you work with project files, the
upgrade is recommended. [MIGRATING.md](MIGRATING.md) shows how to find these servers, what to do, and
the way back to 7.0.0.

- **First-party Skills need the 7.1.0 manifest pin.** The packaged `gateway-health` skill explains the new reason `own_command_line`, so the pin changes, as with every release. If you set `PMCP_SKILLS_FIRST_PARTY=1`, review the packaged files and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `04a4d4e980bf43e0ea815eafa6f48552bcd0af716b6b67f4fc184f24ed8d16bf`. With the old pin, `skills/list` is empty.

### Changed

- **A server that a project configures gets no variable that only your own overlay sets.** This was so for its key and the further variables that the catalog lists; now it is so for every variable in the `server_env` or `extra_env` of your `~/.pmcp/manifest.yaml`. The server does not start without it, because it may be a limit or an address, and the answer to a start names it. You are affected if such a server has a variable of its own in your overlay, and an approved file of a project also says more about it than its name. Export the variable where the gateway starts. If the server's key is the project's, you can instead run `pmcp secrets set NAME --scope project` in its directory. [Details](README.md#a-server-that-a-project-configures)
- **A project's manifest overlay changes nothing about a server in your own config files.** If your `~/.mcp.json` or `-c` file has an entry of the same name, with or without a `command`, pmcp starts it as if the overlay were not there. It gets no variable, version, arguments or address from it, and pmcp's catalog or your own overlay says which key it gets. The log and `pmcp trust approve` name such an entry. If your server relied on the overlay, write its settings in your own entry.
- **The command line of your own overlay does not run with what a project adds.** You are affected if an entry under `servers` in your `~/.pmcp/manifest.yaml` has arguments other than the catalog's, apart from a version, or any arguments if the catalog does not have the server, and an approved file of a project says more about that server without a `command` of its own. The server then does not start, with the new `credential_reason` `own_command_line`. Write the full `command` and `args` in the project's `.mcp.json`, or take out what the project's file says about the server. [Details](README.md#a-server-that-a-project-configures)
- A project's `.mcp.json` entry with exactly the command line of your own overlay's entry, as `pmcp init` writes it, only names the server: it gets your stored key and what your overlay sets, as an entry without a command does.
- `pmcp trust approve` says which version gets your stored key, if the file names an exact one.
- `pmcp trust approve` refuses a project's `.pmcp/manifest.yaml` with `mcpServers` in it also when the file is YAML. It approved one, and said that it sets up no server, which is still so.

### Removed

- pmcp no longer reads `~/.cache/pmcp/registry-cache.json` (or the one under `$XDG_CACHE_HOME`). No version wrote that file by itself, but one that was there was used instead of the MCP Registry, public or private, and never expired. `gateway.search_registry`, `gateway.catalog_search` and `gateway.request_capability` now always ask the registry. pmcp leaves the file alone; you can delete it. If you put it there so that no search words are sent, deny `gateway.search_registry` in your [policy](MIGRATING.md#gatewaysearch_registry-sends-its-search-words-to-the-registry). The functions `load_registry_cache` and `save_registry_cache` of `pmcp.manifest` are gone too.

### Fixed

- `gateway.health` and `gateway.config_status` list the key in `missing_env_vars` for a server with the `credential_reason` `project_configured`.

## [7.0.0] - 2026-12-31

### Upgrade notes

This concerns you if you approved a project's `.mcp.json` or manifest overlay, or use first-party
Skills. If you work with project files, the upgrade is recommended. [MIGRATING.md](MIGRATING.md) has
the steps for each note, a checklist, and the way back to 6.0.0. If you come from 5.x or 4.x, the
[older guides](MIGRATING.md#from-4x-or-5x-to-70) in it apply too.

- **A project that configures a server gives it the key.** If a project's `.mcp.json` or manifest overlay says more about a local server than its name (another command, argument, `cwd` or variable, or a version that is not exact), the server no longer gets your own key: the one in your user store, in `~/.env` or in your own manifest overlay. It gets one that is exported where the gateway starts, or one from the project's own `.env` or `.env.pmcp`. While only you have one, it does not start, also if it would work without. You are affected if such a file of a project is approved and you have the key set for yourself. Run once per project and key, in the project's directory: `pmcp secrets set NAME --scope project`. 6.0.0 accepts it too, so you can do it before the upgrade. If your stored key is an `op://` reference, type the plain key there. Not affected: your own `~/.mcp.json`, `-c` file and overlay, entries that only name the server, and hosted servers. [Steps](MIGRATING.md#a-project-that-configures-a-server-gives-it-the-key)
- **`pmcp trust approve` approves only what it can show.** It refuses a file that pmcp cannot read, one with a server address in which there is no host, one that has not the name pmcp reads (`.mcp.json`, `.pmcp/manifest.yaml` or `.mcp-gateway-policy.yaml` or `.json`), and an `.mcp.json` that has `servers` and no `mcpServers`. One that has both is approved for its `mcpServers`, and a server whose address has a `${VAR}` is listed as one that does not start. pmcp no longer uses a project's manifest with `mcpServers` in it: the command refuses it, or says that it sets up no server. You are affected if a script approves the target of a link: give it the path of the link, which is also the one that pmcp's message names now. What you approved before stays approved. [Steps](MIGRATING.md#pmcp-trust-approve-approves-only-what-it-can-show)
- **First-party Skills need the 7.0.0 manifest pin.** The packaged `gateway-health` skill explains the new reason `project_configured`, so the pin changes, as with every release. If you set `PMCP_SKILLS_FIRST_PARTY=1`, review the packaged files and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `9ed8b325394b7de92ec5ae265c470e3e31d1fcdb736d8a947ff8cb6e2e3d496e`. With the old pin, `skills/list` is empty. [Steps](MIGRATING.md#first-party-skills-need-the-700-manifest-pin)

### Added

- `pmcp trust approve` prints what the file sets up. For each server that it sets up, starts or changes: the program with its package and the names of its flags, or the host of the address; the names of the variables it sets, and the host if one is an address; and which of your keys it gets. All other arguments and values are left out. `--dry-run` prints this and approves nothing.

### Changed

- For a server that a project configures, the project's own key counts before the one you stored, and every answer about it names the key and the command: `gateway.connect_server`, `gateway.provision`, a tool call, `gateway.health`, `gateway.auth_connect`, the log at start, `pmcp secrets check`, `pmcp doctor` and `pmcp auth connect`, which then asks for no key. The new `credential_reason` is `project_configured`. A name left blank in the project's `.env` does not hide its value in `.env.pmcp` for such a server, and `pmcp secrets check` says so too.
- Such a server does not start either while a further variable that its catalog entry lists, such as `SENTRY_HOST`, is set only by you and its key is the project's. With only the project's key, it used to start without the variable, with a warning. The advice no longer proposes to set the value in the project's entry.

## [6.0.0] - 2026-12-30

### Upgrade notes

Programs that read gateway answers may have to change, and four catalog servers need a second
variable. [MIGRATING.md](MIGRATING.md) has the steps for each note, a checklist, and the way back to
5.0.0. If you come from 4.x, its [guide for 5.0](MIGRATING.md#upgrading-from-4x-to-50) applies too.

- **A failed call is reported as failed.** `gateway.invoke` and `gateway.tasks_result` answer `ok: false` when the tool itself answered `isError: true`; it was `ok: true`. The MCP result of every gateway call whose answer has `ok: false` or is only an error now has `isError: true`. If your client takes `ok: false` to mean that the tool did not run, or raises an exception on `isError` without reading the text, change it before the upgrade. [Steps](MIGRATING.md#a-failed-call-is-reported-as-failed)
- **Catalog servers get more of your stored values.** 27 catalog entries now list further variables that their server reads, such as `SENTRY_HOST` or `GRAFANA_SERVICE_ACCOUNT_TOKEN`. pmcp passes them from your user store, where 5.0.0 held them back, or from `~/.env` if pmcp is installed in your home directory. A value you stored for something else now reaches the server too: `browserbase` gets a stored `GEMINI_API_KEY`, `aws-kb-retrieval` a stored `AWS_SECRET_ACCESS_KEY`. `slack`, `aws-kb-retrieval`, `plane` and `elasticsearch` no longer start without the second variable they need: `SLACK_TEAM_ID`, `AWS_SECRET_ACCESS_KEY`, `PLANE_WORKSPACE_SLUG` and `ES_URL`. [Steps](MIGRATING.md#catalog-servers-get-more-of-your-stored-values)
- **Other options leave the redaction of a task's result on.** If you pass `options` for another reason, such as `max_output_chars`, and need the result of a task unredacted, add `"redact_secrets": false`. [Steps](MIGRATING.md#other-options-leave-the-redaction-of-a-tasks-result-on)
- **First-party Skills need the 6.0.0 manifest pin.** The packaged `gateway-health` skill has new texts, so the pin changes, as with every release. If you set `PMCP_SKILLS_FIRST_PARTY=1`, review the packaged files and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `1b1d6bf2441e00d647b1c19a45769cbe0249b3772b520fd8f64c97f56804c136`. With the old pin, `skills/list` is empty. [Steps](MIGRATING.md#first-party-skills-need-the-600-manifest-pin)

### Added

- A catalog entry can list `further_vars`: variables besides `env_var` that pmcp looks up and passes to that server only, each `required` or `optional`. pmcp takes them from its environment, the user store or `~/.env` (if pmcp is installed in your home directory). A project's `.env` files count instead if the server's main variable comes from there. If a project's `.mcp.json` or overlay sets something for the server, a stored value is held back and the server does not start, unless the server's main variable comes from the project's `.env` files: the answer, the log and `pmcp doctor` name the variable. Only pmcp's own catalog can list them; in a manifest overlay the field is ignored with a warning.
- A missing required further variable is named by `gateway.connect_server`, `gateway.restart_server`, `gateway.provision`, a tool call, the log at start, `gateway.health`, `gateway.request_capability`, `gateway.catalog_search`, `gateway.auth_connect`, `pmcp secrets check`, `pmcp doctor` and `pmcp auth connect`, which then asks for no key. `api_key_available` is `false` while one is missing. A missing optional one never stops a server, but one stored as an `op://` reference that cannot be resolved does, and the answer names it. One that is exported or in `~/.env` is not resolved, and an optional one there only logs a warning. If the store cannot be read, a server with its key from elsewhere starts without its optional ones, and pmcp logs a warning. Having one of these variables does not make `pmcp trust list-servers` list its server as one you seem to use.
- `gateway.auth_connect` stores a further variable that is a key, in the user scope. It refuses one that is an address, a name or an ID, and does not change a server's main address while a further key or password is set: the user sets these with `pmcp secrets set`.

### Changed

- `gateway.invoke` and `gateway.tasks_result` answer `ok: false` when the downstream tool reports a failure. `result` still holds the tool's own answer, and `errors` says that the tool failed (`E302` for `gateway.invoke`). Audit events and scoped-advisor audit records say failure too, and for `gateway.invoke` also the `tool_call` log line.
- `options.redact_secrets` of `gateway.invoke` and `gateway.tasks_result` has no default value any more. Left out, or `null`, the result of a task is redacted and a plain result is not, with or without other `options`. Only `false` turns it off for a task's result.
- **`gateway.update_server` and `pmcp update` only download the new version of a server that has variables of its own, such as a key.** They used to run it once with `--help`. The download does not get those variables, and a version that does not start is noticed at the restart. Other npm and Python servers are still run once first. The policy is asked again right before the download. [Details](README.md#subordinate-mcp-updates)
- The MCP result of a gateway tool has `isError: true` when its answer has `ok: false` or is only `{"error": true, "message": ...}`, for example for a tool that your policy blocks. The JSON text is the same as before.
- The code execution guide reads the answer of a failed call, too, instead of stopping at `isError`.

### Fixed

- `gateway.tasks_result` keeps a failed tool answer whole when it has a member named `result` of its own. Only that member was returned, without the failure. `gateway.invoke` also returns the tool's answer when a failed call came with a task.
- **A refusal no longer claims a technical failure.** `gateway.invoke` and `gateway.provision` added "Technical failure detected" and the offer to send a report to GitHub also when a server is off, a policy denies the call, a key or a sign-in is missing, an argument is missing, a hosted server answers 401 or 403, or the tool or server is unknown. The hint now comes only with real failures, such as a timeout or a server that could not be started.
- **`gateway.update_server` and `pmcp update` no longer claim a new version.** They said "the new version is now active" after every restart. They now name the newest published version and the one pmcp had on record before, or say that it is unchanged or not known. When the restart fails, they say whether the server still runs; before, they always said that the previous version was still served.
- **Storing a second variable no longer takes away the one you exported.** With `SENTRY_HOST` exported and also in the user store, `sentry` got neither; now it gets the exported one. This holds for every variable that the catalog lists for that server.
- **Catalog instructions say how to set each variable.** The entries that need several, such as `qdrant`, `xero`, `neo4j`, `slack` and `mysql`, now give the command that stores them. `dbt` names `DBT_PROD_ENV_ID`, which the server reads, instead of `DBT_ENVIRONMENT_ID`; `brightdata` names `BRIGHTDATA_API_TOKEN`, the name to store; `excel` says how to limit the folders it may use; `chroma` says that it keeps data in memory unless you change that; and `azure-devops` says that it cannot start as listed, and which entry to add instead.
- `gateway.provision` names the variable to set in its message when a key is missing.

## [5.0.0] - 2026-12-29

### Upgrade notes

Things 4.0.1 accepted that 5.0.0 refuses, and defaults or output that changed.
[MIGRATING.md](MIGRATING.md) has the steps for each, a checklist, and the way back to 4.0.1.
Where a note tells you to deny a server, add it to the policy file you already have: with only a
`gateway-policy.json`, a new `gateway-policy.yaml` would switch off all its rules.

- **Some catalog servers are off until you allow them.** 88 of the 124 can send something in your name, spend money, change or delete your data, or reach widely into your computer: `playwright`, `github`, `git`, `slack`, `postgres`, `stripe` and others. They stay off until you allow each one, also those you already use. The first use answers with the command that allows the server, `pmcp trust approve-server NAME`; `pmcp trust list-servers` shows those you seem to use, with one finished command. You can run both before the upgrade, with `uvx pmcp@5.0.0`: 4.0.1 ignores the file. An approval counts at once, without a restart. A server with settings of its own in your user MCP config, `-c` file or manifest overlay, or in a project file you approved, stays on. `autoStart`, a policy allowlist and a stored key do not allow one. [Steps](MIGRATING.md#some-catalog-servers-are-off-until-you-allow-them)
- **An HTTP gateway without a login serves only this computer.** It answers requests addressed to `localhost`, `127.x.x.x` or `[::1]`, with any port. Clients that reach it by a LAN address, a host or container name, or a proxy that passes on a public name get `403`. Before the upgrade, set `PMCP_AUTH_TOKEN`, or list the address with `--allowed-origin`; 4.0.1 accepts both. A gateway with a login, and one over stdio, are not affected. [Steps](MIGRATING.md#an-http-gateway-without-a-login-serves-only-this-computer)
- **A policy file pmcp cannot read stops the start.** If your `~/.claude/gateway-policy.yaml` or `.json` is there but cannot be read or parsed, pmcp names the file and the line and does not start. 4.0.1 logged a warning and ran without a policy. A `redaction.patterns` entry that is not a valid regular expression, and a `~/.claude` that is a link to a missing folder, stop it too. So does an entry of a `packages` list that names a version. Before the upgrade, check the file you have with `uvx pmcp@5.0.0 status --policy` and its path, `.yaml` or `.json`: 4.0.1's own `status` accepts some files that stop 5.0.0. [Steps](MIGRATING.md#a-policy-file-pmcp-cannot-read-stops-the-start)
- **An empty login token stops the start over HTTP.** This holds if you give it with `--auth-token` or `--auth-token-file`, or if `PMCP_AUTH_TOKEN` has only white space in it. Give a token, or leave the setting out. An empty `PMCP_AUTH_TOKEN` still means no login; pmcp now logs a warning about it. [Steps](MIGRATING.md#an-empty-login-token-stops-the-start-over-http)
- **An unknown transport or an empty issuer list stops the start.** For `PMCP_TRANSPORT`, write `stdio` or `http`, in lower case. Over HTTP, unset an empty `PMCP_AUTHORIZATION_SERVER_ISSUERS`. 4.0.1 served stdio for any other transport, and took the empty list as not set. [Steps](MIGRATING.md#an-unknown-transport-or-an-empty-issuer-list-stops-the-start)
- **A tool call does not start a server without its required key.** Store the key, or declare `requires_api_key: false` for a server that works without it. [Steps](MIGRATING.md#a-tool-call-does-not-start-a-server-without-its-required-key)
- **The `sentry`, `linear`, `todoist`, `excel` and `okta` catalog entries changed.** `todoist` reads `TODOIST_API_KEY`; `linear` is remote and takes no `op://` key; `sentry` and `excel` run other packages; `okta` is removed. Name the new packages in your policy. [Steps](MIGRATING.md#the-sentry-linear-todoist-excel-and-okta-catalog-entries-changed)
- **The `wordpress` catalog entry is removed.** Do not use it in older versions either: its package ignores your site settings, so nothing it did reached your site. Treat posts that were sent through it as disclosed. Add `wordpress` to `servers.denylist` until you upgrade. [Steps](MIGRATING.md#the-wordpress-catalog-entry-is-removed)
- **Hosted catalog servers use another address, header or key.** They now follow the vendor's documentation. `stripe` is remote now: it takes no `op://` key, and from 2027-01-11 only an agent API key. `zapier` reads `ZAPIER_MCP_TOKEN` and `databricks` reads `DATABRICKS_TOKEN`; `atlassian-rovo` and `gitlab-duo` need another kind of key. `github-remote`, `sentry-remote` and `gitlab-duo` send the key to the vendor's cloud, so deny them if yours is for a self-hosted server. A key counts wherever pmcp finds it: its own store, the environment, `~/.env`, or a project's `.env` or `.env.pmcp`, so also an app's `STRIPE_SECRET_KEY`. [Steps](MIGRATING.md#hosted-catalog-servers-use-another-address-header-or-key)
- **The `neon`, `storybook`, `paypal`, `azure` and `twilio` catalog entries changed.** `neon` is hosted now and takes no `op://` key; `storybook` connects to your running Storybook; `paypal` runs `@paypal/mcp` and reads `PAYPAL_ACCESS_TOKEN`; `twilio` still cannot start as listed, but no longer asks for `TWILIO_ACCOUNT_SID`, which its server never read. `azure` needs no key now, only your approval (`pmcp trust approve-server azure`): **its tools can create, change and delete resources with the rights of the Azure login found on your computer.** Deny `azure`, or make it read-only, if you do not want that. Your own `paypal` or `twilio` server no longer gets the old variable from your store. [Steps](MIGRATING.md#the-neon-storybook-paypal-azure-and-twilio-catalog-entries-changed)
- **Ten catalog servers now use the vendor's own server.** `supabase`, `google-maps`, `datadog`, `circleci`, `langfuse`, `airtable`, `jina`, `coinmarketcap` and `cloudinary` are hosted: pmcp sends the key to the vendor's MCP server, and takes no `op://` key for them. `brave-search` runs Brave's own package. Four read a new variable, so the key you stored for the old package is sent to nobody: `datadog` reads `DATADOG_US1_ACCESS_TOKEN`, `circleci` reads `CIRCLECI_CLOUD_TOKEN`, `langfuse` reads `LANGFUSE_EU_SECRET_KEY` and `cloudinary` reads `CLOUDINARY_US_URL`. **If you have a self-hosted CircleCI, or an entry of your own named `circleci`, `datadog`, `langfuse` or `cloudinary` whose key is not in the entry itself, add the old name to `servers.denylist`, restart the gateway, and then write the key in an entry with another name.** Tools have new names, so check your policy's `tools` lists. [Steps](MIGRATING.md#ten-catalog-servers-now-use-the-vendors-own-server)
- **Agents can start 11 new catalog servers.** Seven of them start without asking you. Four can change things, so they are off until you allow them. `firebase` and `netlify`: **their tools can deploy to your live projects and change or delete data there, with the rights of the Firebase or Netlify login found on your computer.** `mobile-mcp` operates connected phones, and `serena` can edit files in any folder the agent chooses. With a `servers.allowlist`, only the names it matches can start. An entry of yours with one of the new names and only `args`, `env` or `cwd` now starts the catalog's command, or is reported as not started if the catalog's server is hosted. [Steps](MIGRATING.md#agents-can-start-11-new-catalog-servers)
- **Eight new catalog servers start once their key is there.** It may be a key you already have: a `DIGITALOCEAN_API_TOKEN`, `RESEND_API_KEY`, `MONDAY_TOKEN`, `MOTHERDUCK_TOKEN` or `BUILDKITE_API_TOKEN` in pmcp's store, in the environment, in `~/.env`, or in a project's `.env` or `.env.pmcp` counts, and pmcp sends it to the vendor's MCP server when the server starts. Five of the eight can change things, so they are off until you allow them: `digitalocean` can create and delete servers and databases that cost money, `resend-email` **sends real e-mail**, `monday-com` can do everything its token's user can, also delete, `intercom` can close customer conversations and publish articles, and `motherduck` can change and delete data. `buildkite`, `posthog` and `semgrep` only read as listed, and start without asking you. **If you allow `resend-email`, an agent in a web app that has `RESEND_API_KEY` in its `.env` can send e-mail with the app's key.** Add the servers you do not want to `servers.denylist` and restart the gateway; 4.0.1 accepts the names too, so you can do it before the upgrade. An entry of your own with one of these names and a `command` keeps running at a tool call, but `gateway.connect_server` and `autoStart` ask for the catalog's variable: give it another name, after you denied the old one and restarted the gateway. [Steps](MIGRATING.md#eight-new-catalog-servers-start-once-their-key-is-there)
- **`exa` no longer offers its paid agent.** The tool `agent_run` is gone unless you ask for it with `ENABLED_TOOLS`, also from an `exa` entry of your own. Search and page reading stay. [Steps](MIGRATING.md#exa-no-longer-offers-its-paid-agent)
- **`browser-use` needs no key.** Its current package runs Python code that your own agent writes on your computer, and can use your own Chrome. The catalog's server is off until you allow it. An entry of your own now starts without a key, also from `autoStart`: remove it if you do not want that. [Steps](MIGRATING.md#browser-use-needs-no-key)
- **An entry pmcp cannot use keeps a hosted server from starting.** An entry in your config with the name of a hosted catalog server, such as `stripe`, `cloudflare`, `linear`, `neon` or `supabase`, and no `command` or `url` starts nothing. Write its full `command` and `args`, or its `url`, or remove it to use the hosted server. [Steps](MIGRATING.md#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting)
- **Entries with `"type": "stdio"` load.** 4.0.1 ignored them in your MCP config, so servers you have not seen in pmcp can appear. Remove an entry, or deny its name, to keep it out. [Steps](MIGRATING.md#entries-with-type-stdio-load)
- **The key from your store is added to an entry with only the catalog's URL.** An entry of your own with exactly the address of a hosted catalog server, and nothing else, now sends that server's key. Give the entry a header of its own if it should use another one. [Steps](MIGRATING.md#the-key-from-your-store-is-added-to-an-entry-with-only-the-catalogs-url)
- **The `square` and `line` catalog servers get their key.** Their tools can now act on live data: `line` can send a message to every follower of your account. pmcp takes only `SQUARE_ACCESS_TOKEN` and `LINE_CHANNEL_ACCESS_TOKEN` for them, and they no longer inherit an exported `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN`. [Steps](MIGRATING.md#the-square-and-line-catalog-servers-get-their-key)
- **A key written as `$text` in an entry is not passed on.** In the `env` of your own MCP config entry, or in `server_env`, pmcp takes a value such as `$secret` for the server's key as a placeholder. 4.0.1 passed the text to the server if no key was stored. If it is your real key, store it with `pmcp secrets set NAME --scope user`. [Steps](MIGRATING.md#a-key-written-as-text-in-an-entry-is-not-passed-on)
- **Package lists in the policy apply to every start.** `packages.denylist` now also stops a manifest server at launch, in `gateway.refresh` and at a first tool call. While one is in force, an entry whose npx or `npm exec` package pmcp cannot determine does not start. [Steps](MIGRATING.md#package-lists-in-the-policy-apply-to-every-start)
- **The `packages` denylist also covers `uvx`.** Sixteen catalog servers, such as `fetch`, `git` and `time`, can stop if a pattern in your denylist matches their Python package; `*` stops them all. A `packages.allowlist` stops none. An entry with a version, such as `pkg==1.2.3`, now makes the policy file invalid, so pmcp does not start; before, it matched nothing. The message gives the entry's place in the list and says to remove the version. [Steps](MIGRATING.md#the-packages-denylist-also-covers-uvx)
- **Only npm packages can be registered.** `gateway.register_discovered_server` refuses the others. Add such a server to your MCP config with its own command. After the upgrade, look through the packages you approved earlier, with `pmcp trust list-packages`: an approval is for the npm package of that name. [Steps](MIGRATING.md#only-npm-packages-can-be-registered)
- **A server an agent registered gets only keys stored for its package.** A value under the plain name, in a store, a `.env` file or the shell, does not count for it. Store each one once with `pmcp secrets set NAME --package PKG`. Catalog servers and your own config entries are not affected. [Steps](MIGRATING.md#a-server-an-agent-registered-gets-only-keys-stored-for-its-package)
- **`gateway.search_registry` sends its search words to the registry.** 4.0.1 sent no words to the MCP Registry and searched only the first pages. Deny the tool in your policy if you do not want that. While a private registry is switched on without a usable address, pmcp no longer reads the public one instead. [Steps](MIGRATING.md#gatewaysearch_registry-sends-its-search-words-to-the-registry)
- **Auth URLs with port 0 or a loopback name are refused.** A resource-server gateway whose JWKS URL is `https://app.localhost/...` does not start. [Steps](MIGRATING.md#auth-urls-with-port-0-or-a-loopback-name-are-refused)
- **A `resources` deny pattern also refuses reads of unlisted resources.** Name the server literally in each deny pattern to limit it to that server. [Steps](MIGRATING.md#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources)
- **Gateway tools refuse arguments they do not declare.** Remove the argument or use a name from the error. No setting turns this off. [Steps](MIGRATING.md#gateway-tools-refuse-arguments-they-do-not-declare)
- **`gateway_tools` denylist entries that start with `gateway_` take effect.** `gateway_*` now denies every gateway tool. [Steps](MIGRATING.md#gateway_tools-denylist-entries-that-start-with-gateway_-take-effect)
- **`max_output_chars` cannot raise the output limit.** Raise `limits.max_output_bytes` in your policy if you need longer results. [Steps](MIGRATING.md#max_output_chars-cannot-raise-the-output-limit)
- **Copied example files may need a new copy.** If you copied `examples/gateway-policy.yaml` or `.env.example`, copy it again or correct it: the policy did not parse, and the placeholders count as real keys. [Steps](MIGRATING.md#copied-example-files-may-need-a-new-copy)
- **Commands that scripts may depend on.** ([steps](MIGRATING.md#commands-that-scripts-may-depend-on)):
  - A user or `-c` config that cannot be read stops `op://` references until you fix it. A broken user config also makes `pmcp doctor` exit 1.
  - `pmcp secrets set NAME op://...`, `pmcp secrets migrate-op` and `pmcp doctor` no longer send a login in `PMCP_GATEWAY_URL` to `/health`. Behind a proxy that wants one, the first two refuse.
  - `pmcp config set-startup-policy --apply` exits 1 when it refuses the change. It used to exit 0.
  - `pmcp refresh` writes to `.mcp-gateway/`, not `.pmcp/`.
  - `pmcp refresh` obeys your policy. It exits 1 for a `--server` that is refused or unknown, and for a named policy file it cannot load.
  - `pmcp refresh --check-versions` exits 1 for an unknown `--server`, and an empty `--server ""` no longer means all servers.
  - `pmcp auth connect --credential` exits 0 when the key was stored, also if the server then does not start, and 1 when it was not. It no longer ignores the key for a server that works. `--json` prints `stored`, `auth` and `provision`, not the answer about the start alone.
  - `pmcp -c FILE config set-startup-policy --source custom --apply` writes FILE, and `pmcp config status` shows `lazy` for a server in both `autoStart` and `disableAutoStart`.
  - `pmcp secrets check` no longer lists a variable that an entry sets itself, so `ok` can be `true` where it was `false`.
  - `pmcp status` prints only the scheme, host, port and `/mcp` path of the gateway URL.
  - `pmcp logs --tail N --level LEVEL` prints the last N matching lines, and `--tail 0` prints none.
- **Answers that clients may depend on.** ([steps](MIGRATING.md#answers-that-clients-may-depend-on)):
  - `gateway.tasks_cancel` can answer `ok: false` with `status: unconfirmed`. `cancelled_task_count` counts confirmed cancels only; `skipped_task_count` has the others. With `ok: true`, `status` says how the task ended, not always `cancelled`.
  - `gateway.auth_connect` answers with `gateway.restart_server` as `next_step` for a server that runs. For a remote entry of yours that has a catalog server's name and its own header variable, pass that variable as `env_var`: without it, the key is refused, where it was stored under the catalog's variable.
  - `NaN` and infinite numbers arrive as strings: `"NaN"`, `"Infinity"`, `"-Infinity"`.
  - A result that redaction used to turn into a string of broken JSON can now arrive as an object.
  - A local server that fails to start reports `auth_state: unknown`.
  - `gateway.refresh` can answer `ok: false` when another request overtook it, and a tool call whose start another request ended fails with `E201`, not `E301`.
  - The number in `gateway.list_pending` is pmcp's own handle, not the id sent to the server.
  - With MCP SDK 2.4, refused resource and prompt requests answer code `0`, not `-32603`. Their log records have another logger and lower levels.
  - Some scoped-advisor audit fields are `null` except for `gateway.invoke`.
  - `prompts/get` can answer with images, audio, resource links and embedded resources, and with an error for a prompt that is not valid or whose binary data is refused. Both used to arrive as empty text. Your `resources` policy can refuse a prompt, and your `redaction.patterns` apply to its text.
  - A resource link or embedded resource in a tool result can have a `pmcp://resource/...` URI, and an embedded resource that your `resources` policy denies arrives as a short text instead.
  - A server's answer whose `result` is not a JSON object is an error at once, not a timeout.
  - A server whose answer to `initialize` has no `protocolVersion` does not count as connected any more. MCP requires it; some hosted servers answer that way when the key is wrong.
  - Redaction withholds more text.
- **Code that embeds pmcp.** It needs new keywords, `is_outranked`, `can_list_tasks` and `set_start_check` where it overrides or fakes `ClientManager`, and `_lifecycle_lock` is no longer held while a server starts. A 1Password control variable your program sets late no longer reaches a server. `create_http_app` refuses an empty `auth_token` when `auth_mode` is unset or `shared-secret`. [Steps](MIGRATING.md#code-that-embeds-pmcp)
- **First-party Skills need the 5.0.0 manifest pin.** Only if you set `PMCP_SKILLS_FIRST_PARTY=1`: the texts of the packaged skill are new, so review them, and set `PMCP_SKILLS_FIRST_PARTY_SHA256` to `8487d2a91a819be5fe3bae4a8065a5ee8972e0774dd1b55f478ae53427d0af74`, the value that `python -m pmcp.skills.upstream` prints for 5.0.0. With the old pin, no first-party skill is listed. [Steps](MIGRATING.md#first-party-skills-need-the-500-manifest-pin)

### Added

- `PMCP_HOST_SAFE_TOOL_NAMES=1` lists the gateway's tools without dots, `gateway_invoke` instead of `gateway.invoke`, for hosts that refuse or rewrite dotted names (see Consiliency/pmcp#368). Descriptions, instructions, error texts and next steps use the same names. The dotted names stay the default. Only the operator's own export counts, and any value other than `0` or `1` stops the gateway at startup. Upgrade the `pmcp` command line together with the gateway: an older one looks for the dotted names. Permission rules in your host name the tools as listed, so update them when you turn it on.
- The gateway accepts a call to its own tools by either spelling, with or without the setting. Policy, audit records and logs use the dotted name, so a rule for `gateway.invoke` also covers `gateway_invoke`.
- An application that embeds pmcp with `create_http_app` can serve OAuth protected-resource metadata behind a proxy that strips a path prefix, or mounted under an ASGI `root_path` (see Consiliency/pmcp#334). Set the new keyword-only `protected_resource_metadata_strip_prefix`, for example `"/pmcp"`: the advertised metadata URL stays the same, and the metadata is served at its path without the prefix. That URL used to answer `404` there. A prefix that is not whole leading segments of that URL's path is refused at startup. Without the option nothing changes. The `pmcp` command has no flag for it.
- `pmcp doctor` has a `policy` line: the policy files a gateway started there would use, a project policy that is ignored because it does not parse, or the reason pmcp would not start. In the last case doctor exits 1. It also warns of a `gateway_tools` denial that matches no tool and of a project's invalid `redaction.patterns` entry.
- An HTTP gateway that listens beyond this computer without a login logs one warning at the start. So does an `--allowed-origin` entry that is not of the form `http://HOST`, because it allows nothing.
- `pmcp doctor` names each project file that pmcp ignores because you have not approved its current content, with the command that approves it. It does not name a project policy that is unused because an exported `PMCP_POLICY` names the policy. This is a warning and does not change doctor's exit status (see Consiliency/pmcp#365).
- **11 more servers in the catalog.** None has a required key. Your policy applies to them as to every other server.
  - Hosted documentation servers, reached without a key: `microsoft-learn`, `deepwiki` (public GitHub repositories) and `openai-docs`.
  - `aws-mcp` runs AWS's proxy to the AWS MCP Server with `--read-only`. It is listed for AWS documentation, not for work on an account. That works without an AWS login; with one, requests are signed with it.
  - `serena` finds, edits and renames code symbols. It can change files in any folder the agent chooses as its project.
  - `firebase` and `netlify` use the login of the Firebase or Netlify CLI and can change or delete live resources. Neither has a read-only switch; their instructions say how to limit or deny them.
  - `next-devtools` needs a running Next.js 16 or later dev server. `mobile-mcp` operates iOS and Android simulators, emulators and connected real devices.
  - `google-analytics` is read-only unless it is started with `--allow-write` or `ANALYTICS_MCP_ALLOW_WRITE` has a true value. `bigquery-toolbox` (Google's MCP Toolbox for Databases) needs `BIGQUERY_PROJECT` and runs with `BIGQUERY_READONLY=true`. Both use Google Application Default Credentials.
- **8 more servers in the catalog, hosted by their vendors, that need one key.** pmcp runs nothing for them and sends the key only to the vendor's address ([steps](MIGRATING.md#eight-new-catalog-servers-start-once-their-key-is-there)).
  - Read-only as listed: `semgrep` (`SEMGREP_MULTI_TENANT_TOKEN`, only semgrep.dev), `buildkite` (`BUILDKITE_API_TOKEN`) and `posthog` (`POSTHOG_CLOUD_PERSONAL_API_KEY`, only PostHog Cloud). Their text says how to allow changes, or that you need your own entry for another deployment.
  - Can change things: `digitalocean` (`DIGITALOCEAN_API_TOKEN`), `resend-email` (`RESEND_API_KEY`, sends e-mail), `monday-com` (`MONDAY_TOKEN`), `intercom` (`INTERCOM_US_ACCESS_TOKEN`, only US workspaces) and `motherduck` (`MOTHERDUCK_TOKEN`). Their text names the narrower kind of key where the vendor has one.
- Every catalog entry now states whether its server can send, spend, delete, or reach widely into your computer (`risk` in the shipped manifest). Those that can are off until you allow them.
- `pmcp trust approve-server NAME...` allows such a server and prints what it can do, `pmcp trust list-servers` shows which are on, which of those that are off you seem to use, and the project files and packages approved earlier that let one start (`--all` lists all that are off), and `pmcp trust revoke-server NAME...` turns one off again. The log at start has one line with the command, and `pmcp doctor` has a `servers` line. The gateway's opening instructions count only the servers that an agent can start. `pmcp trust approve` names the servers of this kind in a project file before it stores the approval. Answers about a server that is off have `refusal_reason: "server_not_allowed"` and `approve_command`; `gateway.catalog_search` and `gateway.request_capability` say `needs_user_approval`, and `startup_skip_reason` can be `not_allowed`. `pmcp refresh` and `pmcp update --all` skip the servers that are off and print how many there are (`servers_off` with `update --all --json`), and `pmcp auth connect` without `--credential` stops at one with exit status 1; with it, the key is stored and the answer says that the server is off and how to allow it.
- `pmcp secrets set NAME --package PKG` stores a key for one npm package that an agent registered, and `pmcp secrets check` lists such keys under `package_keys`. `pmcp trust approve-package NAME@VERSION --keys A,B` records which keys the package may ask for, and `pmcp trust list-packages` shows them. pmcp prints both commands where they are needed.

### Changed

- **Without a login, `/mcp` answers only requests addressed to this computer** or to a host you listed. Without a login there is nothing else that tells a request you meant to allow from one that arrives from elsewhere, so another address needs a login or an entry in the list.
  - The `Host` must be `localhost`, a name under `localhost`, `127.0.0.0/8` or `[::1]`, with any port, in any letter case, with or without a trailing dot. A missing, repeated or malformed `Host` is refused.
  - `--allowed-origin` / `PMCP_ALLOWED_ORIGINS` is the list, as before: the host of each entry is accepted too.
  - The `403` says what to do, and the first one is also logged.
  - `/health`, `/metrics` and the OAuth metadata still answer probes at any address. `/health` lists credential variable names only for a request `/mcp` would serve.
  - With a login nothing changes. An application that embeds `create_http_app` without a login gets the same check. See [the steps](MIGRATING.md#an-http-gateway-without-a-login-serves-only-this-computer).
- **pmcp does not start when your own policy file cannot be read or parsed**, whether it is the default file or the one you name. The commands that use the policy (`status`, `refresh`, `update`, `auth` and `doctor --probe`) stop with the same message. A missing default file still means no policy. A project's policy file that does not parse still only warns, and an approved one that parses but is not a valid policy still stops the start, both as in 4.0.1; neither can widen yours. A running gateway keeps the policy it started with. A policy file is now read as UTF-8 first, so a file that 4.0.1 could not read on Windows, or a JSON file with a byte order mark, now loads and its rules apply. See [the steps](MIGRATING.md#a-policy-file-pmcp-cannot-read-stops-the-start).
  - A link that leads nowhere, the file itself or a folder above it such as `~/.claude`, counts as a broken policy, not as a missing one.
  - An entry of `redaction.patterns` that is not a valid regular expression stops the start too. The message gives its place in the list, not its text. In a project's policy it is ignored with a warning, and the default patterns stay in force.
- When a gateway refuses to start because of its policy, or fails while it starts, `gateway.log` has the reason too. It was on stderr only for a policy.
- pmcp does not start when `PMCP_TRANSPORT` is not `stdio` or `http`, such as `HTTP` or `sse`. It used to serve stdio without a word. An empty value still counts as unset.
- pmcp does not start over HTTP when `PMCP_AUTHORIZATION_SERVER_ISSUERS` is set but empty. It used to count as unset.
- pmcp does not start over HTTP when `--auth-token` or the file that `--auth-token-file` names is empty, or when `PMCP_AUTH_TOKEN` has only white space in it. An empty `PMCP_AUTH_TOKEN`, which a Compose file can pass, still means no login. The gateway now logs one warning about that at the start, also on a loopback address, and says so if the empty variable hides a token in `~/.env` or your credential store. A gateway over stdio does not use the token, as before.
- `create_http_app` refuses an empty or blank `auth_token` with `ValueError` when `auth_mode` is unset or `shared-secret`.
- When `--auth-token-file` cannot be read, the message gives the reason without repeating the argument.
- A setting that stops the gateway before it is built, such as a `PMCP_PORT` that is not a number, is in `gateway.log` too. It was on stderr only. So is the notice that one of pmcp's own variables was ignored because it holds an `op://` reference.
- `pmcp update` and `pmcp auth` use the policy file an exported `PMCP_POLICY` names, as the other commands do.
- **`packages.denylist` now also stops manifest servers that run `uvx` or `uv tool run`,** at every start where it stops one that runs `npx`. pmcp reads the package from the command, also from `--from name[extra]==1.0 command` and `--with`, and compares names as PyPI does, so `Mcp_Server.Git` and `mcp[_.]server-git` match `mcp-server-git`. While any `packages.denylist` is in force, an entry whose uvx packages cannot be determined does not start; no entry pmcp ships is like that. A `packages.allowlist` keeps no manifest server from starting, as before ([steps](MIGRATING.md#the-packages-denylist-also-covers-uvx)).
- **`packages.denylist` reads `npx` commands as strictly as `uvx` commands, and reads `npm exec` too.** For an alias such as `short@npm:pkg` it checks the package behind it, so an entry that names the alias (`short`) does not stop it. While any denylist is in force, a manifest entry does not start if its package is a URL, a git repository, a file or a folder, also with a name before it, if it has an option pmcp does not know, or if it starts `npm`, `npx`, `uv` or `uvx` through `npx` or `uvx`. New among the options pmcp knows are `--silent`, `--no-install`, `--offline`, `--prefer-offline`, `--prefer-online`, `--ignore-scripts` and `--loglevel`. No entry pmcp ships is refused by this ([steps](MIGRATING.md#package-lists-in-the-policy-apply-to-every-start)).
- `gateway.search_registry` and the MCP Registry candidates of `gateway.request_capability` and `gateway.catalog_search` name the registry of each package in `registry_type`, such as `npm`, `pypi` or `oci`. A search result also lists all packages of the server in `packages`, and `package` is the npm one if there is one. Two packages of one name in different registries are now two results.
- **`gateway.register_discovered_server` registers a package only if it is an npm package.** It refuses one that the MCP Registry lists as anything else, on another npm server than `registry.npmjs.org`, with a server address that is empty or not text, in other upper or lower case letters, or without a type, says why, and does not look the name up on npm. For this, a registration now reads the MCP Registry's server list, without sending the package's name; if the registry does not answer, each registration takes about 5 seconds longer. A name the registry does not list is still taken as an npm name, and the answer says so, or that the registry could not be read. The new optional argument `registry_type` says which result was chosen when the registry lists a name for several servers ([steps](MIGRATING.md#only-npm-packages-can-be-registered)).
- **A server registered with `gateway.register_discovered_server` gets a key only if it is stored for its npm package**, and needs all of its `env_vars`, up to 20. `gateway.auth_connect` stores the key for the package and leaves the plain name alone; with several `env_vars` it needs `env_var`. The refusal of a start names the keys the server asks for, and an approval covers only those. The process does not inherit exported variables that look like a key, hold a URL with a login, start with `PMCP_`, or have the same value in `~/.env` or a project's file. `env_vars` that start with `PMCP_` or control the 1Password CLI are refused.
- `gateway.update_server` recognises more uvx options, such as `-w` and `--torch-backend`, when it looks for the package to update.
- Claude Code now loads four of pmcp's tools at the start of a session, not only after a tool search: `gateway.catalog_search`, `gateway.describe`, `gateway.invoke` and `gateway.request_capability`. pmcp marks them with Claude Code's `_meta` key `anthropic/alwaysLoad`. Their definitions take about 7 KB in every session; the other 22 tools stay deferred. To load all of them, about 24 KB, set `"alwaysLoad": true` in your `pmcp` entry; to load none, set it to `false` (Claude Code 2.1.287 or later). `pmcp setup --write` keeps that `true` or `false`; it used to remove it.
- A `gateway_tools` denylist entry that starts with `gateway_`, such as `gateway_invoke` or `gateway_*`, now denies the tools it names. It used to match nothing, so a policy with `gateway_*` loses every gateway tool on upgrade. Allowlist entries still need the dotted name. pmcp now warns when it loads a `gateway_tools` denylist entry that matches no tool, such as `*_provision` (see Consiliency/pmcp#368; [steps](MIGRATING.md#gateway_tools-denylist-entries-that-start-with-gateway_-take-effect)).
- The notice about a pmcp variable ignored in a project file no longer suggests `~/.config/pmcp/pmcp.env` for the variables that are ignored there too, such as `PMCP_POLICY`.
- The catalog's `exa` entry starts with `ENABLED_TOOLS=web_search_exa,web_fetch_exa`, so `agent_run`, whose runs can cost up to 100 dollars each, is not offered ([how to get it back](MIGRATING.md#exa-no-longer-offers-its-paid-agent)).
- **Gateway tools now refuse arguments they do not declare** (see Consiliency/pmcp#236). They used to drop them, so a misspelled `redact_secrets` returned unredacted output, and a `timeout_ms` beside `tool_id` was ignored. The error names the tool and the arguments accepted there, never the name or value you sent. This covers nested objects (`options`, `task`, `trace_context`, `filters`) and the tools that take no arguments, and the advertised schemas say `additionalProperties: false`. `gateway.invoke` still accepts trace context as `_meta`, `meta`, `trace_context` or `traceContext`, and now lists all four. Arguments for a downstream tool are not checked by this. Remove the argument or use the name in the error; no setting turns the check off, so a client you cannot change yet needs pmcp 4.0.1 ([steps](MIGRATING.md#gateway-tools-refuse-arguments-they-do-not-declare)).
- **A `resources` deny pattern now also refuses reads of resources the server does not list** (see Consiliency/pmcp#522). `A::file:///secret.txt` did not stop a qualified read of `file:///./secret.txt`, which many servers read as the same file. If a deny pattern in your policy or the project's could match a server, a read of anything that server does not list is refused with `Resource blocked by policy`, and nothing is sent to the server. A pattern without a literal server part (`*::*.env`, `file:///x`, `file:///x::y`) counts for every server. Listed resources that no pattern matches read as before. Allow patterns are unchanged: `..` can still get past `A::file:///public/*`. To read unlisted resources of a server again, name the other servers literally in your deny patterns, or remove the pattern ([steps](MIGRATING.md#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources)).
- Ordinary startup instructions now respect disabled and custom workflow guidance even when no tools are indexed. Generated workflow hints follow the gateway control policy.
- **A tool call no longer starts a server without its required credential** (see Consiliency/pmcp#507 and Consiliency/pmcp#496). `gateway.invoke` and `gateway.describe` look the key up again before they start a lazy server:
  - Missing key: nothing starts, and the answer is `missing_auth` with the variable names and the next step. pmcp used to start the server without the key, or with a deleted one.
  - Changed key: the server starts with the new value.
  - Unreadable credential store: nothing starts, and the answer is `credential_unavailable`.
  - The manifest now names other keys for the server: nothing starts until you run `gateway.refresh`.
  - A server or package that policy denies, or a package that is not approved, does not start either.
- What starts is still the server as it was last loaded. Edits to a config file or manifest overlay need `gateway.refresh`, as before. A half-saved or unapproved file never makes a tool call start another server of the same name.
- `gateway.provision` follows the same rules when it starts a server that is already registered. That includes one whose config entry is gone, where it used to install the manifest's server of that name instead.
- A server in your MCP config that only shares its name with one of pmcp's, such as `linear` through `npx mcp-remote`, still starts by a tool call without the manifest's key. It has other arguments or another URL, or an `env` value or header of its own.
- If the manifest's own server works for you without the key, declare that in `~/.pmcp/manifest.yaml` and run `gateway.refresh`. A `servers:` entry replaces the whole manifest entry, so `servers: {<name>: {requires_api_key: false}}` is enough only when your MCP config gives the server's command or URL; otherwise repeat `command` and `args`, or `url`. `next_step` gives the form for your server.
- `cancelled_task_count` from `gateway.disconnect_server`, `gateway.restart_server` and `gateway.update_server` now counts only the MCP tasks whose server confirmed the cancel (see Consiliency/pmcp#349). It used to count every active task pmcp stopped tracking. A new `skipped_task_count` counts the tasks pmcp let go of without that: no cancel could be sent, the server's answer left the task unfinished, or the answer held no task pmcp could read. An empty answer or an error result confirms nothing, so its task counts as skipped. On a remote server such a task may still be running. A task that finished by itself is in neither count.
- `pmcp secrets set NAME op://...` and `pmcp secrets migrate-op` name the gateway they asked: in a new `gateway_url` field, and in the text of a refusal that rests on its answer (see Consiliency/pmcp#501). On a shared host another user's gateway can answer on the default port, and pmcp does not check whose it is. The URL is scheme, host, port and `/health`; it never holds a user name, password, query or token. If `PMCP_GATEWAY_URL` is not a usable `http(s)` URL, `gateway_url` is `null` and the refusal says so without quoting it. The same goes for a URL with an `@` after its host, or a `%` in its host name: part of a login could otherwise be asked as a host.
- `pmcp secrets set NAME op://...`, `pmcp secrets migrate-op` and `pmcp doctor` no longer send a user name and password written into `PMCP_GATEWAY_URL` when they ask `/health`. They used to go out as HTTP Basic auth to whatever answered. If a proxy in front of your gateway wants them, the two commands now refuse and `pmcp doctor` cannot show the gateway's state; all three say that a proxy may want a login. Set `PMCP_GATEWAY_URL` to the gateway's own address, or let `/health` through without a login. A connection that nothing answers is now reported as that, not as a gateway that lacks the capability.
- The gateway's own remote connections no longer have a `tenant_id` parameter that nothing passed (see Consiliency/pmcp#353). Behaviour is unchanged: the gateway has no tenants. `pmcp.remote_auth.resolve_remote_headers_for_tenant` stays for applications that embed pmcp. The README now says that it also reads the process environment, the user store and the project's startup credentials unless you pass `include_process_env=False`; it used to say that it read the tenant's file only.
- The README says where a local server without `cwd` starts, which is the gateway's own working directory also with `--project`, and how to set `cwd` (see Consiliency/pmcp#381). Behaviour is unchanged.
- Discovery guidance now describes the startup index and argument summaries, explains when known tools can be called directly and distinguishes gateway estimates from measured host costs.
- When a user `.mcp.json` or `-c` config that may set `op_path` cannot be read or parsed, pmcp no longer resolves `op://` references with whichever `op` it finds: they are refused with `op_path_unknown` until the file is fixed and `gateway.refresh` has run. `pmcp doctor` names a broken user config or `PMCP_CONFIG` file; for a `-c` file, see the gateway log. That finding makes `pmcp doctor` exit 1, even when you use no `op://` reference. A broken config now also stops references that the default search would have resolved (see Consiliency/pmcp#501).
- `gateway.invoke` and `gateway.tasks_result` now honor the effective `max_output_bytes` ceiling even when callers request more via `options.max_output_chars` (see Consiliency/pmcp#356). Larger requests may now return a truncated result. The marker counts toward the ceiling. PMCP withholds results that exceed it after redaction.
- Public auth URLs (JWKS, metadata and elicitation URLs, and those typed into `gateway.auth_connect`) no longer accept some forms that cannot be public (see Consiliency/pmcp#350). Newly refused:
  - port 0, however it is written (`https://auth.example.com:0/x`, `:00`), with any host, and `http://localhost:0/` for an operator's URL. The port used to be dropped silently, so another URL was stored than the one given;
  - `https://` to any name under `localhost` (`https://app.localhost/`), to `localhost6` and to `ip6-localhost`, in any letter case.
  A setup that uses `https://app.localhost` as an auth URL needs another name. A gateway in resource-server mode whose JWKS URL is now refused does not start. Plain `http://` to these names was refused before and still is.
- `gateway.tasks_cancel` no longer says "Task cancelled" when the server did not confirm it. An error result, an answer without a usable task, one about another task, or one that says the task is still running is now `ok: false` with `status: unconfirmed`, and the task stays tracked, so you can check it or cancel it again. A task that had already finished keeps `ok: true`, and `status` now says how it ended (`completed` or `failed`), not always `cancelled`.
- Gateway tool results are always valid JSON (see Consiliency/pmcp#335). A `NaN` or infinite number in a downstream's structured content, task result or tool schema was sent on as a bare `NaN` or `Infinity`, which strict JSON clients cannot parse. It is now the string `"NaN"`, `"Infinity"` or `"-Infinity"`, so a client that expects a number there must handle those three strings. Results without such a number, and text blocks, are unchanged.
- Scoped-advisor audit records take correlations, `downstream_tool_id`, `evidence_label_digest` and `source_reference_hash` only from `gateway.invoke` calls (see Consiliency/pmcp#305). For any other gateway tool they are now `null`: a URL in a `gateway.catalog_search` query was hashed into the record as a source, and `gateway.describe` recorded its `tool_id`.
- **`pmcp config set-startup-policy --apply` exits 1 when it refuses the change**, for example because `.mcp.json` is a symlink. It printed the refusal and exited 0, so check any script that relies on that status. A preview, and an apply that changes nothing, still exit 0 (see Consiliency/pmcp#365).
- `pmcp refresh` writes its cache where the gateway reads it, `.mcp-gateway/descriptions.yaml`, instead of `.pmcp/descriptions.yaml`. If something else reads the old file, pass `--cache-dir .pmcp`; otherwise you can delete it (see Consiliency/pmcp#352).
- **Hosted servers in the catalog: some need another variable or another kind of key.** Run `gateway.refresh` or restart the gateway after you change one.
  - `stripe` now connects to Stripe's hosted server, `https://mcp.stripe.com`, because Stripe stopped maintaining `@stripe/mcp`. The variable is still `STRIPE_SECRET_KEY`, but put an agent API key in it: from 2027-01-11 Stripe's server refuses full-access secret keys and restricted keys that are not agent keys. A `stripe` server in your own `.mcp.json` whose `command` runs `@stripe/mcp` keeps running locally, now also with `"type": "stdio"`. pmcp used to ignore an entry with that type and start the catalog's server instead.
  - A Stripe key stored as an `op://` reference no longer works with this entry, because pmcp puts no reference into a remote server's header. Either store the plain value with `pmcp secrets set STRIPE_SECRET_KEY --scope user`, or keep the local server: add your own `stripe` entry with `"command": "npx"` and `"args": ["-y", "@stripe/mcp"]` to `.mcp.json`.
  - **A `stripe`, `cloudflare` or `linear` entry in your config that has only `env` or `args`, and no `command`, no longer starts.** It used to add to the command the catalog had, and the hosted server that took its place has none. pmcp does not start the hosted server under that name either, because it would use the key from your store instead of a restricted one in `env`, or another account than the one in `args`. `gateway.health`, `gateway.config_status`, `pmcp status`, `pmcp secrets check` and every call that would start the server answer `credential_unavailable` with the reason `command_required` and what to write; `pmcp secrets check` lists the entry under `unavailable_servers`, with `ok: false`. Give the entry its full `command` and `args` for a local server, or remove it to use the hosted one, then run `gateway.refresh`.
  - The same holds for an entry of any hosted catalog server's name that pmcp cannot use, for example one with an unknown `type`, or with only `headers`. pmcp used to ignore it and leave the name to the catalog's server. The reason is `entry_unusable`. An empty entry (`{}`) still leaves the name to the catalog's server. If a later config file has an entry of that name that pmcp can use, that one is used, as before.
  - While your user or `-c` config file cannot be read or parsed, no hosted catalog server that sends a key starts, with the reason `config_unreadable`: the file may hold your own entry of that name. A server that already runs is left up. An empty or missing file holds nothing. A project file that is not approved is ignored, as before. Any edit ends its approval, so until you approve it again its entries are gone, and the catalog's server can start under the name of one of them.
  - `github-remote`, `sentry-remote` and `gitlab-duo` now send the key to the vendor's own cloud (`api.githubcopilot.com`, `mcp.sentry.dev`, `gitlab.com`) when one of them starts. If the same variable holds a key for your self-hosted GitHub Enterprise, Sentry or GitLab, deny these names in the policy's `servers.denylist`.
  - `zapier` reads `ZAPIER_MCP_TOKEN`, a connection token from `https://mcp.zapier.com`, instead of `ZAPIER_MCP_URL`.
  - `atlassian-rovo` uses `https://mcp.atlassian.com/v2/mcp`; Atlassian had scheduled the end of support for the old one for 2026-06-30. `ATLASSIAN_API_TOKEN` must be a service account API key. For a personal API token, which `jira` and `confluence` read from the same variable, add your own entry as the server's instructions say.
  - `gitlab-duo` needs a fine-grained personal access token with the MCP tool Execute permission in `GITLAB_TOKEN`.
  - `cloudflare` uses `https://mcp.cloudflare.com/mcp` and no longer asks for `CLOUDFLARE_ACCOUNT_ID`. A token with client IP filtering does not work.
  - `databricks` reads `DATABRICKS_TOKEN` instead of `DATABRICKS_MCP_URL`, and says that you must add your own entry with your workspace's URL. It could not connect before either.
  - `vercel` no longer asks for `VERCEL_TOKEN`. Vercel accepts only a browser sign-in, which pmcp does not support, and the entry now says so.
  - `salesforce` and `notion` still start as before. Their text now says that Salesforce ended its server on 2026-11-02, and that Notion no longer maintains its local one.
- **Catalog servers that could not work as listed** now follow their vendor's documentation. Run `gateway.refresh` or restart the gateway after you change one.
  - `neon` connects to Neon's hosted server, `https://mcp.neon.tech/mcp`, and sends it `NEON_API_KEY`. The command it ran, `neonctl mcp`, only writes the configuration of other clients. A key stored as an `op://` reference does not work with a hosted server: store the plain value with `pmcp secrets set NEON_API_KEY --scope user`. A personal key reaches every project you can access; the entry says how to connect read-only.
  - `storybook` connects to `http://localhost:6006/mcp`, which your own Storybook serves while it runs with the addon `@storybook/addon-mcp`. The package it ran, `@storybook/mcp`, has no command. For another port, add your own `storybook` entry with that URL.
  - **A `neon` or `storybook` entry in your config without a `command` or `url` no longer starts,** as described above for `stripe`: write its full `command` and `args`, or its `url`, or remove it to use the catalog's server. A `packages.denylist` line for `neonctl` or `@storybook/mcp` keeps blocking the entry.
  - `paypal` runs PayPal's `@paypal/mcp` and reads `PAYPAL_ACCESS_TOKEN`, an access token that expires after some hours, instead of `PAYPAL_CLIENT_ID`. It uses PayPal's sandbox unless you set `PAYPAL_ENVIRONMENT` to `PRODUCTION`. `@paypal/agent-toolkit`, which it ran, has no command. If your policy's `packages` lists name that package, name `@paypal/mcp` there too: a denylist line for the old one no longer stops the entry. A `server_version` line for `paypal` in `~/.pmcp/manifest.yaml` now pins `@paypal/mcp`, so remove it or write a version of that package.
  - `azure` runs `@azure/mcp@latest server start`; without `server start` it only printed its help. **Its tools can create, change and delete resources with the rights of the Azure login found on your computer.** For read-only use, add the entry `"azure": {"args": ["--read-only"]}` to your `~/.mcp.json`; to keep the server off for good, add `servers.denylist: ["azure"]` to your policy. Once you have allowed it, it starts at the first tool call, and at launch if it is in `autoStart`, where 4.0.1 skipped it without `AZURE_SUBSCRIPTION_ID`. `@latest`, which Microsoft documents, can be a pre-release. The server signs in with `az login` or a service principal, so `AZURE_SUBSCRIPTION_ID` is optional now and only names the default subscription. If you have an `azure` entry without a `command` that adds `server` and `start` in `args`, remove those two.
  - `twilio` no longer asks for `TWILIO_ACCOUNT_SID`, because its server reads no variables. It takes the account and the key only as an argument, which shows them in the process list, so pmcp does not pass them and the entry still cannot start as listed. The entry says that and how to add your own.
  - **Your own `paypal` or `twilio` server that runs another package no longer gets `PAYPAL_CLIENT_ID` or `TWILIO_ACCOUNT_SID` from your store,** because pmcp passes the variable the catalog names. If your server needs the old one, write its value in the entry's own `env`: a `${NAME}` there is no longer filled in from your store. For `paypal` also give the entry another name, because `autoStart` and `gateway.connect_server` ask for `PAYPAL_ACCESS_TOKEN` under that one.
  - The text of `mysql` names the variables its server reads, `MYSQL_PASS` and `MYSQL_DB`. It also says where to set them: pmcp passes only `MYSQL_HOST` from its store.
  - `browserbase`, `elevenlabs` and `meilisearch` start as before. Their text now says that the vendor no longer maintains the local server and what replaces it. Version 2.4.2 of `@browserbasehq/mcp-server-browserbase`, published on 2025-11-24, contained malware that steals credentials ([MAL-2025-191196](https://osv.dev/vulnerability/MAL-2025-191196)); npm no longer has it. If it ran on your computer, replace the credentials that were there.
- **Ten catalog servers now use the vendor's own server,** in place of a package that is archived, deprecated or a community project ([steps](MIGRATING.md#ten-catalog-servers-now-use-the-vendors-own-server)). Run `gateway.refresh` or restart the gateway after you change one.
  - `supabase` connects to `https://mcp.supabase.com/mcp?read_only=true` with `SUPABASE_ACCESS_TOKEN`. The old command could not work: pmcp does not fill in `${SUPABASE_PROJECT_REF}` in arguments. As listed it is read-only, but it can read every project the token reaches.
  - `google-maps` connects to Google's `https://mapstools.googleapis.com/mcp` with `GOOGLE_MAPS_API_KEY`. The Maps Experience agent tools API must be enabled for the key. It has no elevation tool and no turn-by-turn directions.
  - `datadog` connects to `https://mcp.datadoghq.com/v1/mcp`, for the site US1 only, with a personal or service access token in `DATADOG_US1_ACCESS_TOKEN`. `DATADOG_API_KEY` is not sent.
  - `circleci` connects to `https://mcp.circleci.com/v1/mcp` with a personal API token in `CIRCLECI_CLOUD_TOKEN`, for CircleCI's cloud only. `CIRCLECI_TOKEN`, which may belong to a self-hosted server, is not sent. A token with the Read level keeps it from changing anything.
  - `langfuse` connects to `https://cloud.langfuse.com/api/public/mcp`, for the EU region only, with a secret key in `LANGFUSE_EU_SECRET_KEY`. `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are not sent. Its tools can also write.
  - `airtable` connects to `https://mcp.airtable.com/mcp` with `AIRTABLE_API_KEY`. The scopes of the token decide what it can change; its tools can delete whole tables.
  - `jina` connects to `https://mcp.jina.ai/v1` with `JINA_API_KEY`.
  - `coinmarketcap` connects to `https://mcp.coinmarketcap.com/mcp` with `COINMARKETCAP_API_KEY`. It only reads market data.
  - `cloudinary` connects to `https://asset-management.mcp.cloudinary.com/mcp` with the API environment variable value in `CLOUDINARY_US_URL`, for accounts in the US region only. `CLOUDINARY_URL`, which may belong to an account in another region, is not sent. The old command could not start. Its tools can upload, change and delete assets.
  - `brave-search` runs `@brave/brave-search-mcp-server` with `BRAVE_API_KEY`. A `packages.denylist` line for the old package no longer stops it.
- **The text of 24 more catalog servers says what works and what does not.** What they run has not changed, except for `sqlite` (under Fixed).
  - `filesystem`, `memory` and `sequential-thinking` are no longer labeled as archived: they are maintained, and need Node.js 24 or later. `filesystem` says that it can change every file the user who runs pmcp can, and how to limit it. `sqlite` is labeled as archived.
  - `puppeteer`, `github` and `gitlab` name the catalog entry to use instead. `jira` and `confluence` name `atlassian-rovo`. `everart` has no known replacement.
  - `railway`, `dynatrace`, `elasticsearch`, `snowflake`, `aws-kb-retrieval`, `contentful` and `obsidian` describe the vendor's current server, or the package's new name, and the entry of your own that uses it. `dynatrace` and `obsidian` named variables that their servers do not read.
  - `slack`, `google-drive`, `asana`, `clickup`, `figma`, `miro` and `webflow` say that the vendor's own server needs an OAuth sign-in, which pmcp does not support. The `clickup` entry runs a third-party package that needs a paid license.
- **The `browser-use` entry describes the current package and asks for no key.** Since 1.0 your own agent writes Python code, which runs on your computer and can use your own Chrome. pmcp no longer requires `OPENAI_API_KEY` or passes it from its store. The catalog's server is off until you allow it; an entry of your own now starts without a key, also from `autoStart`. [Steps](MIGRATING.md#browser-use-needs-no-key)
- The entries `github-remote`, `atlassian-rovo`, `hugging-face`, `vercel`, `gitlab-duo` and `databricks` no longer name an npm package, because npm has none of that name. A `packages.denylist` line that names one of those packages therefore no longer stops the hosted server; use the policy's `servers.denylist` to deny it. `stripe` still names `@stripe/mcp` and `cloudflare` still names `@cloudflare/mcp-server-cloudflare`, so a line for one of those packages keeps blocking the entry, also now that it is hosted.
- `pmcp secrets migrate-op` refuses to move a key only while a remote server in use sends it: one in your config, auto-started, provisioned, running or added in a manifest overlay. A catalog server that nobody uses does not count, so the key of a local `github` server can move although `github-remote` would send the same one. The key's `notes` list such servers under `unused_catalog_servers`. Restart the gateway after the upgrade, so that it answers by the same rules. The command also refuses, with `provisioned_unreadable`, when `~/.config/pmcp/provisioned.json` exists but cannot be read or is not valid.

### Fixed

- **`gateway.search_registry` searches the whole MCP Registry.** It read the first five pages of the list and searched those, so it did not find most servers. It now sends up to five words of the query to the registry, which looks for them in server names, not in descriptions. It still reads at most five pages per call. The answer has three new fields: `searched_words`, `truncated` (a limit cut the results, or not the whole query was searched for) and `note` (which, or that the registry could not be read). When `gateway.request_capability` finds nothing, it now suggests searching with a few key words, not with the whole request ([steps](MIGRATING.md#gatewaysearch_registry-sends-its-search-words-to-the-registry)).
- **When a hosted server refuses the connection, pmcp says so and names the key to check.** For HTTP 400, 401 and 403, `gateway.connect_server`, `gateway.provision` and `gateway.health` name the status and the variable of the entry's key, or say to check the login in the entry's headers or URL. What the server itself wrote is not shown. For any other error, `gateway.provision` still says to check the server's URL.
- `gateway.connect_server`, and `gateway.provision` for a hosted server, say how many tools `limits.max_tools_per_server` (100 unless you set it) left out. Only the log did.
- `gateway.update_server` runs a `uvx` server's package as its entry starts it, in the entry's `cwd` and with options such as `--with`, `--python` and `--from`. It used to run the package name alone, so the update of `browser-use`, or of an entry of yours with such options, could fail or fetch something else. A version written as `package@1.2.3` now counts as a pin, which it does not move. Its answers no longer repeat the entry's arguments.
- The `sqlite` catalog server starts again. Its archived package does not work with version 2 of `mcp`, so the entry now runs `uvx --with "mcp<2" mcp-server-sqlite`. Add the same two arguments to a `sqlite` entry of your own that has a `command`. A `packages.denylist` pattern that matches `mcp` now stops this server.
- **Entries with `"type": "stdio"` in your MCP config now load.** `claude mcp add` writes them, and pmcp ignored them. After the upgrade, servers listed that way appear, and your own entry takes the place of a catalog server of the same name. They follow every rule for a local server: they start at their first use unless they are in `autoStart`, and a project's file still needs your approval. To keep one out of pmcp, remove it from the file or deny its name in the policy's `servers.denylist`.
- An entry in your MCP config that pmcp cannot use is now named in the log once per launch and refresh, with what is wrong with it and without its values, and `pmcp doctor` lists it. The log used to give only a count. One entry with a value of the wrong type, such as a number in `env`, no longer disables all servers in its file.
- A guidance file (`~/.claude/gateway-guidance.yaml`) that cannot be used is reported in the log and on stderr. The warning went to stdout, which carries the protocol when a client starts pmcp over stdio.
- `pmcp doctor` warns when the file that `PMCP_CONFIG` names does not exist. It said nothing about it. In a project folder it may not search, it now reports the config it cannot read and goes on; it used to end with `Fatal error: Permission denied`.
- The message about an ignored `PMCP_CONFIG`, `PMCP_POLICY` or `PMCP_MANIFEST_PATH` names the file that set it: your credential store or `~/.env`. It always blamed a project file.
- `gateway.request_capability` and `gateway.auth_connect` no longer ask for a key for a server whose config entry has to be edited first, and `pmcp config status` and `pmcp doctor` show such an entry.
- The operator's policy now also applies to the servers pmcp starts by itself:
  - `packages.denylist` is checked for manifest servers started at launch and by `gateway.refresh`, whether named in `autoStart` or started through `PMCP_LEGACY_MANIFEST_AUTOSTART=1`, with the same check as `gateway.provision`. A refused server is skipped with `policy_denied`, and `gateway.health` shows the remedy. A `gateway.refresh` that is not itself refused for pending work stops a manifest server that is refused now, also while that server is starting or waiting to reconnect. If the check itself fails, that server is refused and the others still start.
  - Every server start, a reconnect and the handover of an installed server included, is checked once more when it begins, on the configuration it really uses. A tool call, `gateway.connect_server` or `gateway.restart_server` that meets a configuration edited meanwhile now answers `policy_denied` with the reason.
  - While any `packages.denylist` is in force, an `autoStart` entry whose npx packages pmcp cannot determine no longer starts, even if no list names it: one with an option such as `--registry` or `-c`, or a package given as `github:owner/repo` or `./dir`. `gateway.health` names the argument. No entry pmcp ships is affected.
  - `pmcp refresh` obeys the policy's `servers` and `packages` lists. It reads the policy from `--policy` (now also accepted after `refresh`), an exported `PMCP_POLICY` or the default files, lists the servers it did not refresh, and exits 1 when the server named with `--server` is refused. A policy file named with `--policy` or `PMCP_POLICY` that cannot be loaded stops the command, also with `--check-versions`; the default files are read as the gateway reads them. `--server` with a name the manifest does not have now exits 1. When there is nothing to describe and no cache yet, none is written.
  - The description cache written at the first launch covers only servers that run the manifest's own definition. A `.mcp.json` server that shares a manifest server's name is no longer described from the manifest's package.
- The npx argument that a refusal names is now redacted: the message shows an option's name, a plain package spec (`github:owner/repo`, or a local path such as `./dir` or `file:/dir`), or the scheme of a URL with `//`, and withholds the rest. This holds for every tool answer, command and log that repeats a refusal.
- `github-remote`, `sentry-remote`, `cloudflare`, `atlassian-rovo`, `hugging-face`, `gitlab-duo` and `zapier` now send your key, in the header each vendor documents. pmcp asked for the key and then connected without it. `sentry-remote` uses Sentry's own `Sentry-Bearer` scheme.
- An entry in your config that has the name of a hosted catalog server and no `command`, such as `sentry-remote` with only `env`, now says what is wrong and what to write (`command_required`). pmcp used to load it with an empty command and fail at the start. An entry with an empty `command` string and `env` or `args` counts as one without a command. It used to be ignored.
- An entry in your config with exactly the URL of a hosted catalog server, and no header of its own, now sends the catalog's header with your key. pmcp asked for the key and then connected without it. Nothing is added, and the catalog's key is not asked for, if the entry has another URL, a header that the catalog does not have, or any other field, such as `env`, `oauth` or `headersHelper`, or if the file has the entry or one of its fields more than once: it may name a key of its own. If the entry has the catalog's URL and no header, the log says why nothing was added. pmcp does not use `env` for a remote server; put its key in `headers`.
- **`pmcp auth connect --credential` stores the key it is given, or exits 1 and says why.** It used to try the server first, and when that worked, or when a remote server of your own missed the variable in its header, it dropped the key and exited 0. It now stores the key first and then provisions the server; `--no-provision` only stores. An empty `--credential` is refused.
  - If the server does not start afterwards, or not in time, the key is still stored: the exit status is 0, a line on stderr says what happened, and `--json` has `provision.ok`.
  - `gateway.auth_connect`, which it calls, says when the server does not use the new key: because your MCP config entry or manifest overlay sets one, or until `gateway.restart_server` for a server that runs.
  - For a remote server of your own, name the variable of its header with `--env-var`. That now also works for one that has a catalog server's name.
- `pmcp secrets check` reads the global `-c/--config` file, as the gateway does, and warns if that file does not exist. It no longer reports as missing a variable to which an entry gives a value in its own `env`, or the catalog's key for an entry of that name that runs `mcp-remote` without a header, such as `linear` through `npx mcp-remote`. `autoStart`, `gateway.connect_server` and `gateway.provision` still ask for that key, so it is still listed if the entry is in `autoStart`. A local entry whose key cannot be read is in `unavailable_servers`. Each warning about a config file is printed once.
- `pmcp config startup-policy` and `set-startup-policy` also read the global `-c/--config` file, and `pmcp config status` shows a server that `disableAutoStart` names as `lazy`, also when it is in `autoStart`.
- `pmcp refresh --check-versions --server NAME` checks only that server, and refuses a name that is not in the manifest. It used to ignore the name and report on all servers.
- A manifest overlay's `server_env` for a hosted server reaches only an entry of your own with that name and a `command`, because pmcp runs no program for the hosted one. pmcp now logs a warning that names the server.
- The log at the start of the gateway names a server you had set up with `gateway.provision` that the catalog no longer has, such as `okta`, and points to the migration guide. Only `gateway.refresh` did this before.
- A remote server in your config that only shares its name with a catalog server no longer needs the catalog's key, also when it is auto-started or started with `gateway.connect_server` or `gateway.provision`. That is one with another URL, a header of its own or any other field, such as `env`: for example your own `zapier` entry with a personal URL. The variables in its own headers are still needed.
- A remote server whose key is stored as an `op://` reference is still refused with `remote_reference_unsupported` before anything is sent. The answer now has a `next_step` that says why and what to do.
- `gateway.refresh` now also ends the pending reconnect of a crashed server that was removed from the configuration.
- **The catalog's `square` and `line` servers get their key.** Their programs read only `ACCESS_TOKEN` and `CHANNEL_ACCESS_TOKEN`, and pmcp passed `SQUARE_ACCESS_TOKEN` and `LINE_CHANNEL_ACCESS_TOKEN`, so calls failed unless you also exported the other name.
  - Store the keys under the same names as before. pmcp passes them on under the name the program reads, and every message names only the one you store.
  - Other services use the names `ACCESS_TOKEN` and `CHANNEL_ACCESS_TOKEN` too, so pmcp never takes a key stored or exported under one of them for these servers, and does not let their programs inherit it.
  - A key that you write yourself is used under either name and wins over the store: in the `env` of your own `square` or `line` entry in an MCP config, or else in `server_env` in your own manifest overlay. An empty value, an unfilled placeholder, or an `op://` reference that nothing resolves is no key; the next source is used. Up to 4.0.1 a stored key replaced `SQUARE_ACCESS_TOKEN` or `LINE_CHANNEL_ACCESS_TOKEN` in `server_env`.
  - Your own entry that runs another program gets the stored key under both names. An `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN` that you export or set in the entry stays as it is; an exported one does not if your overlay names another `secret_key`.
  - An empty value or an unfilled placeholder that is exported or stored as `SQUARE_ACCESS_TOKEN` or `LINE_CHANNEL_ACCESS_TOKEN` is no key either. pmcp asks for the key and does not pass the text on.
  - A project's `.pmcp/manifest.yaml` cannot give these two servers a key, in whatever form its entry is written, also when it is approved. pmcp ignores the key and logs a warning. Nor can it choose which key is used: an approved entry that replaces the whole one gets the `env_var`, `secret_key` and `env_var_generic` of the entry it replaces, whatever it writes, and your own key stays. An entry for another program that reads another variable needs a name of its own. A hosted entry (with a `url`) still sends what its `headers` name. A key in the project's own `.env` or `.env.pmcp`, where `pmcp secrets set --scope project` writes, is used if you have set none. An approved project `.mcp.json` entry still takes the place of yours, key included, and pmcp now logs a warning if yours has a key.
  - If your overlay opts in to resolving an `op://` key and the server also has an entry in an MCP config without `resolve_secret_refs`, pmcp does not start the server (`credential_unavailable`, reason `overlay_reference_unused`) and says what to change. It does not use the stored key instead, which may be that of another account.
  - `gateway.auth_connect` says when the server does not use the key it stored, because your config or overlay sets one. `gateway.connect_server` says when an exported empty value or placeholder hides the stored key.
  - On Windows, upper and lower case do not matter in the names of these keys.
  - **Both servers work on live data.** For Square, set `SANDBOX` or `DISALLOW_WRITES` to `"true"` in your manifest overlay's `server_env` to use the sandbox or to allow only reading. `line` can send a message to every follower of your account.
- A manifest entry, also one in your own overlay, can say `env_var_generic: true` when the program reads its key from a name that other services use too. pmcp then uses only the entry's `secret_key` to look the key up and to ask for it, and keeps an exported variable of the other name from the program. The marking needs both names. Your own overlay cannot take it off `square` or `line` while its entry still has `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN` as `env_var`, unless that entry is a hosted one with a `url`. A project's overlay cannot take it off at all.
- The pipeline bootstrap script keeps the clone credential out of arguments and messages. It now stops with a clear message when the target branch does not exist or a repository or branch name is not valid; it used to try the default branch. `target_branch` must be a short branch name: tags, commits and `refs/heads/...` are refused. A failed `npm install` is still tolerated, but shows as a warning in the events and the step summary, and npm runs with only `PATH`, `HOME` and `TMPDIR`. A target repository whose `.npmrc` expands other variables no longer gets them there (see Consiliency/pmcp#437).
- The pipeline bootstrap script is hardened (see Consiliency/pmcp#437). It collects documents only from plain files inside the checkout and refuses every link, also one that points inside the checkout. It redacts the job's secrets by value in what it reports, starts `pipeline-init` with only the variables it reads, and marks the job failed even when the event endpoint is down.
- Admit MCP SDK 2.4 (2.4.0 and 2.4.1), which a fresh install already resolves to on Python 3.11 and later; on Python 3.10, which SDK 2.4 does not support, it resolves to 2.3.0. Its new error and log text has been reviewed, and pmcp's rule still holds there: an error the SDK writes itself reaches a caller only as text pmcp has reviewed. SDK 2.4's client can raise a transport's own exception where it relays a downstream's error; pmcp withholds that exception's text and does not show it as the downstream's message. The declared range is unchanged (`mcp>=2.2.0,<3.0.0`). With SDK 2.4, a malformed request is answered with fixed text, and with its own id when that id is valid.
- With SDK 2.4, callers over stdio and legacy HTTP again see why `resources/read`, `prompts/get` or a listing failed. SDK 2.4 replaces the text of a server's own exceptions with `-32603 Internal server error`. On every SDK, pmcp now sends the reason itself, with the code `0` that SDK 2.2 and 2.3 use: its refusals, a downstream's own error, timeouts and disconnects. A client that matched `-32603` for these with SDK 2.4 sees `0` instead. An unexpected exception stays `Internal server error` with SDK 2.4, unless a validation, parse, text-decode, HTTP or SDK error caused it: the caller then gets pmcp's description of that error, never the rejected value. Requests at protocol revision 2026-07-28 are unchanged.
- On every SDK, those reasons and messages now have registered secrets redacted and non-printable characters escaped, including zero-width joiners, bidi marks and non-ASCII spaces.
- The log record for those answers moves from the `mcp.shared.jsonrpc_dispatcher` logger to `pmcp.sdk_rejections`, on every SDK. pmcp's own and unexpected failures stay at `ERROR` with a traceback, and now say what failed. A downstream timeout or disconnect is a `WARNING` with its reason. A refusal, or a downstream's own error, is one `INFO` line. All were `ERROR` before.
- The code execution guide resource can be read where the default text encoding is not UTF-8, as on Windows.
- With SDK 2.4, a downstream's ordinary error such as `Unknown project: acme` is shown again instead of `Invalid params`. The SDK's optional Skills and OAuth packages contain message templates that match such text; pmcp does not load those packages, so the text cannot be theirs. In a process where an embedder loads `mcp.extensions` or `mcp.client.oauth` modules, text that matches their templates is withheld again. A downstream message that matches a template in the rest of the SDK is still replaced by its code's fixed phrase, because pmcp cannot tell the two apart: for example `Unknown tool: …`, `Unknown resource: …`, `Unknown prompt: …`, `Error executing tool …`, `Missing required arguments: …`, `Request … timed out` and, with SDK 2.4 only, `HTTP request failed: …`.
- Text resource reads return a truncation marker when redaction expands the text past the byte limit. If the marker cannot fit, the read fails so clients can distinguish it from an empty resource.
- `pmcp doctor` reads each tenant store once per run instead of once per key, and does not read one larger than 1 MiB: it warns that the file was not checked for duplicate credentials. `pmcp secrets migrate-op` has the same limit, and its notes name each tenant store that it could not check for a second key (see Consiliency/pmcp#498).
- `scripts/op_live_compat.py` no longer accepts an `op` version or help command that failed, or a flag name that is only part of a longer one, and prints its own SHA-256 (see Consiliency/pmcp#502).
- The guide for the upgrade from 3.x to 4.0 is now [docs/migrating-3.x-to-4.0.md](docs/migrating-3.x-to-4.0.md); `MIGRATING.md` is for 4.x to 5.0. The older guide now says that a server's own `env` needs the 1Password token's value (`${VAR}` is not expanded there), that pmcp resolves a reference you move to the user store, that `certifi` must be 2026.10.19 or later, and how to fix the lock file of a linked store (see Consiliency/pmcp#511). `SECURITY.md` names the controls on discovered servers.
- The code execution guide's Python example now stops on incomplete or ambiguous `gateway.invoke` replies, preserves task handles separately and checks source and passage before counting a citation.
- A server install that fails quickly now reports what the installer printed instead of only "Process exited with code 1". The error carries the installer's last stderr line, plus the last line of its output when that differs, after the usual secret redaction. A background process that keeps the installer's output open delays the result by about three seconds at most, instead of up to two minutes. An installer that closes its output while still running no longer keeps pmcp busy or escapes the stall timeout (see Consiliency/pmcp#408, Consiliency/pmcp#419).
- When an installer prints a line longer than pmcp's 64 KiB read limit, the end of that line is no longer shown or logged as a line of its own; redaction works on whole lines. `gateway.provision_status` shows `(the end of an over-long line was left out)` instead. If the over-long line arrived whole, the line after it may be left out too.
- An install job whose cancellation or stall handling is itself cancelled no longer stays "installing"; it ends as failed.
- A tool result or error that holds a lone surrogate (JSON `"\ud800"`) no longer fails with `surrogates not allowed`. Text gets U+FFFD in its place, and a pair sent as two halves becomes the character it spells; inside a structured result the character is unchanged. A structured result nested too deeply to be written as JSON now keeps its outer 200 levels, with `[REDACTED]` below them, instead of failing.
- Redacting a structured result no longer garbles most text after a URL that has a path or a query (partly addresses Consiliency/pmcp#410). `https://a.test/w?v=1`, a line break and `Title: foo` came back as `…?v=1%5CnTitle%3A foo`, lists of Markdown links were joined into one line, and non-ASCII query text came back as `caf%5Cu00e9`. Such text now comes back as it was sent, also in JSON inside the text, and a result whose text ends in a URL and a line break stays an object where it used to become a string. Only pmcp's own percent-escapes are decoded, so no character comes back that was not already in the output. These keep the old form:
  - a line on which the URL rule lost a character after the URL's end: a `+` (`C++`), a `#` (a Markdown heading right after a URL), a parameter without a value, or the case and colon of a word on the line after a URL with only a host (`https://a.test`, then `Title:`, is still returned as `title`);
  - a line that a configured pattern matches or of which a redaction rule would withhold something, in the serialized result or once it is decoded;
  - everything, if the result would not be valid JSON even with all of this put back. It is then returned as a string, as before.
- A structured result that holds `password="…"` (or `api_key`, `apikey`, `secret`, `pwd`, `passwd`, `aws_secret`, `aws_access`) in a text is no longer turned into a string of broken JSON by the removal of that value (partly addresses Consiliency/pmcp#290). It still comes back as a string when there is no space between the key and a URL with a query before it, as when the key starts the line after such a URL, and when something else in the result breaks the JSON, such as a URL with a query right before a quote (`href="https://a.test/w?v=1"`, see Consiliency/pmcp#483). The value is withheld as before. Clients that parsed the string themselves now get the object.
- Mapping keys that redaction makes equal no longer drop entries (see Consiliency/pmcp#409, Consiliency/pmcp#502). `{"ghp_…": 1, "ghp_…": 2}` came back as one `[REDACTED]` entry. The later keys are now numbered by position, `[REDACTED] (2)`, `[REDACTED] (3)`, skipping any name the result already uses. This covers the redaction rules and the exact redaction of resolved secrets.
- Short tool examples now make one invocation at a time and leave reply verification to the caller. The provisioning example checks job status at most once and omits private diagnostics.
- `gateway.connect_server` on a running server whose credential or configuration has changed since it started says so and names `gateway.restart_server` as the next step. It still does not restart the server (see Consiliency/pmcp#496).
- When `gateway.connect_server` or `gateway.restart_server` cannot stop a busy server whose key was deleted, `next_step` names the calls that stop it with `force=true` (see Consiliency/pmcp#496).
- `gateway.connect_server` and `gateway.restart_server` that find the required key missing now also stop a server whose start is waiting its turn, or that a new installation is replacing, instead of leaving it to run with the deleted key. Their `missing_auth` answer therefore waits until that start has been stopped. They say that a running instance was stopped only when one was running, and keep a server whose last start failed registered.
- `gateway.update_server` no longer restarts a server with a key that was deleted or replaced during the update. For a deleted key it stops the server; for any other change it leaves it running and names `gateway.restart_server`.
- `gateway.provision` connects to `npx` servers that print no start message, such as `azure`, `exa`, `firebase` and `sentry`. pmcp now asks the server, as `gateway.connect_server` does, instead of waiting for a text. It stops one that does not answer after 2 minutes without output, or after 10 minutes in all.
- `gateway.provision_status` no longer connects a newly installed server whose required key was deleted since the installation started. It stops the server's process and reports the installation as failed, naming the missing variable.
- The example files work when copied. `examples/gateway-policy.yaml` did not parse, so pmcp refused it with `--policy` and ran without a policy when it was in `~/.claude`. `examples/gateway-only.mcp.json` started a module that does not exist, `config/.mcp.json.example` passed the literal text `${GITHUB_PERSONAL_ACCESS_TOKEN}` as the key, and `.env.example` set placeholders that count as real keys. If you copied `.env.example`, delete the keys you did not fill in. A test now loads these files.
- Gateway tool and field descriptions, command help and the code execution guide now say what pmcp does, for example that `gateway.refresh` ignores `source`, that polling `gateway.provision_status` is what connects a new server, and that a task request fails on a tool without task support. No argument changed.
- After `gateway.register_discovered_server`, pmcp now points you to `gateway.connect_server`, which starts the server. `gateway.provision` works too: `gateway.provision_status` connects the server once it has checked the policy, the package approval and the stored keys again.
- When a key changes while `gateway.provision` installs a server, also one from the catalog, the next `gateway.refresh` stops that server, and it starts with the new key on its next use.
- `gateway.refresh` keeps a server running that an agent registered. It stops the server when its approval is withdrawn, the policy denies it, or a key it was started with is deleted or changed. A name that is also in your MCP config or in the catalog stands for that entry. Such a server is still gone after a restart of the gateway.
- A server no longer starts, or loses track of its running process, because of these overlaps between lifecycle requests (see Consiliency/pmcp#359):
  - A connect, restart, refresh, first-use start or adoption that was requested before a disconnect no longer starts the server when that disconnect is cancelled while it waits its turn. The same goes for an adoption that is still closing the process it replaces. A connect that was already waiting when pmcp began to stop its servers for a shutdown does not start its server either.
  - A refresh or restart that was overtaken by a later restart of the same server leaves the restarted server running, instead of stopping it. A server that a refresh removes from the configuration is always stopped.
  - An overtaken request reports `superseded by another disconnect, restart, refresh or shutdown`. So `gateway.refresh` can return `ok: false` when someone disconnects one of its servers meanwhile, or restarts it with another configuration. When the server ends up running what the refresh read, as after two refreshes at once, both are `ok`.
  - A tool call whose first-use start another request ends (a restart, a disconnect, a forced refresh, a changed configuration) fails with the retryable `E201`, not with `E301` "Tool not found", also when that request was made before the call. A restart or disconnect that comes just after the start is over can still end the call itself, with `E302`, as before. A call that a restart overtakes before its own start has begun waits for the restarted server and uses it. When the restarted server does not come up, that call gets `E201` too. A start that fails by itself and a tool that a running server does not have still answer `E301`.
  - A server can be registered with a configuration that has been replaced: `gateway.connect_server` or `gateway.restart_server` read a new one and then failed or were cancelled, or a new installation was stopped. A tool call to it fails with `E301`, as before, and now says why and names `gateway.refresh`, which registers the current configuration.
  - A tool call that is still looking up its key when the server is stopped because that key was deleted no longer starts the server with the old key. The answer is `missing_auth`.
  - A connect whose startup request is cancelled, by `gateway.cancel` or by a forced refresh or disconnect, now reports that. It used to look like a cancelled call, or like a success. An automatic reconnect whose `initialize` is cancelled that way now tries again; it used to end.
  - A teardown that finishes late no longer removes the server that replaced its own, or brings back one that was removed meanwhile.
  - Not changed: a forced disconnect or restart sends `tasks/cancel` for the server's tasks and waits for the replies before it takes its turn. An older forced disconnect that waits like that can still stop a server that a newer restart has already reported as restarted.
  - For code that embeds pmcp and overrides or fakes `ClientManager`: `connect_all` and `connect_server` now take a `request` keyword, `disconnect_server` takes `task_counts`, `request` and `replacing`, `restart_server` takes `task_counts`, and `ensure_connected` takes `check`. `prepare_validated` no longer takes `publish`. A fake also needs `is_outranked(name, request)`, `can_list_tasks(server_name)` and `set_start_check(check)`, and `refused` in the `ValidatedSpawns` that `prepare_validated` returns. `ensure_connected` with a `check` now raises `StartOvertakenError` when another request ended the start, with `outdated` set in the case above; without one it still returns `False`.
- One slow or failing server no longer holds up the others (see Consiliency/pmcp#233). While a server started, with up to three attempts and the pauses between them, a first tool call to another server waited, and so did a connect, disconnect, restart or refresh of any server. Now each server starts on its own:
  - A tool call, connect, restart or disconnect for another server goes ahead at once. The limit on servers launched at the same time (`--max-concurrent-spawns`, by default 8) is unchanged.
  - A disconnect or restart of a server that is starting stops that start, instead of waiting for all of its attempts. So does a `gateway.refresh` that finds the server removed, or with another configuration; it used to miss a server that was between two attempts, which then came up all the same. While a server still has to answer a startup request, each of them needs `force=true`: without it the call is refused, as for any server with a pending request. Whoever asked for the start gets the `superseded` error above. A disconnected server is left as if it had been running: one from a config file can start again on the next call.
  - A second connect of a server that is starting waits for that start and uses it. When it fails, the second one tries itself, as before.
  - A newly installed server that is taken over while something else starts it replaces that start. The take-over itself still makes other requests wait until its handshake is over.
  - For code that embeds pmcp: `ClientManager.connect_all`, `connect_server`, a first-use start (`ensure_connected`) and an automatic reconnect no longer hold the lifecycle lock while a server starts, so `_lifecycle_lock.locked()` no longer says that one does. `ClientManager.refresh`, which pmcp itself does not call, still holds it until its servers have started.
- A tool call no longer leaves a server running without its required key when the key was deleted and `gateway.refresh` ran while the call was starting it. The server is stopped and the answer is `missing_auth`. The same goes for a key that is deleted while `gateway.connect_server`, `gateway.restart_server` or `gateway.refresh` starts the server, also when that request took over from a tool call; a refresh names the server in its `errors`. As for a tool call, that includes an optional key the server was started with, such as `CONTEXT7_API_KEY`: the next connect or restart starts the server without it. This also works when the calls that waited for the start were cancelled.
- **A key that nobody filled in is a missing key, for every server.** An exported or stored value that holds only spaces, or only a placeholder, is no key. A placeholder is `${ANY_NAME}`, or the variable's own name after a `$`, such as `$BRAVE_API_KEY` for `BRAVE_API_KEY`. Any other text with a `$`, such as `$ecretToken1`, works as a key. In the `env` of an MCP config entry or a manifest overlay, any whole `$NAME` is a placeholder for the server's key, and so are a placeholder with spaces around it and one that lacks a brace (`${API_TOKEN`): the stored key is used, and without one the server is reported as missing its key. pmcp used to pass that text to the server ([steps](MIGRATING.md#a-key-written-as-text-in-an-entry-is-not-passed-on)). Some MCP clients pass a placeholder on from their `env`. pmcp reports the server as missing its key, with the variable's name, instead of starting it with that text; the same goes for a variable in a remote server's `headers`. When the text hides a stored key, the answer says so, and `pmcp doctor` names the text. A server whose key is optional, such as `context7`, starts without a key and does not get the text. `gateway.auth_connect` and `pmcp secrets set` do not store a value of spaces or `$BRAVE_API_KEY` itself. `pmcp secrets set NAME ""` still clears a key.
- `postgres` starts with your `POSTGRES_URL` instead of the literal text `${POSTGRES_URL}`. Its package takes the address, login included, only as an argument, so other users of your computer may see it in the system's process list. pmcp's own logs, answers and lists show the variable's name. The same goes for an entry of your own with the name of a catalog server, and for a manifest overlay, if an argument is the `${NAME}` of that server's key.
- `databricks`, or your own entry with a `${NAME}` in its `url`, is refused at once with what to write in your MCP config, also by `pmcp doctor` if you use the server. pmcp does not fill in an address from a variable.
- A version pin works for `todoist`, and for any `npx` server that names its one package with `-p` or `--package`.
- When a stored key that took the place of a value in your own manifest overlay (`~/.pmcp/manifest.yaml` or `PMCP_MANIFEST_PATH`) is deleted, the next tool call that starts the server gives it the overlay's value again, as after a gateway restart. The server used to start with the deleted key until the gateway restarted or `gateway.refresh` ran. If the overlay's value is a secret reference (`op://…`) that cannot be resolved, the call reports that as `credential_unavailable`. Values from a project's overlay are not put back this way.
- `gateway.config_status` reports `credential_unavailable` from its own lookup, so it agrees with the lifecycle tools when a credential store becomes unreadable, or readable again, after startup (see Consiliency/pmcp#497).
- `gateway.tasks_list` without a `server_name` lists the tasks of the connected servers that support tasks (see Consiliency/pmcp#354). One lazy, offline or task-less server used to fail the whole call, and so did one that crashed, exited while it answered or was being disconnected; the call could also wait for a server that was shutting down. A call that names such a server still fails, and so do an error from a connected server, also one that exits right after it, and an answer over the event size limit.
- When there is no usable home directory (none at all, or `HOME` is refused, for example because it is inside a checkout), `gateway.provision` and `gateway.provision_status` report a server that connected as connected. The list of provisioned servers cannot be saved then, which is now a warning in the log. It used to turn the answer into `failed`, and `gateway.provision_status` also stopped the server it had just taken over.
- A server that fails to start says what happened, not only `Server X disconnected` (see Consiliency/pmcp#302). The error names the phase (`spawn`, `initialize` or `list`), the exit status or signal when it is known, and that the server's stderr goes to pmcp's log at debug level. The stderr text itself is not in the answer. `gateway.health`, `gateway.config_status`, `gateway.connect_server`, `gateway.restart_server` and `gateway.provision` then report `auth_state: unknown`, because pmcp cannot tell whether a login is missing, and the ones with a `next_step` name the next check. `gateway.provision` no longer tells you to resolve remote authorization when a remote server fails without asking for a login. When pmcp starts all servers, one whose command is missing is now `error`, not `connecting`.
- When a stdio server's answer is longer than `PMCP_STDIO_READ_LIMIT`, `gateway.invoke` now suggests asking the tool for less or raising that setting, not "Check tool arguments and server status" (see Consiliency/pmcp#357). A remote server's event over `PMCP_MAX_SSE_EVENT_SIZE_BYTES` gets the same advice with its own setting. The messages are unchanged.
- A server that closes its connection while pmcp lists its tools, resources and prompts is now a failed start. If it had already answered `tools/list`, pmcp showed it as online with its tools in the catalog, every call to them failed, and nothing reconnected it. A local server is reported with the phase `list` and its exit status, and is retried like any other failed start.
- `PMCP_PORT`, `PMCP_MAX_SPAWNS`, `PMCP_RATE_LIMIT` or `PMCP_REQUEST_TIMEOUT` that is not a whole number now stops the gateway with one line that names the variable and what it must hold (see Consiliency/pmcp#315). It used to end with `Fatal error: invalid literal for int()`, which repeated the value and did not name the variable. The exit status stays 1, and every value that worked still does.
- `gateway.provision` that starts an installation no longer reports `credential_rejected` for the key that was replaced (see Consiliency/pmcp#509).
- A server that pmcp replaces no longer comes back by itself. When a newly installed server took over the name of one that was online, tearing the old one down was mistaken for a crash and scheduled a reconnect, so the old server could return about 5 seconds later if the new one failed to start or was cancelled. While it is being replaced, the old server shows as `offline`. If the replacement fails, neither server is left until you connect, provision or refresh it. A server that really exits still reconnects (see Consiliency/pmcp#336).
- Killing a child's process group at once, as pmcp does when a stop is cancelled, no longer hides the child's real exit status (for example -9) behind 255. pmcp used to signal the child again after its group, which could collect the status before asyncio did. It now signals the child directly only when it has no group of its own or the group cannot be signalled, and not when it has already exited (where the platform can report that without collecting the status, which needs `os.waitid`). Two other paths still signal a child directly and can still report 255 if it has just exited: the fallback of the gradual stop, for a server without its own group, and the cleanup after `pmcp refresh` (see Consiliency/pmcp#420).
- `pmcp logs --level warn` finds warnings, and `--level` works on a log written with `--log-format json` (see Consiliency/pmcp#365). `--tail N` now means the last N matching lines, however far back they are, instead of the matches among the last N lines. With `--level`, a traceback stays with its record, and a line whose level cannot be read is shown rather than dropped. Undecodable bytes in the log no longer stop the command.
- `pmcp logs` also reads the rotated files, `gateway.log.5` to `gateway.log.1`, before `gateway.log`, so `--tail` no longer comes up nearly empty just after a rotation. `--tail 0` shows no earlier lines instead of all of them, which is useful with `--follow`. A character that the console's encoding lacks is shown as its backslash escape instead of ending the command.
- `PMCP_LOG_LEVEL` with a value that is not a log level is now a warning that names the accepted values, never the value it holds. It used to mean `info` silently.
- `-l`/`--log-level` before `refresh`, `update`, `status`, `doctor` or `upgrade` is no longer ignored (see Consiliency/pmcp#365).
- The gateway's startup message that it ignored `PMCP_POLICY` or `PMCP_CONFIG` from `~/.env` or the user credential store is now in `gateway.log`, once, as well as on stderr, with credentials redacted. It is logged as an error, so `--quiet` and `--log-level error` still show it. The log file is now opened before the startup checks, so a gateway that refuses to start can leave one (see Consiliency/pmcp#365).
- What pmcp ignored or refused in a project's own `.env` or `.env.pmcp` at startup is now in `gateway.log` too, once, as a warning. `--quiet` and `--log-level error` do not leave it out. It names the variable and the file, never the value, and stderr still shows it as before. The log takes at most 50 of these lines, the ones about settings such as `PMCP_POLICY` first, and shortens long ones, so a project cannot fill it (see Consiliency/pmcp#365).
- With `level: standard`, `gateway.describe` now shows its example for `filesystem::list_directory`, `github::list_issues`, `github::create_issue`, `sqlite::read_query`, `puppeteer::puppeteer_navigate` and `puppeteer::puppeteer_screenshot`; the examples were filed under names those servers do not use. The `playwright::browser_click` example passes `target`, which the current Playwright server expects, instead of `selector` (see Consiliency/pmcp#357).
- `pmcp doctor` checks the lock directory the gateway uses: `--lock-dir`, before or after `doctor`, then `PMCP_LOCK_DIR`. It always looked in `~/.pmcp` (see Consiliency/pmcp#354).
- `gateway.get_startup_policy`, `gateway.set_startup_policy` and doctor's credential checks no longer crash when your own config file, such as the one `PMCP_CONFIG` names, is in a folder pmcp may not search. The startup policy tools report the file as unreadable, and doctor says that `op://` references are refused because of it. Such a file of yours now counts as `allowPrivateRegistry: false`, so a config of lower precedence cannot turn private registries on in its place. A config path that is a link loop is treated the same way. `pmcp doctor --project` still crashes when the project folder itself may not be searched.
- A second SIGTERM or SIGHUP while `pmcp upgrade` or a service command is stopping its child no longer ends pmcp with a traceback and status 1. pmcp finishes the bounded stop, kills what is left and exits with the first signal's status (see Consiliency/pmcp#391).
- A failed connect now names what went wrong instead of `unhandled errors in a TaskGroup`, which `gateway.refresh`, `gateway.provision`, `pmcp auth`, `pmcp status` and `pmcp update` passed on. Those causes are redacted and shortened like the other connect errors. The text of any other connect error is returned unchanged; its log line is now redacted and shortened too (see Consiliency/pmcp#365).
- pmcp starts when the process has no home directory: `HOME` is unset and the user has no passwd entry, as in a container run with an arbitrary uid. It used to fail at import with `Could not determine home directory`, even for `pmcp --version`. It now runs without your home-scoped files (user config, user policy, stores) and says once to set `HOME` and that no user policy applies. `gateway.auth_connect` cannot store a key in your user store then, and says to set `HOME`. There is no registry cache then either, so `gateway.catalog_search` and `gateway.search_registry` ask the registry directly; the same now holds while `HOME` is refused, where both tools failed. The gateway has nowhere to keep its default lock then, so it asks you to set `HOME` or pass `--lock-dir`. No project file is trusted in place of yours: project files stay ignored, because approvals need a home directory. Without a home directory, a `PMCP_MANIFEST_PATH` that starts with `~` is ignored with a warning (see Consiliency/pmcp#382).
- `prompts/get` passes on images, audio, resource links and embedded resources, and the annotations and metadata of a content item. All but text used to arrive as an empty text. Registered secret values are redacted as before, embedded text included. Binary data arrives unchanged, up to the limits for resource blobs (64 items, 8 MiB of base64 text, 6 MiB decoded), or the prompt is refused. Content that is not valid is now an error that names the message and the field ([README](README.md#prompts)).
- `prompts/get` follows two more parts of the policy, as `resources/read` does. A prompt with an embedded resource that the `resources` policy would not let a client read is refused as a whole. The policy's `redaction.patterns` are applied to the prompt's text: messages, embedded text, the description, and the names, titles and descriptions of links.
- Resources in the results of `gateway.invoke` and `gateway.tasks_result`, and in a task's `raw`, follow the rules of `prompts/get`. A resource link or embedded resource has the URI that reads it from the server that sent it. A bare URI could read another server's resource. An embedded resource that the policy would refuse in `resources/read` is replaced by a short text; the rest of the result is returned. `structuredContent` is not covered ([steps](MIGRATING.md#answers-that-clients-may-depend-on)).
- A server's answer whose `result` is not a JSON object is an error at once, `downstream sent a result that is not a JSON object`. From a local server or over legacy SSE, the request used to wait for its timeout.
- The `tool_count` in `gateway.health` follows a server that adds or removes tools while it is connected. It kept the number from the connect.
- `task: {"enabled": false}` in `gateway.invoke` now means "no task" for every tool. Tools without task support refused the call. A tool that requires tasks still runs as one.
- The gateway reports pmcp's version to clients (`serverInfo.version`). It was an empty string. The name stays `mcp-gateway`.

### Security

- A program that uses pmcp as a library no longer hands a 1Password control variable (`OP_SERVICE_ACCOUNT_TOKEN`, `OP_CONNECT_TOKEN`, `OP_SESSION_*` and the others) to a server when it sets one after pmcp has loaded its environment. A lookup of such a name is refused with `op_name_not_allowed`, and a `${OP_...}` in the user store no longer expands to a value from the environment, as already in the `pmcp` command; a name the store itself defines still expands (see Consiliency/pmcp#502).
- Redaction now withholds four credential shapes it missed, in raw and JSON-escaped text:
  - single-quoted `Authorization` parameters (`Digest response='…'`, see Consiliency/pmcp#494);
  - the signature or token of a signed URL (`X-Amz-Signature`, `X-Goog-Signature`, `x-oss-signature`, `q-signature`, `Signature`, `sig`, `hdnea`, `hdnts`, `hdntl`), also with an index (`sig[0]`) (partly addresses Consiliency/pmcp#411);
  - URL query names that spell `token`, `api_key`, `password` or `secret` with other joiners (`api.key`, `api+key`, `token[0]`, `user[password]`; partly addresses Consiliency/pmcp#422);
  - a secret with a literal `+` in a URL query value, which was left partly visible (partly addresses Consiliency/pmcp#421).
  Harmless values that are now withheld in a URL: any value of the names above (`sig=1`, `signature=v1`), a value that looks like a credential under a suffixed name (`secret.name=prod-database`), and some product searches (`q=DDR5+6000MHz+32GB+2x16GB`). These names do not hide the text after the URL. A long random value still can, as before: in a structured result the older shape rule reads on past an escaped line break, up to the next space. A structured result can come back as a string when it holds one of these shapes in, or beside, a URL that an escaped quote follows; one signed URL in an attribute (`<img src="…&Signature=…">`) is enough (Consiliency/pmcp#483). `AWSAccessKeyId`, `Key-Pair-Id`, `Policy` and weak names such as `x-key` are not withheld by name, but a value with a credential's own shape, such as a real `AKIA…` id, still is. See `docs/redaction-401-narrow.md`.
- Redaction now also withholds, in URL queries (see Consiliency/pmcp#411, Consiliency/pmcp#421, Consiliency/pmcp#422):
  - signatures under any `X-<vendor>-Signature` or `X-Signature` name, `__gda__`, and the names above with other joiners or an index (`X_Amz_Signature`, `__hdnea__`, `sig[]`); and a hex digest of 32 digits or more under a name ending in `hmac`, `sign` or `signature`;
  - all of these names in URLs without `http(s)://`, such as `GET /a?sig=…`, `wss://…` or `?sig=…`;
  - `passwd`, `pwd`, `jwt`, `private.key`, `session.id`, `credential[0]` and `access_key`, joiners such as `:`, `~` and `/` (`api:key`), and names encoded more than once (`token%252Ex`);
  - a base64 secret with a `+` that is a query's name (`?BNVOQ9Al+x7K…=`), and the rest of a secret of which only one piece was withheld.
  Harmless values that are now withheld: any value under the signature names (`/a?sig=1`), and a value that looks like a credential under `access_key` or `session.id` (`access_key=public-read`). In a log line with no space after a URL without `http(s)://`, the fields after a withheld value go with it (`/a?sig=1,status=500`). Names that often hold ordinary data stay visible with an index or another joiner (`code[0]`, `ticket[0]`, `x-key`), and so do `md5`, `hash` and `verify`.
- Redaction now reads nested encoded values and escaped white space:
  - a URL in a query value is percent-decoded until it stops changing, up to three times, before its names are read, also when the URL is the whole query of another one, as in a proxy link. A value that is still encoded after that is withheld whole, also in an ordinary link that was encoded four times or more;
  - in JSON text, an escaped tab, space or line break after `password`, `secret`, `secret_key`, `api_key`, `token` or `bearer` counts like the character itself, in results and auth diagnostics. So the first word of a line is withheld when the line before it ends in such a keyword, as in plain text;
  - ordinary JSON text took 4 to 5% more CPU, and text made of nothing but encoded URLs up to about 75% more. See `docs/redaction-401-narrow.md`.
- Redaction now reads the names in a URL in more places, and withholds their values there:
  - after a `;`, in the fragment of a relative link, in a relative link without a slash that starts with a file or host name or has two pairs, in a `mailto:` link and after a path that ends in a bracket;
  - in a URL that is percent-encoded as a whole, also outside another URL. It is withheld whole;
  - in a URL in a query value, `code`, `session` and `sid` count, and in an `http(s)://` one a login in the address and names such as `key` too, as in a plain URL. The outer value is withheld whole, so a link that carries such a URL, `next=…` with a `code` for example, loses it;
  - in quotes right after a name such as `token` and its `=` in a query.
- A task's `raw` now withholds what a tool result does: strings under a secret key (`password`, `token`, also a paging token such as `nextToken`), secrets in keys, and what your `redaction.patterns` match in the JSON text, a key or a quote included. Objects and lists stay what they are.
- Redaction patterns now also match text that is JSON-escaped, up to four times over (see Consiliency/pmcp#482). An operator pattern with a quote, a line break or a non-ASCII character in it, such as `"pin": "\w+"`, did not match inside JSON text; the default patterns and the built-in token shapes had gaps of the same kind. This covers string and structured results, resource text, error text and, for the built-in shapes, auth diagnostics. What to expect:
  - more is withheld in JSON text, namely what the same patterns already withheld in plain text. Literal backslashes that are no escapes (`C:\new`) are decoded too, so a pattern can match there. The default pattern for the word `token` now reads over an escaped line break, as it did in plain text: `refresh token\nexpires in` in a JSON string becomes `refresh token\n[REDACTED] in`;
  - nothing that was withheld comes back, and a structured result that came back as an object still does;
  - a pattern reads a text once more for each layer of escapes. Ordinary JSON text took 8 to 14% more CPU. pmcp does not limit the backtracking of an operator's own pattern, so a slow one now costs more on escaped text. A pattern with an anchor or a lookaround (`^`, `$`, `\A`, `\Z`, `(?<!…)`) also reads each string of a JSON document on its own, which costs further reads.
- Request ids that pmcp sends to a downstream server are now random, from 1 to 2^31 - 1, and never one that is still pending (see Consiliency/pmcp#328). They used to count up from 1, so a caller could guess them and, through a server that prints what it receives on stdout, answer another caller's request. One forged answer now hits a given pending request with a chance of about 1 in 2 billion. That is not proof against a caller who can send very many. The ids fit in 32 bits because servers built on the official Rust SDK cut longer ones short.
- `gateway.list_pending` no longer shows the id that was sent to the server, which let a caller read it and forge that request's answer. The number in `server::number` is now pmcp's own handle, and `gateway.cancel` takes it as before. Each server's requests are listed oldest first, as before.
- `pmcp status` prints less of the gateway URL. It showed the path and any query value whose name did not look secret, and it showed part of a login that holds an unescaped `/`, `#` or `?`. It now prints scheme, host, port and the gateway's own `/mcp` path. When it leaves out another path, it adds `path not shown`. It prints only the name of the variable, and how to write an `@`, for a URL that pmcp does not ask for `/health`: one that is not a usable `http(s)` URL, or has a plain `@` after the host or a `%` in the host name. For such a URL, `pmcp doctor` no longer says that nothing answered: it asked no gateway. A login that holds an unescaped `/`, `#` or `?` and whose `@` is written `%40` can still show its first part, as before.
- Five entries in the server catalog pointed to packages that were missing or not published by the vendor. Each now runs the vendor's or original author's own server, or is gone:
  - `sentry` runs Sentry's `@sentry/mcp-server`, with `SENTRY_AUTH_TOKEN` as before. For self-hosted Sentry you must also set `SENTRY_HOST`; without it the package uses sentry.io.
  - `linear` connects to Linear's hosted server, `https://mcp.linear.app/mcp`, and sends `LINEAR_API_KEY` as its bearer token.
  - `todoist` runs Todoist's `@todoist/mcp`. It reads `TODOIST_API_KEY`, not `TODOIST_API_TOKEN`, so store the token again under the new name.
  - `excel` runs `excel-mcp-server` from PyPI with `uvx`. It can open any Excel file you can, unless `EXCEL_FILES_PATH` names the folders it may use, separated by `:` (on Windows `;`).
  - **`okta` is removed.** The package it ran is not published by Okta. If you used it, revoke the `OKTA_API_TOKEN` you gave it. Okta's own server, `okta-mcp-server` on PyPI, needs a client id and either a key pair or a browser sign-in, which a catalog entry cannot declare. You can add it to your own `.mcp.json` as `uvx okta-mcp-server`, with the `env` values from https://github.com/okta/okta-mcp-server. If `gateway.provision` had set it up, the log says at each start that the catalog no longer has it.
  - `SENTRY_HOST` and `EXCEL_FILES_PATH` reach the catalog's server when they are set under `server_env:` in `~/.pmcp/manifest.yaml`, for example `server_env: {sentry: {SENTRY_HOST: sentry.example.com}}`, in the `env` of the server's entry in your MCP config, or exported in the environment pmcp is started from. pmcp does not pass them on from its secret store, `~/.env` or a project's `.env` files. A name in the secret store is held back even when it is also exported.
  - A `packages.denylist` that names one of the old packages no longer matches; name the new one. `linear` no longer runs a package, so deny the server instead.
- **`wordpress` is removed from the server catalog.** The community package it ran, `wordpress-mcp-server`, does not read `WORDPRESS_SITE_URL`, `WORDPRESS_USERNAME` or `WORDPRESS_PASSWORD`, so it never worked on your site. Posts that were sent through it did not go there: treat them as disclosed. For your own site, add WordPress's MCP Adapter plugin and an entry of your own ([steps](MIGRATING.md#the-wordpress-catalog-entry-is-removed)).
- `gateway.update_server` works for a server started as `npx -p <package> <command>`, such as `todoist`. It used to leave out `-p` and the command, so npx could not tell what to run.
- A server in your MCP config that runs the catalog's `npx -p <package> <command>` with a version pin is now recognised as the catalog's server, so a missing key is reported as `missing_auth` before it starts.
- A test now fails when the catalog names an `npx` or `uvx` package that is not in a reviewed list, `tests/fixtures/reviewed_manifest_packages.yaml`.
- The setup hint for the `pangram` server no longer suggests a command that leaves the API key in your shell history and process list. It names the form that prompts for the key (see Consiliency/pmcp#357).

## [4.0.1] - 2026-12-08

### Fixed

- pmcp starts on Python 3.14 again. 4.0.0 imported `Traversable` from `importlib.abc`, which Python 3.12 deprecated and 3.14 removed, so the gateway exited at startup with `cannot import name 'Traversable' from 'importlib.abc'`. It now imports it from `importlib.resources.abc` on 3.11 and later. A new test imports every pmcp module in a fresh interpreter with pmcp's own deprecation warnings treated as errors, so CI on 3.12 catches the next removal of this kind.
- First-party Skills operators: the manifest version follows the package, so re-pin `PMCP_SKILLS_FIRST_PARTY_SHA256` to the 4.0.1 value that `python -m pmcp.skills.upstream` prints.

## [4.0.0] - 2026-12-06

### Upgrade notes
Things 3.1.0 accepted that 4.0.0 refuses, and defaults or output that changed. This is a major release because of them: a resource-server gateway can refuse to start, or refuse tokens it used to accept, until you change one setting (first two items below).
Each is described in full in the entry named at the end of the line.
[docs/migrating-3.x-to-4.0.md](docs/migrating-3.x-to-4.0.md) (formerly MIGRATING.md) covers each one: how to tell whether you are affected, what
to do, how to verify it, and how to roll back to 3.1.0.

- **Resource-server mode publishes authorization metadata and checks it at startup.**
  With `--auth-mode resource-server`, an `--oauth-audience` that is not an absolute
  http(s) URL (for example `api://pmcp`) now refuses to start until you set
  `--protected-resource-metadata-url`. When metadata is published, which a public https
  audience does by default, an `--oauth-issuer` that is not an absolute http(s) URL refuses to
  start. Embedders: `create_http_app(authorization_server_metadata_url=...)` no longer
  fills `authorization_servers`; pass `authorization_server_issuers`. *Changed:
  Authorization discovery*
- **Resource-server tokens must carry the principal claim.** Under the default
  `--principal-claim sub`, a token without a non-blank string `sub` gets `401` where 3.1.0
  accepted it. Set `--principal-claim` (or `PMCP_PRINCIPAL_CLAIM`) to a per-user claim
  your Authorization Server issues. A session now belongs to one principal. In
  `request.scope["pmcp.auth"]`, `subject` is replaced by `principal_claim`, and
  `audience` is the configured audience string, not a list. *Changed: Resource-server
  sessions*
- **Downstream servers must use a supported protocol version and return supported results.**
  A server that negotiates a version other than `2025-11-25`, `2025-06-18`,
  `2025-03-26` or `2024-11-05` no longer connects (`UnsupportedProtocolVersion`), and a
  result of an unsupported type fails with `UnsupportedResult`. *Changed: Downstream
  initialization; Tool, resource and prompt responses*
- **Resource reads are routed by origin and bounded.** A bare URI that two servers list is
  refused with `ambiguous_uri` instead of being answered by the first; read the qualified
  `pmcp://resource/...` URI `resources/list` gives. Resource text is cut at
  `limits.max_output_bytes` (50000 bytes by default), and a response over 64 items,
  8 MiB of base64 or 6 MiB of decoded bytes is refused with `blob_limit`. The refusal
  texts changed. *See the resource entries under Changed.*
- **HTTP `--request-timeout` no longer ends a started request.** It bounds the body read
  and the wait for a request to start. A started request now runs up to the larger of
  `PMCP_REQUEST_CEILING_MS` (600000 ms by default) and `--request-timeout`, and the cap
  answers JSON-RPC `-32001`. Lower `PMCP_REQUEST_CEILING_MS` for a tighter bound.
  *See the `--request-timeout` entry under Changed and the `tools/call` over HTTP entry under Fixed.*
- **The `servers` policy also covers prompts and resources, and `pmcp:` URIs are reserved.**
  A server the `servers` lists deny no longer has its prompts listed or
  served, nor its resources. A `resources/read` URI in the `pmcp:` scheme other than the
  gateway's own is refused with `invalid_uri`. *Changed: prompts/list, prompts/get,
  resources entries*
- **`pmcp doctor` refuses `--config` and `--policy` without `--probe`.** `pmcp -c FILE
  doctor` exits 2 where 3.1.0 ignored the flag, and `pmcp -c FILE doctor --resolve`
  exits 2 where 3.1.0 used the file. *Added: doctor --probe*
- **First-party Skills need the 4.0.0 manifest pin.** Only if you set
  `PMCP_SKILLS_FIRST_PARTY=1` (first-party Skills are new since 3.1.0): set
  `PMCP_SKILLS_FIRST_PARTY_SHA256` to the value `python -m pmcp.skills.upstream` prints,
  `3b4d82380a7eb733c707c21921ce564d95c5bfa208e0f86d69baba0dd9d91093` for 4.0.0. A pin from
  a pre-release build lists nothing and answers `approval_changed`. *Added: First-party
  Skills*

### Added

- Modern M3 fixture controls compare direct and gateway calls, concurrent modern HTTP, legacy HTTP and legacy stdio dispatch, four supported legacy revisions and catalog provenance on both SDK releases. The canonical adapter contract now incorporates the reviewed slice amendments; external pinned-endpoint qualification remains owner-only and pending.

- Modern downstream HTTP preflight now covers `gateway.invoke` and `prompts/get` targeting the opted-in peer, and all ordinary modern-era `resources/read` requests. First-party Skills and the gateway guidance resource retain their own handling before downstream preflight. Unexpected failures in preflight audit availability checks or refusal-record writes return the closed `unavailable` refusal. Cold-partition bare resource URIs now receive the same audited mirror checks without peer contact; hidden and nonexistent bare URIs are treated alike. Legacy and gateway-local resource targets also reject extraneous, malformed and over-budget mirrors before dispatch. It follows the SDK’s protocol-header era selection and HTTP admissibility checks, preserving legacy session and rejected transport behavior. It checks audit availability, route policy and tool schema exclusion before raw mirror budgets or header decoding. Resource/prompt mirror refusals require no peer contact. Hidden and excluded tools cannot be probed through header errors. Gateway tools declare no parameter mirrors, so any inbound `Mcp-Param-*` field is refused with fixed HTTP 400 / `-32020` diagnostics after the raw count/name/value/aggregate budget checks. Request-local catalog partitions are shared across preflight and dispatch and discarded when the request ends; preflight refusals write scoped audit records, and audit write failures withhold the original refusal. Non-canonical base64 is refused before SDK decoding so its header error is audited too; routing mirrors compare with the incoming body’s method, name and protocol version.

- Opted-in modern downstream tools can now mirror annotated arguments into `Mcp-Param-*` headers. Previously withheld as `schema_unsupported`, these tools are now listed and callable. Admission permits properties-only paths to string, boolean and integer leaves and excludes invalid, referenced, conditional, array, composition, unreferenced `$defs` or colliding annotations while retaining valid sibling tools. Headers use the resolved downstream name, exact primitive types and JavaScript-safe integers, with UTF-8/base64 sentinel encoding for unsafe ASCII and literal sentinels. Null or absent arguments omit the header. Wrong types and unsafe integers refuse before dispatch with JSON-RPC `-32020` (HTTP 400 only over HTTP), fixed `header_mismatch` diagnostics; generated headers remain subject to count, name, encoded-value and aggregate budgets. Schema admission checks every subschema keyword, including `contentSchema`, and applies the same checks to referenced data; percent-escaped reference fragments, non-root dialect declarations, legacy `id`/`extends` keywords and malformed subschema containers are refused. Non-object parents on annotated paths return `header_mismatch` without counting the parent as a mirror value. Raw header budgets precede encoding and type refusals, and unpaired surrogates in routing names refuse with fixed `header_mismatch` diagnostics.

- Modern downstream resource and prompt refusals now write the scoped invocation audit before returning their wire error, on both HTTP and stdio. Beyond the standard session, sequence and policy fields, records retain only the operation digest, fixed error-class digest and terminal status; resource URIs, prompt names, arguments and peer error data are omitted. A failed audit write returns `-31004` / `unavailable` instead of exposing the original refusal. Scoped-audit policy eligibility is unchanged.

- The modern downstream adapter, first slice (v14 MODERN M1). When one operator definition is effective, PMCP discovers the peer with `server/discover`, lists its allowed routes and dispatches `tools/call`, `resources/read` and `prompts/get` to it through `gateway.invoke` and the resource and prompt handlers. Each request uses its own HTTP client with redirects, cookies, sessions, resume and retry all off. Responses, schemas, catalogs and generated headers are bounded. Results must be explicit `complete` results, and Files metadata is dropped before anything else reads them. Refusals answer the JSON-RPC error `-31004` with the fixed message `Adapter request refused` and only `data.reason`, one fixed reason and no peer text (see Changed). The definition is now applied at startup too, so removing the opt-in before the first refresh disables the peer. This works over stdio and, with per-caller partitions, over HTTP (see Changed). Startup and each accepted `gateway.refresh` now contact the peer and wait up to 30 seconds in all for its discovery and listings; on failure the gateway starts (or the refresh returns) without it, and while the peer is down every accepted refresh returns `ok: false` with the fixed "not applied" error and contacts it again. Requests send `Accept-Encoding: identity` and take no proxy or `.netrc` from the environment. An upstream `subscriptions/listen` is PMCP's own catalog stream: it never reaches the peer or allocates an adapter request.

- Operator configuration for one modern downstream peer (v14 MODERN M2, configuration only). A `modern` block on one streamable HTTP entry in a user-scope or `-c` config names its exact, canonically spelled `origin`, the `2026-07-28` `revision`, a `route_allowlist` and an optional `credential_ref`, which is an environment variable name. The loader builds an immutable `ModernPeerConfig`. Every operator `modern` key counts as a claim, including `null` and keys on entries that fail to load. A second claim refuses all of them, even when shadowing or filtering drops one. An operator config file that cannot be read or parsed, repeats an object key, or fails validation leaves no modern peer enabled. Invalid blocks, project files, manifests, peers and tool arguments cannot enable it. A project entry of the same name removes the opt-in. An accepted `gateway.refresh` delivers each change, serialized so an older configuration read never overrides a newer one, to the client manager's `on_modern_config_changed(previous, current)`, and removal or shadowing delivers `None`. `pmcp config status` lists `modern_peer` or `modern_peer_refused` only when a block is present. Defaults are unchanged: no modern peer, no new declaration and no new state.

- `pmcp doctor --probe SERVER` emits a fixed JSON protocol report after the same configuration, project trust, self-reference and server-policy checks as `status --probe`. Only the selected eligible server is probed, with resolved credentials and independent disposable discovery/initialize connections within the existing `--timeout` budget (default 3 seconds). Refusals and wire failures are value-free report reasons; successful wire observations are preserved. Plain doctor keeps its existing health checks and does not probe downstream servers. Both probe commands honor operator-exported `PMCP_POLICY` (invalid explicit policies exit 1), and Ctrl-C exits 130 without a completed report. Local manifest credential requirements are checked before spawning; eligible credential refusals retain the selected transport. Package-runner probes log a redacted WARNING argv before each spawn. Plain doctor rejects `--config`/`--policy` without `--probe`.

- First-party Skills, off by default (`specs/mcp-skills.md`, S0). With `PMCP_SKILLS_FIRST_PARTY=1` and `PMCP_SKILLS_FIRST_PARTY_SHA256=<pin>` exported in the gateway's own environment, the modern streamable HTTP route at `2026-07-28` declares `io.modelcontextprotocol/skills`, serves `skills/list` and `skills/get`, and serves the packaged `gateway-health` skill's files under `skill://pmcp/...` through `resources/read`, each verified byte-for-byte against the pinned manifest. Legacy HTTP sessions and stdio get `unqualified_route` refusals and no declaration. The pin is the SHA-256 of the installed `pmcp/skills/builtin/manifest.json` (`python -m pmcp.skills.upstream` prints it); a pin or version mismatch lists nothing and answers `approval_changed`, so each upgrade needs the operator to review the content and update the pin. While the switch is on, a downstream server named `pmcp` in any letter case is refused, and downstream resources imitating the `skill://pmcp` authority are hidden. Nothing changes when the switch is unset, and project files cannot set it. Host support is not qualified by this release. The scoped-advisor audit gains a metadata-only `audit.skills_decision` event. Release note for maintainers: bumping the package version requires updating `version` in `src/pmcp/skills/builtin/manifest.json` (its test fails otherwise).
- Server-qualified resource URIs: `pmcp://resource/<server>/<uri>`, where each segment is the unpadded base64url encoding of the UTF-8 text. `resources/list` gives this form for a URI that more than one downstream server lists and for any downstream URI in the gateway's own `pmcp:` scheme; every other URI is listed unchanged. `resources/read` accepts the form for any known server, including a resource that server does not list, provided the server policy and the resource policy both allow it and the server is already online. With the default policy (empty allow and deny lists) this means a qualified URI can read any URI at any known online server: a resource being absent from `resources/list` is not what protects it. Deny the server in `servers`, or allowlist exact `server::uri` IDs in `resources`, to restrict reads. Each returned content item carries the URI `resources/list` gives for the server that actually served it; a server cannot make its content appear to come from another one.
- `resources/read` now returns binary (`blob`) contents. They were dropped before. A blob is forwarded byte-identical or the whole response is refused; it is never truncated or rewritten. `resources/list` now also carries each resource's `title`, declared `size`, `icons`, `annotations` and `_meta`, and returned content items carry their `_meta`, as structured metadata that is never written into text.
- `pmcp.client.probe.probe_server()` runs a bounded, single-server wire probe: independent disposable discovery and legacy-initialize exchanges within one deadline, returning a fixed report (server, transport, observed modern and legacy versions, per-era status and a fixed reason) with no URLs, headers or peer text. It does not touch the running gateway's connections.

### Changed

- `doctor --probe` now refuses entries with a rejected modern opt-in before legacy header or credential resolution and before any peer contact or child start. It no longer falls back to the legacy probe for modern stdio or other refused modern definitions; ordinary legacy entries retain their existing probe. A refused opt-in still leaves gateway serving on the entry’s ordinary legacy route, without modern contact.

- Modern doctor probes ignore ordinary configured headers entirely, including their project-file placeholders; those unused headers can no longer decide whether the peer is contacted. The probe rechecks operator-source provenance and refused definitions before credential lookup. Both modern gateway dispatch and doctor now refuse reference-shaped credential values (including case/whitespace variants of `op://`) instead of sending an unresolved reference as a Bearer token. These bindings accept literal operator credentials only; they do not resolve secret references.

- `pmcp doctor --probe` now observes an effective operator-opted-in modern HTTP peer through the bounded modern adapter, using installed `pmcp` identity and only its operator credential. It performs one discovery request, leaves legacy support unknown, and never falls back to initialization, follows redirects, reuses cookies or session IDs, or sends a session DELETE. Redirect/unsupported discovery reports `unsupported`, malformed or over-budget discovery reports `malformed`, and deadline expiry reports `timeout`; reports retain their existing fixed, value-free shape. Cancellation returns without force-cancelling bounded cleanup, whose owner remains retained until exit. At most 32 modern probes, including cleanup, may be unfinished in one process. Other entries keep the existing independent-era probe. This is diagnostic support, not qualification of the external pilot.

- Modern tool requests now advertise a request-specific progress token. Matching progress extends only that call's inactivity deadline, bounded by the fixed request ceiling; unrelated progress cannot extend control or tool deadlines. Deadline cleanup retains transport ownership and pending admission until it finishes, discarding late replies. Cancelling the downstream operation with an upstream writer still available returns the closed `request_cancelled` refusal; caller cancellation of a call or catalog build (partition fetch, refresh or startup seed) signals its owned operation’s cancellation scope and returns immediately while the adapter retains cleanup custody for a bounded five seconds per close phase. The client closes once, forced disable starts no further shielded cleanup, and shutdown still drains its operations without legacy cancellation notifications or replay. A candidate abandoned by caller cancellation is withdrawn gracefully: its child finishes bounded cleanup in the background and remains visible as pending until it exits. A new config build is refused while retired owners drain, preventing abandoned generations from accumulating; refresh can retry afterward. Explicit opt-out or shutdown still force-cancels these retained owners. A child failure racing with caller cancellation is retrieved with value-free diagnostics.
- Modern peer errors and notifications now drop Files metadata before classification and record fixed drop counts, as complete results already do. Cached discovery capabilities and tool, resource and prompt listings redact registered secrets while charging the larger of their original and sanitized byte sizes to the cache bound. Excluded tool identities are cached as HMAC-SHA256 digests under a random per-manager key that is omitted from representations and never persisted, with any storage growth charged too, so unsupported tool names cannot retain registered secrets.
- Modern downstream peer: HTTP-serving gateways now use the opted-in peer (v14 MODERN M1c-2a). Each caller verified by a resource-server token gets its own catalog partition (token rotation keeps it; a token missing a required scope is refused by the transport before anything reaches the peer). A shared-secret request, and an unauthenticated request to a gateway bound to a literal loopback address (`127.0.0.0/8` or `::1`; a name such as `localhost` or `*.localhost`, a wildcard such as `0.0.0.0` or `::`, and an IPv4-mapped address do not count), each get a request-local partition that is fetched for that request only and never kept or reused. Every other request is unauthenticated for the modern peer: an allow-list, so a request with no recorded or an unknown authentication, or a resource-server request without a verified subject, is too. For it the peer is never contacted and the operator's credential never sent: `gateway.invoke` and `prompts/get` answer `-31004 unqualified_route`, `resources/read` answers as for an unknown resource (`-32603 Internal server error`), the listings and `gateway.catalog_search` leave the peer out, and a `gateway.refresh` it sends does not apply a pending modern-peer definition (the change waits for a refresh from an authenticated caller or the owner, and the peer in service stays). `gateway.list_pending` shows each caller only its own in-flight modern-peer requests (a request-local caller only its own request's; an unauthenticated caller none). The definition is validated against the peer when it is applied, as over stdio, but no owner partition is kept over HTTP. The transport records which authentication a request passed (`resource-server`, `shared-secret` or `none`) for this purpose. The previous behaviour (HTTP-serving gateways never contacting the peer, its tools answering `unqualified_route`) ends.
- `prompts/get` now applies the server-level policy (`servers` allow and deny lists) to every prompt, legacy servers included: a denied server's prompt answers `Prompt blocked by policy` (Consiliency/pmcp#545).
- A bare `resources/read` URI that two or more origins list, all of them hidden by policy, now answers `Unknown resource: <uri>` like a nonexistent URI instead of `Resource read refused: ambiguous_uri`, so an all-hidden collision is not distinguishable. A collision with any visible origin still answers `ambiguous_uri` (Consiliency/pmcp#545).
- Modern downstream peer (v14 MODERN M1c-2a): a malformed or non-canonical reserved `pmcp:` resource URI -- an uppercase `PMCP://RESOURCE/...` prefix with otherwise valid segments included -- is refused `invalid_uri` before the caller's modern partition is fetched, whichever server it names; `gateway.catalog_search` narrowed to another server (`filters.server`) no longer fetches the modern partition, so its `total_available` counts only what is cached for the peer; one caller holds at most 8 of the adapter's 32 in-flight requests (its catalog fetches included; past that a call is refused), so a caller cannot fill the shared pool, and every request without a verified caller (shared secret, unauthenticated loopback) shares one such share; and the gateway's capability summary -- the `initialize` instructions every caller receives -- is built from the shared catalog only, never from a modern partition (Consiliency/pmcp#545).
- `prompts/list` now applies the server-level policy (`servers` allow and deny lists) as `resources/list` does: the prompts of a denied server are no longer listed. This applies to every server, legacy ones included (Consiliency/pmcp#545).
- Modern downstream peer: a bare (unqualified) `resources/read` URI that belongs to one server, of a resource the policy hides, now answers (with the scoped audit available or not) exactly what a nonexistent URI answers (`Unknown resource: <uri>`); only the server-qualified form, which names the origin itself, answers `-31004` with `data.reason` `access_denied`. Before, the bare form answered `access_denied` too, which told a caller the resource existed. While the scoped-advisor audit is unavailable, a `gateway.invoke` call carrying an integral float where the schema asks for an integer (for example `timeout_ms: 5000.0`, which the argument gate and the call itself accept) is now recognised as a call to the opted-in entry like its integer form (Consiliency/pmcp#545).
- Modern downstream peer: its catalog is now kept per caller (v14 MODERN M1c-1b). The peer's tools, resources and prompts no longer enter the shared catalog; `gateway.catalog_search`, `gateway.describe`, `gateway.invoke`, `resources/list`, `resources/read`, `prompts/list` and `prompts/get` show them only from the calling principal's own partition, keyed by the verified issuer, claim name and original claim value, the effective definition, its revision and the policy in force. `gateway.catalog_search` now lists the peer's tools (it left them out before, as if the peer were offline). A partition is fetched on its caller's first access, after the route, binding, server and method policy allow the call (a refused call sends nothing to the peer), and used for that whole request; it is kept for later requests only while fresh, so a peer declaring `ttlMs` 0 is refetched by each request. Freshness runs from each listing page's receipt, the earliest page winning. A kept partition is refetched on access once stale (a new definition, revision or policy, a disconnect or refresh, or past its freshness); nothing polls, a fetch that saw the policy change is refetched, and a failed fetch serves nothing. One partition -- its descriptor, every listing, the excluded names and its own key -- is at most 4 MiB (a larger one is refused, never kept by evicting others), and the partitions kept are at most 4 MiB and 256 in total, least recently used first out; task custody is never evicted. The peer is contacted only after the scoped audit, route, binding and policy checks pass, and only for a target that may be the modern entry's: a legacy prompt, a server-qualified URI of another origin and the gateway's own guidance resource never reach it. Over stdio there is one caller, the process owner. A request with no verified caller (and any request without one on a binding other than stdio) gets a partition of its own that is never kept or shared. Host, Origin, forwarded or peer addresses, requestor context and `clientInfo` select nothing. Switching the modern peer on or off no longer publishes `tools/list_changed`, `resources/list_changed` or `prompts/list_changed` for its entries: the modern route claims no change propagation. HTTP-serving gateways use the peer per caller (see the M1c-2a entry above).
- Modern downstream peer, more refusals on the wire (v14 MODERN M1b part 2). A `resources/read` or `prompts/get` whose target is the opted-in entry's now takes the same stage order as `gateway.invoke` -- the scoped audit, then route (the upstream binding, and the definition's `route_allowlist` for that method, on all three routes), then policy (the `servers` lists and the resource's or prompt's own), then an installed peer -- and answers `-31004` with `data.reason` (`unavailable`, `unqualified_route` or `access_denied`); a tool's schema exclusion applies to that tool only, never to a resource or prompt of the same name. An adapter refusal or relayable peer error on these two routes was a `-32603` internal error; a resource or prompt the policy denies used to answer "Resource blocked by policy" or "Prompt blocked by policy" as an internal error (`-32603`), and a qualified read of the entry on an HTTP-serving gateway used to answer "Unknown resource". A `gateway.invoke` of the opted-in entry's tool while the required scoped-advisor audit is unavailable answers `-31004 unavailable` before dispatch, whatever the route or policy would say (it was a successful tool result reading "Scoped advisor audit channel failed"). An unexpected fault on the modern `gateway.invoke` route, before or after dispatch (output processing included), answers the value-free JSON-RPC internal error (`-32603`, `Internal error`, no data) instead of an `ok: false` tool result carrying the fault's description. While the audit is unavailable, a `gateway.invoke` call gets the modern `unavailable` answer only if it passes every check the allowed path requires before dispatch (the `gateway_tools` policy, the argument gate, the strict invoke model and, under the scoped-advisor audit, the run correlation) and names the opted-in entry; any other call is answered as a legacy call is, so the answer discloses neither that policy nor which entry is modern. A `TimeoutError` or `ConnectionError` outside the adapter on the modern route is a fault too (`-32603`), not an `E303`/`E201` tool result. Legacy servers, resources and prompts are unchanged.
- Modern downstream peer refusals now reach `gateway.invoke` callers as JSON-RPC errors (v14 MODERN M1b). An adapter refusal answers `-31004` with the fixed message `Adapter request refused` and only `data.reason`; before, it was a successful tool result with `ok: false` and an `E302` error carrying the same fixed text. A valid downstream JSON-RPC error answers with its own code and the fixed message `Downstream request failed` (it was `E302`). A tool excluded at schema ingestion answers `schema_unsupported` (was `E302`). An unauthenticated HTTP request outside the loopback mode is refused `unqualified_route` (see the M1c-2a entry). A modern-peer tool the policy denies or hides answers `access_denied` (was `E402`). Refusals before dispatch follow one order -- route (`unqualified_route`), then policy (`access_denied`), then an installed peer (`unavailable`, also when the peer was down when its definition was applied; it was `E301 Tool not found`), then schema exclusion (`schema_unsupported`) -- so no later check reveals what an earlier one hides. A downstream error code is relayed only if it is a signed 32-bit integer outside the codes PMCP and the protocol reserve (`-31001`..`-31004`, `-32020`..`-32022`, `-32700`, `-32600`..`-32603`); any other answers `malformed_peer`. If the scoped-advisor audit record of a refusal cannot be written, the answer is withheld as `unavailable`; a policy refusal is recorded `denied`. In-process callers of `GatewayTools.invoke` get `AdapterRefused` or `ModernPeerError` raised instead of an output. Legacy tools are unchanged.
- The modern downstream peer honours the server-level policy (`servers` allow/deny lists) like a legacy server: a denied entry's definition is not applied (refresh reports the fixed "not applied" error), and a call to a server denied after install is refused before dispatch on every route (`gateway.invoke`, `resources/read` and `prompts/get` answer `access_denied`).
- HTTP transport: a `POST /mcp` that carries exactly one `MCP-Protocol-Version` field whose raw value is `2026-07-28`, and declares a `Content-Length` over the body cap, now gets the value-free `413 Payload Too Large` before authentication (it was `401` when unauthenticated). The marker selects only this refusal and grants nothing: at or under the cap, without the marker, with two of them or with any other value, authentication still comes first. The length is compared as plain decimal digits with leading zeros ignored; when a `Transfer-Encoding` header is present the length is not used and authentication comes first, and a chunked body is still counted after authentication. The 413 is sent with `Connection: close` and reads no body byte. The existing SDK `-32020` header-mismatch wording and shape are unchanged; the modern route's mirror refusals are described in the preflight and `Mcp-Param-*` entries under Added.
- With a modern peer opted in, its server entry no longer connects over the legacy initialize route; it is reached only through the modern adapter. A `credential_ref` naming `PMCP_AUTH_TOKEN`, or naming a variable that is unset (project `.env` files are not read for it), is now refused when applied: the refresh reports the fixed "not applied" error, the previous peer is disabled too, and the next accepted refresh tries again even with an unchanged config. A client manager without `on_modern_config_changed` now fails the delivery the same way instead of silently advancing the delivered value. The opted-in entry stays off the legacy route even when its definition could not be applied, at startup included.
- `pmcp config status` now reads the global `-c/--config` file, as the gateway does. It previously ignored it.
- `status` now preserves global `--config` and `--policy` flags supplied before the subcommand; its subcommand defaults previously discarded them. Doctor accepts these flags before or after the subcommand as well.
- Authorization discovery (resource-server mode). Normal resource-server startup publishes protected-resource metadata when explicitly configured or derivable under the public-URL rule. Non-public derived URLs keep startup behavior with one warning and no metadata advertisement; explicit invalid URLs fail startup. `authorization_servers` now contains the validating issuer identity, not its metadata-document URL. The deprecated `authorization_server_metadata_url` parameter remains a document hint. Advertisement and validation issuer sets must agree exactly at startup, including trailing slash. New settings, both default unset: `--protected-resource-metadata-url` / `PMCP_PROTECTED_RESOURCE_METADATA_URL` (unset: derived in resource-server mode as `scheme://authority/.well-known/oauth-protected-resource<audience path>` from `--oauth-audience`, query and fragment dropped, never from request headers) and `--authorization-server-issuer` (repeatable) / `PMCP_AUTHORIZATION_SERVER_ISSUERS` (a JSON array of strings) / `create_http_app(authorization_server_issuers=...)` (unset: the `--oauth-issuer` in resource-server mode, nothing otherwise); both are read only from the gateway's own environment. Previously the CLI published no metadata at all, so a resource-server gateway's `401` named only `resource="<audience>"`; it now names `resource_metadata` and serves that route at the URL's literal path. Migration: (1) a resource-server audience that is not an absolute http(s) URL (for example `api://pmcp`) now refuses to start without an explicit `--protected-resource-metadata-url`; (2) when protected-resource metadata is published, a resource-server issuer, or an advertised issuer, that is not an absolute http(s) URL without whitespace, user information, query or fragment now refuses to start (without published metadata, the issuer URL syntax and agreement checks are skipped; over the HTTP transport `PMCP_AUTHORIZATION_SERVER_ISSUERS`, when set, must still be a JSON array of strings); (3) when protected-resource metadata is published, an advertised issuer set that differs from the validating issuer, even only by a trailing slash, refuses to start; (4) an explicit metadata URL from the new flag or variable (an empty value included) that is not an accepted auth URL refuses to start in every auth mode, as does one that is not printable ASCII, contains a quote, backslash or whitespace, or whose path is empty, contains `%`, an empty segment (`//`) or a `.`/`..` segment (`%2e` forms included), or is a gateway route (`/mcp`, `/health`, `/metrics`, with or without a trailing slash); a derived URL with any of these, or derived from a URL audience with a whitespace or other non-printable character (a tab, CR or LF included), is not advertised, with the same warning as a non-public one; the URL advertised is the one checked, as stored (a trailing newline or leading space removed); (5) embedders that passed `authorization_server_metadata_url` to get `authorization_servers` must pass `authorization_server_issuers` (outside resource-server mode) -- the parameter now only logs a fixed deprecation warning, and PMCP does not guess an issuer from it or fetch it. The missing-token `401` now carries `scope` with the configured required scopes, like the insufficient-scope `403`, and `scopes_supported` defaults to the required scopes; neither advertises `offline_access`, which a token must still carry when it is required. Shared-secret and `none` modes derive nothing. As a downstream client, PMCP's `protected_resource_metadata_urls` now returns the path-scoped URL first and the root URL second, once for an endpoint with no path; a `;params` suffix stays in the path-scoped URL, and an endpoint path with a dot segment gets only the root URL, where a backslash, `%2f` or `%5c` counts as `/` and `%3b` as `;`, any case. The issuer list variable is read only for the HTTP transport.
- Tool discovery now reports inference provenance and whether the effective operator server definition trusts its hints. `gateway.describe` also returns `risk_hint`, matching search, and can return an offline cached summary without an argument schema. Risk hints describe discovery, not authorization; inferred LOW remains unverified by default. Strict filtering is opt-in: export `PMCP_STRICT_TOOL_HINTS=1` to floor untrusted LOW to MEDIUM, or unset it/export `0` to retain the default behavior. Only operator-exported `0`/`1` values are accepted; PMCP-loaded stores and dotenv cannot enable it. An explicit `trust_tool_hints: true` in a user/custom server definition restores LOW under strict mode; project, manifest and provisioned definitions cannot grant trust, including project overrides of a trusted user entry. Refresh after changing a definition. Old caches remain readable with unknown provenance; cache files never grant operator trust. Existing authorization policies are unchanged.
- Resource-server sessions are bound to the verified issuer and selected principal claim. Tokens without a usable selected claim are refused. `--principal-claim` (default `sub`) selects one claim for all tokens. Rotation preserving identity works; authorization is checked on every request. This is session binding, not tenant isolation or shared-service deployment policy. Over HTTP in `resource-server` mode, a request carrying another principal's valid token for an open session now gets exactly the `404 Session not found` an unknown session gets, where it used to be served; a new token for the same issuer and principal value keeps using the session, and every request's token and required scopes are still checked. The principal is one top-level claim, read literally and for every token (no fallback to another claim, no dotted path), and its value is used exactly as the token carries it. New setting `--principal-claim` / `PMCP_PRINCIPAL_CLAIM`, read only from the gateway's own environment, never from a project file; PMCP refuses to start if it is blank, has surrounding whitespace or a non-printable character, or names a claim that is the same for every user (`iss`, `aud`, `azp`, `client_id`, `scope`, `scp`, `iat`, `nbf`, `exp`, `jti`, `typ`). Migration: a token whose selected claim is absent, not a string, or empty or only whitespace -- by default a token with no `sub`, or an empty one -- now gets `401` with `error="invalid_token"` where it used to be accepted. If your Authorization Server issues tokens without `sub` (some client-credentials flows), set `--principal-claim` to a claim it does issue that identifies each caller, such as `oid`. Do not choose a client or application identifier (for example `appid`, `azp` or `client_id`): it is the same for every user of one application, so every user of that application would be one principal and could drive the others' sessions, which is unsafe for user-delegated tokens (`client_id` and `azp` are refused at startup). Shared-secret mode keeps one identity for every holder of the secret, and `none` mode binds nothing, as before. Library callers of `create_http_app` get the new `principal_claim` keyword; `ResourceServerTokenClaims.issuer` is now the configured issuer the token was verified against; a non-string `resource_server_issuer` now refuses to create the app; and the request's `scope["pmcp.auth"]` no longer carries `subject` (it carries `principal_claim`, the configured claim name, instead), and its `audience` is now the configured audience, one string, rather than the list of the token's `aud` values. Security impact of the previous unbound behaviour is unverified.
- Downstream initialization now sends the installed `pmcp` package identity and refuses every selected version string outside `2025-11-25`, `2025-06-18`, `2025-03-26`, and `2024-11-05` with `UnsupportedProtocolVersion`. Previously all strings were accepted, including older `2024-10-07`, malformed values, and future `2026-07-28`. Refusal occurs before initialized or discovery and is terminal even through `connect_server` with default retries. The public method retains its error-list contract, including protocol refusals. Missing/non-string selections retain requested-version fallback. Structured `-32022` never retries; legacy `-32602` selects one supported intersection, or uses the existing single `2024-11-05` fallback when supported-version data is unusable and the version-error message matches. Structured non-version errors never trigger a version fallback; unstructured legacy fallback remains available.
- Tool, resource and prompt responses now fail with fixed `UnsupportedResult` errors for unsupported interactive/upload/state-only, unknown or tagged task results, before success conversion. Unsupported operations are not replayed. The disabled Files metadata entry is removed entirely, including nested metadata in complete responses and legacy task get/list/result/cancel payloads. Unrelated metadata is preserved. Value-free guard audit events record refusals and dropped-key counts; supported legacy task tools remain available.
- Reading a resource URI that two or more downstream servers list is now refused with `Resource read refused: ambiguous_uri`; it used to be answered by whichever server came first. Read the qualified URI from `resources/list` instead. A URI only one server lists reads as before, under the same URI.
- Any `resources/read` URI in the `pmcp:` scheme (in any letter case) other than the gateway's own `pmcp://guidance/code-execution` and a canonical `pmcp://resource/...` URI is refused with `invalid_uri`. A downstream resource whose own URI is in that scheme is listed, and read, only in qualified form.
- `resources/list` omits, and `resources/read` refuses, the resources of a server the `servers` policy denies, even when the `resources` policy alone would allow them. Before, only the `resources` policy was applied. The gateway's own guidance resource is unaffected by the `servers` lists.
- A resource read for a server that is not online is refused with `Resource read refused: not_connected` (it was an error naming the server). A resource read never starts, provisions or reconnects a server.
- Resource text is now capped at the policy's `limits.max_output_bytes`, like tool output, with the same truncation marker; raise that limit if you serve larger text resources. Registered secret values are redacted from it as before. The patterns the policy's `redaction.patterns` lists (user policy or approved project policy) are now applied to resource text too, each match replaced as in tool output. The built-in rules of tool-output redaction (the default patterns used when `redaction.patterns` is empty, and the fixed credential rules) are not applied to resource text, because they rewrite ordinary prose and a resource read has no option to turn them off.
- `resources/read` responses have fixed limits: at most 64 content items, 8 MiB of base64 text and 6 MiB of decoded bytes (per blob and in total). A response over a limit is refused with `blob_limit`. A blob that is not canonical padded standard base64 is refused with `invalid_blob`. The secret scan of a blob has fixed limits as well: 64 MiB of scan work per response, 4096 registered secret forms and 1 MiB of them (the largest response the size limits admit costs 15 MiB of scan work, so the work limit is a backstop). All six are constants, not settings. A transport limit applies first, and fails as a transport error rather than one of these refusals: a remote server's response over `PMCP_MAX_SSE_EVENT_SIZE_BYTES` (1 MiB by default, so raise it to read larger blobs from a remote server), or a stdio response line over `PMCP_STDIO_READ_LIMIT` (10 MiB by default).
- The policy refusal for a resource is now the fixed text `Resource blocked by policy`, without the URI. `Resource read refused: <reason>` never carries a URI either. `Unknown resource: <uri>` still repeats the URI the caller sent.
- `resources` allow and deny patterns match the `server::uri` text exactly as a read spells the URI; URIs are not normalized. Now that a qualified URI can name an unlisted resource, a denylist entry for one spelling does not stop another spelling the server treats as the same resource (`file:///./x`, `file:////x`, a percent-encoded character), and a `*` in an allowlist entry also matches `..` segments. Deny the server, or allowlist exact IDs without a wildcard, where that matters.
- This change covers `resources/list` and `resources/read` only. Resource directory methods are not provided, and text content is not delivered byte-exact (the handling Skills files need): only a blob is guaranteed byte-identical.
- On the HTTP transport `--request-timeout` / `PMCP_REQUEST_TIMEOUT` (default 60 seconds) is now a control timeout: it bounds reading the request body and then, timed from the end of that read, the wait for a request to start being served (a gateway handler is running for it, or the first response byte has been sent), and answers `504` when that wait runs out. It no longer ends a request that has started. A started request other than `subscriptions/listen` has an absolute cap instead: the larger of `PMCP_REQUEST_CEILING_MS` (milliseconds, default 600000) and `--request-timeout` (seconds), so raising `--request-timeout` never shortens a request. `PMCP_REQUEST_CEILING_MS` therefore now also bounds gateway-local tools and non-tool requests over HTTP, where it used to bound downstream tool calls only; a deployment whose HTTP requests never ran past `--request-timeout` sees no difference except that they may now run longer. No new setting is required. `subscriptions/listen` streams keep having no absolute cap, and stdio is unchanged (see Consiliency/pmcp#491).
- A request can now hold its HTTP connection for longer than `--request-timeout`. With the defaults the bound is 60 seconds for the body read and then 615 seconds: the 600-second cap, 5 seconds before the handler is cancelled, 5 more before the gateway closes the connection, and at most 5 more waiting for work that ignores its cancellation. Two cases that used to end at 60 seconds are held that long: a request whose answer never reaches it (for example one whose JSON-RPC id a later request on the same session reuses while it is in flight) and a client that stops reading its response. A request at 2025-11-25 or earlier that is answered over SSE counts as started as soon as its body is read, so the control timeout does not end it. Lower `PMCP_REQUEST_CEILING_MS` if you need a tighter bound; the cap is never lower than `--request-timeout` (see `SECURITY.md`).
- An unusable `PMCP_REQUEST_CEILING_MS` value is now reported in the log when it is first seen, not on every downstream call and every HTTP request.
- New setting `PMCP_MAX_SSE_EVENT_SIZE_BYTES`: the largest single SSE event pmcp accepts from a remote (HTTP) downstream server. `PMCP_MAX_SSE_EVENT_SIZE_BYTES` defaults to 1048576 bytes. Enforcement is caller-configurable only when the SDK streamable HTTP signature supports it; legacy HTTP+SSE and SDK 2.2 report unsupported enforcement. Oversized events fail, including blobs; increase this finite setting for larger valid events. Failed operations are not replayed. Migration: nothing to do if your remote servers' responses fit in 1 MiB, which is already the default of MCP SDK 2.3 and of `httpx2` 2.12; if a server legitimately sends larger events (a large tool result or image), set the variable to a larger positive integer in the gateway's environment. Raising it takes effect only where enforcement is `supported` (MCP SDK 2.3.0 or later); on MCP SDK 2.2, `httpx2`'s own default applies. The value must be plain decimal digits: an empty value, `0`, a negative number, `none` or `unlimited` now makes every remote server fail to connect, with a message that names the setting and not the value. A project file cannot set it. Each remote connection logs one `SSE event limit: transport=... mcp_sdk=... limit_bytes=... enforcement=supported|unsupported` line; `unsupported` (MCP SDK 2.2's streamable HTTP client, and the legacy HTTP+SSE client of every SDK version) means pmcp could not pass the limit to that transport and makes no claim either way: the SDK or `httpx2` may apply its own limit.
- With MCP SDK 2.3.0 or later, a remote server's SSE event over the limit now fails every request waiting on that server with an error that names the limit and the setting, closes the connection without scheduling an automatic reconnect, and lets the next request for the server open a new connection, whatever the server's config source. Before, the one request failed with `Connection closed` and the connection stayed up. The failed requests are not sent again, and an oversized event during connect fails the connect. Neither that failed connect nor a connect stopped by an unusable setting is retried, by the connect itself or by the automatic reconnect. Other downstream errors and disconnects are handled as before, including the automatic reconnect after an unexpected disconnect.

### Fixed

- First-party Skills `SKILL.md` frontmatter is now parsed once, on the shared scan worker instead of the event loop, within a 1 MiB budget and a 2 second deadline (including time queued for the worker). YAML integers wider than 1,024 bits are refused before conversion. Each limit refuses with `budget_exceeded`; valid content is served unchanged (Consiliency/pmcp#535).

- `pmcp doctor --probe` and `probe_server()` now stop reading a downstream server after 4 MiB in total per connection, over stdio and over SDK HTTP/SSE, and report `malformed`; compressed HTTP replies are refused before decoding. A timeout while waiting for a stdio reply is now reported as `timeout`, not as a lost reply (Consiliency/pmcp#542).

- The stdio wire probe now classifies a peer that exceeds the 16-request reply bound as `malformed` even when the peer stops reading and a reply write fails; previously that teardown order could report `unavailable` (Consiliency/pmcp#540).
- Two resources whose server name and URI spell the same `server::uri` ID (server `A::urn` with URI `urn:x`, and server `A` with URI `urn::urn:x`) no longer replace one another in the resource catalog. Both are listed, and a URI they share with another server is refused as `ambiguous_uri` instead of being read from whichever entry survived.
- A resource whose URI (or whose server's name) is not valid Unicode text, such as one holding a lone surrogate, is skipped when a server's resources are indexed, and a read naming or returning such a URI is refused with `invalid_uri`. It used to fail inside the encoder.
- `gateway.invoke` now accurately describes its downstream validation scope: PMCP checks required argument keys, without fully validating downstream argument or output schemas. Gateway-owned argument validation is unchanged. Regression tests pin local rejection of nonlocal `$ref` values during gateway schema derivation and zero network resolution when describing or invoking tools with downstream schema references. Gateway schema derivation now also refuses `$id`, `$anchor`, `$dynamicRef`, `$dynamicAnchor`, `$recursiveRef` and `$recursiveAnchor`, a non-string `$ref` and a `$ref` to a missing local definition, and the transport gate's validator uses an empty schema registry, so it can never retrieve a remote schema.
- A `tools/call` over HTTP is no longer cut at `--request-timeout` (60 seconds by default) with a truncated response stream and its downstream work left running. `gateway.invoke` now behaves over HTTP as it does over stdio: the call lasts as long as the downstream stays within `options.timeout_ms` of inactivity and `PMCP_REQUEST_CEILING_MS`, and reaching either returns the gateway's `E303` tool timeout. The HTTP cap fires 5 seconds after the configured value, so for a downstream call that began promptly that answer comes first; a call that began later in its request (after a slow lazy start, say) can reach the HTTP cap first. When the HTTP cap itself fires, the gateway cancels the handler, tells the downstream server to stop the call in flight (`notifications/cancelled`), and answers the request once with JSON-RPC error `-32001`, stating the limit that applied and naming both settings, on the stream that is still open; the connection is closed without a terminal error only if the work has still not stopped 5 seconds later, and work that ignores its cancellation is waited for at most 5 seconds more. From the moment the gateway closes or times out a request, nothing that request's work still sends is written to the connection, including what it sends while it is being cancelled. A 2026-07-28 request that sends nothing before its result is treated as started once its handler runs, so a long call there succeeds too. Requests at 2025-11-25 and earlier are otherwise handled as before, including a dropped connection not cancelling the call: such a call keeps its request's cap after the connection is gone, and a handler that would only begin once the cap has passed is not run (see Consiliency/pmcp#491).
- A lazy server start that several requests are waiting for is no longer cancelled when one of them is: a request that reached its HTTP cap, or whose client cancelled it, used to cancel the start for every other request waiting on that server, and on a 2025-11-25 session that ended every other request on the session too. The start now keeps running for the others and finishes even if every request waiting for it has ended; a start that a disconnect or shutdown cancels is reported to its waiters as a failed start (see Consiliency/pmcp#491).
- A lazy server start can no longer deadlock the gateway's server lifecycle. `gateway.connect_server`, a connect of several servers, and the automatic reconnect of a crashed server could wait forever for a lazy start of the same server that was itself waiting for them to finish, after which no server could be started, stopped or refreshed. The request that asked for the lazy start now succeeds if the other caller connected the server first. A lazy start that fails is also no longer reported to the next caller as that caller's own failure, a failed start can no longer mark a server that was connected meanwhile as failed, and a lazy start whose server was given a different config while it waited starts nothing and reports `config_changed` (see Consiliency/pmcp#491).
- A lazy server start that is waiting its turn no longer brings up a server that was taken away while it waited. When `gateway.disconnect_server`, or a `gateway.refresh` that found the server removed, denied by policy or missing its credential, ran first, the waiting start still started the server afterwards. That start is now cancelled, and the request that was waiting for it is told the server did not start; a server that is still configured for on-demand start is started by the next request for it, as before. An automatic reconnect that was waiting its turn when its server was disconnected is cancelled in the same way. A start that was already under way when `gateway.refresh` took its server away is stopped too, and a server that had just finished starting at that moment is taken down again: its process is killed and it is no longer listed, where it used to stay online (see Consiliency/pmcp#491).
- `ClientManager.refresh()` (the Python call; `gateway.refresh` does not go through it) that keeps a running server because its credential lookup failed now forgets the on-demand registration of every other server, as it already did when it kept none. Before, a server that refresh had dropped was started again by the next request for it, and a server it reconnected stayed registered for on-demand start while online (see Consiliency/pmcp#491).

### Security

- A binary resource is scanned for registered secret values (the 1Password service-account token and every value an `op://` reference resolved to) before it is forwarded: both its base64 text and its decoded bytes, for the UTF-8 encoding of each value and of its JSON-escaped forms. A match refuses the whole response with `secret_match`; a scan that cannot be completed, or that would exceed its work, form-count or pattern-size bound, refuses it with `scan_incomplete` or `scan_limit`. One unsafe blob refuses every item of the response. The scan runs off the event loop on one dedicated thread. A value that a server re-encodes or compresses inside a blob is not detected.
- The `_meta["io.modelcontextprotocol/files"]` entry is removed from every listed resource, every `resources/read` result and every returned content item, before anything is redacted, logged or forwarded. File-transfer targets and tokens in it never reach a client. Other `_meta` entries on a listed resource or a returned content item are forwarded exactly as given or withheld whole, never rewritten. The `_meta` of a `resources/read` result itself is not forwarded to a client; `ClientManager.read_resource()` (the Python call) returns it under the same rule. An entry is withheld when a registered secret value occurs in it, when it holds the Files key at any level, when it is nested too deep to check (more than 64 levels of nested objects or arrays, the entry's own value being the first), or when it is not plain JSON data (a `NaN` or an infinity included).
- In every downstream result and resource listing, a `_meta` entry whose nesting passes 200 levels counted from the top of the result or listing, or that holds a `_meta` mapping with the Files key at any level below it, is withheld whole. It is never forwarded with part of it removed. In a tool, resource-read, prompt or task result it is counted in `dropped_meta_count`; a resource listing records no guard event. This 200-level bound is the general one; the 64-level bound on a resource `_meta` entry (previous item) is applied after it and is always reached first, so for a listed resource, a `resources/read` result and a returned content item the 64-level bound decides, and an entry withheld by it alone is not counted. The Files key directly in a `_meta` mapping is removed on its own, and that mapping's other entries are kept. A `resources/read` result passes the result guard before it is admitted: an unsupported read result is refused with `UnsupportedResult` before any blob is decoded, scanned or redacted, and a read that had metadata removed records the same value-free guard audit event as a tool or prompt result.
- The locked `semver` is 3.2.0, past GHSA-3qgw-g8j9-rcg4 (slow regular expression in `bump_build()`). pmcp does not call that function, and the declared range (`semver>=3,<4`) is unchanged. semver 3.2.0 refuses version strings over 255 characters; 3.1.3 refuses them over 50, which would reject some npm snapshot versions, so it is not used.

## [3.1.0] - 2026-11-30

### Added

- A user-store credential may be a 1Password secret reference (`op://vault/item/field`). pmcp resolves it for each spawn of the server that uses it -- start, restart, reconnect, `gateway.refresh`, install-and-run, `install_server`, `verify_installation` and the update probe -- with its own `op read --no-newline --no-color --cache=false` process authenticated by a 1Password service account whose token is read from `$CREDENTIALS_DIRECTORY`, `~/.config/credstore` or `~/.config/pmcp` (never the environment), and gives the value only to that child. Resolution runs before teardown and outside the lifecycle lock; a failed lookup leaves a running instance up. Only trusted sources resolve (the user store; a server's own `env` when your own config sets `resolve_secret_refs: true`); a reference from the environment, `~/.env`, a project file, a tenant store or a remote header is refused with `credential_unavailable` and a typed reason. Every resolved value and the token are redacted exactly from tool output, resources, prompts, errors, diagnostics, catalog text and logs, before truncation. `/health` and `gateway.health` report the `secret_refs` capability and token state; `pmcp secrets set NAME op://...` writes a reference only once the serving gateway reports it. `OP_SERVICE_ACCOUNT_TOKEN`, the other `OP_*` control variables and `CREDENTIALS_DIRECTORY` are never loaded from files or inherited by children, whether or not you use references; a server that needs one must name it in its own `env`. The new top-level `op_path` key in your own config selects the `op` executable. Existing `op://` values in a server's own `env` are passed through unchanged. See the README and [docs/migrating-2.x-to-3.0.md](docs/migrating-2.x-to-3.0.md) (see Consiliency/pmcp#487).

- `pmcp secrets migrate-op --map NAME=op://... (--check | --backup)` replaces plain values in the user store with 1Password references, all or none. It refuses, changing nothing, unless the running gateway reports `secret_refs` and the command finds the token; resolves every reference and compares it, in constant time, with the current value first; and refuses on any failed lookup, and on any mismatch not named by `--accept-mismatch`. It also refuses names the gateway answers from its environment or `~/.env`, names remote server headers use -- by the running gateway's own report (`remote_header_names` in the `secret_refs` report, names only, per request, only while names are visible) and by the configs it reads itself -- names another entry expands, `OP_*` and other never-loaded names, unsupported references, duplicate, absent or already migrated names, project scope and Windows. `--backup` copies the store to a new 0600 file first; only the replaced values' bytes change and the replacement is atomic. Output is value-free and the command exits 1 on a refusal (see Consiliency/pmcp#487).

- `pmcp doctor` lists each server's credential source and class and the serving gateway's `secret_refs` capability and token state, reports references refused in remote headers with their typed reason instead of as missing, and notes an own-env `op://` value pmcp could not resolve if the server opted in. `pmcp doctor --resolve` looks up each reference from the command, at most two at a time, with typed value-free results; without it no `op` process is started (see Consiliency/pmcp#487).

- New auth state and audit event `credential_rejected`: the provider answered its documented authentication failure for the credential a server was started with. It comes only from an `auth_check` in pmcp's shipped manifest; no server output or error text sets it. Bright Data ships one: after its server is spawned, pmcp makes one background `GET https://api.brightdata.com/zone/get_active_zones` with exactly the key that child was given (plain or resolved from `op://`) in a header. 401 sets the state, 200 clears it, and every other status, timeout or network failure changes nothing. The request follows no redirect, uses no proxy, verifies TLS against a fixed CA bundle (`certifi`, now a direct dependency, at least 2026.10.19 to exclude PYSEC-2026-4320) whatever the environment says, and is limited to 5 seconds and 4 KiB; it neither delays nor fails the connect and is cancelled when the server is disconnected. A restart with a new value clears the state, and a late answer for an earlier spawn never counts; it also ends when the credential is gone from every layer and no instance runs (then `missing_auth`), when a remote server connects under the name, and when its config entry is removed at `gateway.refresh`. `gateway.health`, `gateway.config_status`, `gateway.connect_server`, `gateway.restart_server`, `gateway.provision` and a failed `gateway.invoke` report it when it ranks above the state they computed themselves (`policy_denied`, `credential_unavailable`, `credential_rejected`, `missing_auth`, `elicitation_required`, `insufficient_scope`, `unknown`). Without a recorded rejection their answers are unchanged. An `auth_check` in an overlay, a config file, a discovered server or a tool argument is refused (`auth_check_not_allowed_here`) (see Consiliency/pmcp#487).

### Fixed

- Concurrent pmcp writers of the user store no longer lose each other's updates: `pmcp secrets set`, `pmcp secrets sync`, `gateway.auth_connect` and `pmcp secrets migrate-op` hold one `flock` on `pmcp.env.lock`, beside the file that is rewritten (for a link, beside its target and named after it), across their whole read-modify-write. The wait is at most 10 seconds (without blocking the gateway's event loop), then a typed `store_locked` refusal that writes nothing. A lock file that is a link, hard-linked or another user's, and a filesystem without `flock`, are refused too. `gateway.auth_connect` checks again under the lock that it does not overwrite a stored reference. Editors that do not take the lock are not covered; the project store and Windows are unchanged (see Consiliency/pmcp#487).

- Redaction now withholds the credential in `Authorization: <scheme> …` (and `Proxy-Authorization`) when it is a single bare parameter under a credential name (`Digest response=…`, `AWS4-HMAC-SHA256 Signature=…` or `Credential=…`, `oauth_signature=…`, `oauth_token=…`), as a truncated header can leave it, and when known Digest, OAuth, AWS4 or HTTP Signatures parameters are joined by spaces instead of commas (`Digest username="bob" realm="r" response="…"`), on `sanitize_auth_diagnostic`, `PolicyManager.redact_secrets` and both `process_output` forms, including JSON-escaped text. A bare value that is a number, a date, a time, a URL or a single-case or Titlecase word is kept (`signature=mismatch`), a space-joined run stops at the first parameter with another name, and `authorization=none reason="no header"` is unchanged. Benign log fields that are now redacted: one bare credential-named field with a credential-shaped value (`authorization=ok signature=ab12cd34ef`), and known-name fields space-joined after a field that counts. See `docs/redaction-401-narrow.md` (Consiliency/pmcp#485).

- A credential lookup reads the current user store (`~/.config/pmcp/pmcp.env`) instead of the copy loaded at startup, so a key added, rotated or deleted there takes effect at the next restart or refresh of the server that uses it, or when a stopped one is connected, without restarting the gateway; a running server whose key is now gone from every layer is stopped by restart, connect and refresh and reports `missing_auth`. A lazy server's first start and the automatic reconnect after a crash still reuse the credential resolved at the gateway's start or its last refresh, and connect leaves an already-running server as it is: run `gateway.refresh` or `gateway.restart_server` after a rotation. A deleted key continues to the tenant store, the project files and the legacy key, exactly as after a restart; deleting one store entry is therefore not revocation if a lower layer or a legacy key holds the same credential. Values from the gateway's own environment (shell, systemd `EnvironmentFile=`, a launcher) and from `~/.env` still win and stay fixed until the gateway restarts; pmcp now records the origin of every name it puts into its environment. The availability check no longer reloads the user store into the environment. `gateway.auth_connect` no longer overwrites a value from the environment or `~/.env`; a user-scope write is rotated with the store, and a project-scope write keeps its in-process value (see Consiliency/pmcp#487).

- A user store that exists but cannot be read no longer makes pmcp start servers without their credential, or with a legacy key's. Each server whose lookup reaches the store gets the new auth state `credential_unavailable` (`credential_reason`: `store_unreadable`), reported by `gateway.connect_server`, `gateway.restart_server`, `gateway.provision`, `gateway.health` and `pmcp status` (whose `--probe` does not start it), and is not started; a credential written directly into a configured entry's own `env` is not affected; the failure is contained to that server's entry, so every other server loads, starts and refreshes (Consiliency/pmcp#342). `pmcp secrets check` reports such keys under `unavailable_keys` (see Consiliency/pmcp#487).

- `pmcp doctor` warns about a manifest runtime variable (such as `API_TOKEN`) set in the gateway's environment from outside pmcp that is not a user-store name, since every server pmcp starts inherits it; lists every `op://` value and `OP_*` key in a server's own `env`, and every `op://` credential, by server and source; and flags a credential held in more than one place, such as a legacy key next to its namespaced key. It prints names only, never values (see Consiliency/pmcp#487).

### Security

- Lock `opentelemetry-api` (pulled in by `mcp`) at 1.45.2 for GHSA-mf5v-w3w3-f6cg; the locked-dependency audit failed on 1.45.1.

## [3.0.3] - 2026-11-07

### Fixed

- Redaction now withholds secret values after secret-named keys when the text is JSON-encoded once or twice (`\"token\": \"…\"`), including when an earlier URL in the text ran into the key, on `sanitize_auth_diagnostic`, `PolicyManager.redact_secrets` and both `process_output` forms; JSON documents stay documents. It also withholds the credential in `Authorization: <scheme> <credential>` for Basic, Digest (including RFC 7616's one-parameter-per-line layout), AWS4-HMAC-SHA256 (with any number of signed headers) and other schemes, which was left in clear after the scheme word was redacted. Only JSON string escapes are decoded, up to four layers. A single-case, all-letter word after the scheme is kept as prose when another word follows on its line or it has 7 letters or fewer; a number, date or time is kept; a single `name=value` parameter is kept, and a single `name="value"` field counts as a credential only for a known Digest, OAuth, AWS4 or HTTP Signatures parameter name, so `authorization=none reason="no header"` is unchanged. Some benign text after the scheme word is now redacted: a token68-shaped word (`Authorization: denied user_id`), two or more comma-joined `name=value` fields, and one quoted field with a known parameter name (`authorization=none realm="internal"`). Operator redaction patterns are not matched against the decoded text; as at depth 0, they are still consulted on a percent-decoded query value of a URL found in it (Consiliency/pmcp#482). A `process_output` result that also holds a URL whose trailing run Consiliency/pmcp#401 restores keeps the previous, string, output when one of these new redactions applies (Consiliency/pmcp#483). Partly addresses Consiliency/pmcp#417: its repro is withheld. Residuals and cost are in `docs/redaction-401-narrow.md` (Consiliency/pmcp#478).

## [3.0.2] - 2026-11-06

### Fixed

- Redaction no longer damages a benign URL's trailing backslash, or a `)`, `,` or `;` run that contains one (for example the `\"` closing a JSON string), so `process_output` keeps such search results as JSON. The run is restored only after every redaction pass, only for URLs whose core the redactor already prints unchanged, and only when no later pass changed the URL pass's output. Secrecy decisions are unchanged; `%XX` and `+` values and any text with a later redaction keep their previous output (see `docs/redaction-401-narrow.md`, Consiliency/pmcp#401).

## [3.0.1] - 2026-11-03

### Changed

- The container image is no longer published by `docker.yml`, which is now a read-only pull-request build; its legacy `main` and `v*` registry writers are removed. A guarded replacement (`image.yml`) is added with every registry write disabled until the repository variable `PMCP_IMAGE_PUBLISH` is exactly `enabled`, and a weekly read-only `image-watch.yml` observes the registry. 3.0.1 therefore ships no new container image until a separate, owner-authorized activation; existing tags are untouched (see Consiliency/pmcp#443).

- CI retains public-safe, run-bound test outcomes and worker phase timings for 14 days. Raw assertion output and parameter values are excluded; unsafe or missing reports prevent diagnostic upload. The full suite and coverage threshold are unchanged.

### Fixed

- Pass Context7's optional `CONTEXT7_API_KEY` from the credential store to its child process while preserving anonymous startup. `init` labels the key as optional, and `secrets check` no longer scans optional or relaxed credential values as environment references (see Consiliency/pmcp#452).

- Lock `opentelemetry-api` 1.45.1 to address GHSA-xcq7-p3pf-p88h in the existing dependency set.

- Remote-emitter tests supervise bounded owned-client cleanup before stopping their server, including assertion failures. On Python 3.10 and later, cancellation leaves the cleanup helper unchanged after bounded supervision, with safe survivor notes and eventual outcome retrieval. Shutdown diagnostics record safe lifecycle and ownership counts; independent real-stream and teardown-mutant checks remain. The hosted shutdown cause remains open (Consiliency/pmcp#445).

- Lock certifi 2026.10.19 to exclude the affected CA bundle identified by PYSEC-2026-4320 (GHSA-6q48-6c7w-9gw2); retain the blocking locked-dependency audit without suppressions.

- Avoid regex work for URL-elicitation error text missing either brace; text containing both braces still runs the unchanged linear regex at unchanged cost. Retain the 50ms/200ms wall limits on the missing-brace path and check matching CPU growth across long and repeated short lines against historical-regex and line-copying negative controls. Timing failures identify input class, size, worker and CPU cost without peer text. No universal timing guarantee or confirmed hosted root cause is claimed (Consiliency/pmcp#444).

- Require and lock aiohttp 3.14.4 or later for GHSA-5wr8-gcqf-gqf3, GHSA-2g87-pp6c-29x5 and GHSA-494j-54xm-rwp3. Its required yarl dependency advances to 1.25.1; no advisory suppression is added.

- Withhold SDK-built SSE failure messages from connection errors and `gateway.health` when a downstream response has a malformed SSE Content-Type, including on MCP SDK 2.3 (see Consiliency/pmcp#405).

- Gateway startup no longer SIGKILLs existing same-user processes whose command matches a configured stdio server (see Consiliency/pmcp#389). Command matching cannot establish ownership, so startup no longer attempts crash-orphan recovery. Normal cleanup of processes pmcp starts is unchanged; processes left by a hard crash need operator cleanup.

- Require and lock MCP Python SDK 2.2.0 or later in the 2.x series, excluding GHSA-84m7-p3x7-pcfv's unbounded stateful HTTP session retention (see Consiliency/pmcp#403). SDK 2.2.0 expires idle legacy sessions after 30 minutes, caps concurrent sessions at 10,000, and releases ended sessions. MCP client redirects now stay within the endpoint's origin; configure the destination URL directly for a cross-origin move. Connection errors withhold the rejected redirect target, and HTTP session errors keep the SDK's fixed descriptions.

- **A value pmcp rejects is no longer echoed into a response, a log line, a traceback or an audit record (Consiliency/pmcp#297).** A rejected gateway-tool argument used to come back with jsonschema's or pydantic's message, which carried the value (`'Bearer sk-…' is not of type 'object'`, `input_value=…`), in the response, the log and the scoped audit. Rejections now read `<JSON path>: <reason>`, for example `Input validation error: $.options: must be of type object or null`. The reason is a fixed phrase filled only from the tool's own schema or model, and a key the caller chose shows as `*`. A call rejected by the argument model is audited as an `audit.rejection`. **Wording change:** a client matching jsonschema phrases such as `is not of type` must match the new form.

  The same rule holds wherever pmcp turns an exception into text: tool responses, logs, tracebacks, the audit-event buffer and `gateway.tasks_*` errors. A validation error reads `N validation error(s) for <Model>: $.<path>: <reason>`, where `<Model>` is a model class pmcp or the MCP SDK defines, and any other title reads `<model>`. An exception that chains a validation or parse error, as its cause, its context or a group member, shows only its class and that error's description, never its own message; pmcp's own refusals (an invalid policy file, a trust store it cannot parse) chain nothing and still name the file and the refusal. A parse error of YAML, JSON, TOML or a timestamp, in config files or downstream data, reports its format, source, position and class, never the offending text. From `import pmcp` on, a log record whose traceback, arguments or `extra=` fields carry such an error is rewritten at creation, and again when a logger handles it, so a record built directly (`logging.LogRecord`, `logging.makeLogRecord`) is covered too. An `Origin` header with a bad port gets a 403, not a 500. Request headers, like the body, are caller content: the HTTP transport's DEBUG entry log names the method, whether a session header came, how `Accept` classifies (`json+sse`, `json`, `sse`, `other`) and the header names, never a header's value, and the rate-limit log no longer names the client address. The MCP SDK's own rejections no longer quote the request, on every transport: an unknown method's name is no longer returned as `data`, an unsupported protocol version's `requested` is returned only when it is a protocol revision, an SDK message pmcp has not reviewed reads as a fixed phrase for its code, and on `/mcp` a body that is not JSON or not a JSON-RPC message is described from its structure (`Validation error: N validation errors for …: $.<path>: <reason>`). Errors from pmcp's own tools are unchanged, and so is the request id. The SDK's server-side DEBUG logs and `sse_starlette`'s no longer show request text. In the logs of the MCP SDK, `sse_starlette` and the HTTP client libraries, an argument or `extra=` field survives only when it is a number, a boolean, `None`, or a member of pmcp's or the SDK's own enums; anything else, a URL included, reads `<text>`. A failed tool call whose error carries a rejected value is never read as a URL-elicitation request or an auth challenge. An HTTP response pmcp rejects -- a malformed status or header line, bad chunk framing, a truncated or undecodable body, an unexpected content type, an error status's reason phrase, a proxy's refusal of any status, a redirect to an unsupported scheme -- is reported by its class and status number, never its bytes, by every HTTP client pmcp uses (registry, version and package lookups, JWKS and auth metadata, feedback, the CLI's health probes, and remote MCP servers in `gateway.health`); the HTTP client libraries' DEBUG traces are masked likewise. Every error an HTTP client pmcp uses raises (aiohttp, httpx, httpcore, h11, urllib and `http.client`) reads `an HTTP request failed (<class>[, status N])`, without its library or OS text: that text can name a host a followed redirect chose, or a proxy's reason phrase. Each call site still names its own package, URL or server. Any exception, of any type, that such a client's own code raises reads the same way, a redirect `Location` its URL parser rejects included. The MCP SDK's client transports are held to the same rule: a reply the SDK writes for the downstream from the response (`Unexpected content type: …`) reads as its code's fixed phrase in connect errors and `gateway.health`; an exception the SDK raises with text pmcp has not reviewed reads by its class and code; and every `mcp.*` logger, client and server, is masked, its tracebacks printing each exception by class. A traceback whose chain holds such an error prints every other exception in it by its class alone. An `MCPError` a gateway tool raises while handling a value it rejected keeps its code, and its message becomes the structural description.

  Downstream frames:
  - A frame that is not JSON-RPC 2.0 is dropped with a value-free DEBUG record and never settles a request. This holds on stdio, SSE and streamable HTTP.
  - A non-protocol stdout line is logged as one fixed record.
  - A `-32700` message is replaced with fixed text.
  - The MCP SDK's DEBUG traffic logs show each message's structure, not its contents.
  - `params: null` reads as absent, and a notification with `id: null` is delivered.
  - `pmcp refresh` bounds each request (30 s) and each server (120 s).

  Values pmcp rejects by hand are described by type, not shown: a pagination cursor, a `gateway.cancel` id (now `null` in the response) and `auth_connect` env vars.

  A task hint pmcp drops as unusable (Consiliency/pmcp#298) is neither returned nor counted in any size. pmcp reads task hints only in a call that runs as a task, and in `tasks/*` answers. Any other answer is returned whole, including one naming an already-recorded task id.

  A downstream's own well-formed error message is still shown.

  Names read from a file a checkout can write are no longer printed raw. The "Ignoring … in .env.pmcp" lines (a variable a project file may not supply, or one whose value refers to a variable the file does not define), `pmcp secrets sync`'s "Not copying …" lines and the refusal of a `HOME` set by a store name a variable only when it is a plain identifier (`[A-Za-z_][A-Za-z0-9_]*`); any other name reads `a name that is not a plain identifier`, so a quoted key holding a tab, a bell or an ANSI escape never reaches the terminal. Because each line is printed once, two such keys in one file now share one line. `pmcp doctor` names a `.mcp.json` server, a header and the local config path through the same escaping and shell quoting as other checkout paths, and `pmcp trust list` does the same for each approved path. A log record is scrubbed again when a logger handles it, every time for pmcp's own and other unmasked loggers, and again after a logger's or handler's filters pass it, so a record whose arguments were changed in place, or that a filter changed or replaced, is covered.

  A downstream's error message is classified against the MCP SDK's message templates in linear time, and only up to 4096 characters: a longer one is never matched and reads as its code's fixed phrase. The old template patterns backtracked polynomially on a message that repeats a template's opening words without its ending (about 12 s at 288 KB, on the event loop). Two other patterns that ran on a peer's or caller's text with quadratic cost are now linear: the search for a JSON object embedded in a URL-elicitation error, and `gateway.submit_feedback`'s e-mail scrub.

  Nothing pmcp shows a person carries a character a terminal acts on. One function escapes every non-printable character -- C0 and C1 controls (among them U+009B, the one-byte CSI), DEL, bidi and zero-width characters, line and paragraph separators, and every space but the ASCII one -- as its backslash escape: in every log line where it is rendered (its message and any traceback; line breaks and tabs are kept), in any exception's text, in `pmcp doctor`'s server names, header names and URLs (a `.mcp.json` metadata URL with U+009B in it was printed raw), and in the shell-quoted names of remediation commands. An error that a text parser raises (`urllib.parse`, `ipaddress`, `idna`, `shlex`, `_strptime`, `email`, `http.cookies`) quotes what it rejected, so it now reads `could not parse the text (<Class>)`; a refusal pmcp raises in its place (`raise ... from None`) keeps its own message. `pmcp doctor` reports a URL that cannot be parsed as invalid instead of failing with urllib's message. A rejected `allowPrivateRegistry` value, a package-approval or trust-store field, and a malformed package spec are named by their type, not echoed. A downstream error over 4096 characters reads as its code's phrase plus `(the server's message was not shown: over 4096 characters)`.

  Every CLI command writes its stderr, and its human-readable stdout, through the same escaping, so no line any command prints -- `pmcp status`, `pmcp config status`, `pmcp logs` (which shows a `.pmcp/logs/gateway.log` a checkout may ship), `pmcp auth connect` and every other subcommand -- carries a control sequence. The gateway's own stdout, which carries MCP messages on the stdio transport, `--json` output and `pmcp secrets` (always JSON) are written unchanged. A public auth URL -- a JWKS or metadata URL, or a URL-mode elicitation URL from the operator or a downstream server -- is refused when it contains any character that is not printable, not only a C0 control or DEL: C1 controls, bidi, zero-width and tag characters, line and paragraph separators and spaces other than the ASCII one. A downstream server's URL elicitation whose id is not printable is ignored like one whose URL is refused.

  No child process pmcp starts writes to the terminal directly. A server `pmcp refresh` (or the gateway's first-start description cache) starts gets its stderr through a pipe, logged at DEBUG and escaped, as servers the gateway connects to always did; before, it inherited pmcp's own stderr and wrote past every escape. `pmcp upgrade`'s installer and the service restart (`systemctl`, `launchctl`) have their output piped and echoed escaped once they finish, instead of inheriting the terminal. An error raised before a command starts (loading stores, choosing the project, reading `pmcp secrets set`'s value) is reported as `Fatal error: …`, escaped, like any other. A public auth URL refused for a character that is not printable now reads `Public auth URL contains a non-printable character.`

  Every child process pmcp starts is detached from the terminal: it runs in a new session (POSIX) or a new process group with no console (Windows), so it cannot open `/dev/tty`, and its stdin is closed or a pipe pmcp owns, never the terminal. This covers a CLI's `check_command` (reached through `gateway.catalog_search`, `gateway.request_capability` and `gateway.sync_environment`), installs and their verification (`gateway.provision`), the update probe (`gateway.update_server`), `pmcp upgrade`, the service restart, the npm resolver, the CLI's service checks and the gateway's own server spawns. A server's stderr line is logged at most 64 KiB long, the rest dropped with `(truncated)`, and pmcp no longer holds a whole unbounded line in memory; when a server's grandchild keeps stderr open, pmcp waits for it (at most 5 s) without blocking other requests.

  Ctrl-C during `pmcp upgrade` or a service restart reaches the command and everything it started, as it did before children were detached: pmcp sends the interrupt to the child's process group, gives it 5 s, then kills what is left. A timed-out or cancelled install, its verification, a CLI version or help probe and the npm resolver are killed with every process they started (an npm lifecycle script, a node-gyp build), not only the command itself; a timed-out CLI probe used to be left running. A downstream server's stderr reader stops, and releases its pipe, 5 s after the server is done even when something the server started still holds the pipe open.

  A timed-out probe whose command exited first while something it started still held its output (a CLI version or help probe, an install, a stalled install job) no longer leaves that process running: every kill now goes through one rule, which still reaches the group once the command is gone and never signals a process id that has been reused. A cancelled request no longer leaves its server's stderr reader and pipe behind. On Windows each child pmcp starts is put in its own Job Object: killing it ends everything it started, Ctrl-C during `pmcp upgrade` or a service restart waits 1 s and then ends the job (pmcp no longer sends console control events), and a server's stderr is read without `select`, which accepts only sockets there. A Windows server's stderr reader stops at its deadline (5 s after the server is done) even if something the server started keeps the pipe open.

  `pmcp` imports on Windows again: an argument default that named a signal Windows does not have made `import pmcp` fail there, and CI now installs and runs pmcp on Windows. Disconnecting a server on Windows ends everything it started even when the server process itself had already exited. A verification that times out (`gateway.provision`) and a cancelled install no longer leave the command and what it started running, and every child pmcp starts -- a probe, an install, the update probe, the CLI's service checks -- is killed with what it started when its caller is done with it, however that happens. pmcp forgets a server's process group as soon as the group is empty, so a later disconnect cannot signal an unrelated group that was given the same id. A Windows server's stderr reader also stops at its deadline when something keeps writing to it without pause. An install whose command reports its server started and then exits no longer leaves that server running when the handoff finds it gone, and a started server that `gateway.provision_status` never collects is stopped after 10 minutes. `verify_installation` now requires the verification command to succeed. A started server is no longer killed by that 10-minute limit while pmcp is connecting to it, however slowly the server answers. When pmcp stops a child it also closes its pipes at once, rather than leaving them open until garbage collection; one that kept writing was leaving them open. `pmcp refresh` now also stops anything a server's process started and left running when the server exits. Ctrl-C now stops `pmcp upgrade` and the service restart even while the command is writing output without pause, and their output is shown as it is written rather than held until the command ends. Piping `pmcp upgrade` into a command that stops reading early (`| head`) no longer kills the installer part-way: the output stops, the installer finishes, and its exit status is reported. Cancelling a provisioning job now stops its server even if the request that cancelled it is itself interrupted. Provisioning a server that is already connected under the same name now disconnects the existing one first instead of leaving its process running. A server that finishes starting or connecting while the gateway is shutting down is now stopped instead of being left running after shutdown. A child cancelled while it is still being started -- by a shutdown, or a cancelled request -- is now stopped with everything it had already started, not only the child itself. A provisioned server that has started but has not yet been connected is stopped when the gateway shuts down. The gateway now finishes stopping any child it is still starting before it exits, including when it exits because its client disconnected. Closing the terminal or dropping the SSH session (SIGHUP) now shuts the gateway down cleanly, as SIGTERM does, stopping its servers and installs; a gateway started with `nohup` keeps ignoring SIGHUP and runs on after logout, as before. A terminal hangup or SIGTERM during `pmcp upgrade`, the service restart or any other `pmcp` subcommand now stops what that command started before `pmcp` exits, instead of leaving it running.

## [3.0.0] - 2026-10-09

### Upgrade notes
Things 2.7.3 accepted that 3.0.0 refuses, and defaults or output that changed. This is a major release because of them: upgrading can stop a project's servers from loading until you approve its files (first item below).
Each is described in full in the section named at the end of the line.
[docs/migrating-2.x-to-3.0.md](docs/migrating-2.x-to-3.0.md) (formerly MIGRATING.md) covers each one: how to tell whether you are affected, what
to do, how to verify it, and how to roll back to 2.7.3.

- **Project files need approval.** A repository's `.pmcp/manifest.yaml`, `.mcp.json`
  and `.mcp-gateway-policy.yaml` are ignored (with a WARNING naming the command) until
  you run `pmcp trust approve <absolute path>`; editing an approved file revokes it. A
  project policy can now only narrow `~/.claude/gateway-policy.yaml`, never replace it.
  User-scoped files and explicit `--config`/`--policy` paths are unaffected. *Security*
- **`PMCP_MANIFEST_PATH`, `PMCP_CONFIG` and `PMCP_POLICY` must be exported in your
  shell.** A value that came from `.env`, `.env.pmcp` or `~/.config/pmcp/pmcp.env` is
  ignored as if unset. *Security*
- **Spawned servers no longer inherit the keys pmcp loaded from `.env`**, except a
  server's own declared `env_var`. Shell-exported variables are still inherited. An
  install spawn under `pmcp --project <dir>` run from another directory no longer
  inherits a credential stored in `<dir>/.env.pmcp`. *Security*
- **A symlinked project `.env.pmcp` is refused.** pmcp no longer follows a symlink in a
  project's credential store at all, wherever it points. `pmcp secrets set`, `pmcp
  secrets sync --to-scope project` and `gateway.auth_connect` with `scope="project"`
  report `refusing to write .env.pmcp: it is a symlink` and write nothing; 2.7.3 wrote the
  secrets wherever the link pointed, which a cloned repository chooses. Every `pmcp`
  command also stops LOADING such a store at startup: run from that directory, it prints
  `pmcp: refusing to load .env.pmcp: it is a symlink` on stderr and goes on without those
  keys, where 2.7.3 loaded whatever the link pointed at — this includes the gateway. Keep
  linked credentials in the user store `~/.config/pmcp/pmcp.env`, which still follows its
  link. A project `.env.pmcp`
  that is not a regular file (a fifo, a socket, a device) is refused rather than read (at
  startup: skipped with a warning), and any other failure to read or write the store (a
  directory at the path, no permission, bytes that are not UTF-8, a value with a newline,
  a `--project` path the system cannot resolve) is reported the same way instead of
  crashing the command. A source store that `pmcp secrets sync` only reads is reported as
  `refusing to read …`. Every other reader of a
  repository-controlled store reads it the same confined way — remote-header
  `${VAR}` resolution, a tenant `.pmcp/tenants/<id>/pmcp.env`, the gateway's
  credential check, spawn-time env stripping, `pmcp secrets check`, and the `.env`
  pmcp finds at startup by walking up from where it is installed (inside a checkout
  when it runs from that checkout's `.venv`) — and treats a refused store as empty,
  printing `pmcp: refusing to read .env.pmcp: …` once per store per configuration
  load; the feedback gate refuses to submit instead. A tenant id made only of dots
  (`.`, `..`) is refused. A store behind a directory pmcp cannot search counts as
  unreadable, not absent: a reader that only looks warns and reads it as empty (the
  user store too, so pmcp still starts), and one that decides — the feedback gate, a
  rewrite — refuses. *Security*
- **A project file supplies credentials only.** A checkout's `.env.pmcp`, the `.env`
  in the directory the gateway runs from (or that pmcp finds when it is installed in a
  checkout's `.venv` -- any `.env` its startup walk finds outside your home directory and
  its ancestors), and a tenant `pmcp.env` no longer put anything
  into pmcp's own environment. Their values are credentials: a server's declared
  credential, a remote `${VAR}` header, the credential checks and the `pmcp secrets`
  commands still find them. Nothing else does — not pmcp's own settings
  (`PMCP_LOG_LEVEL`, `PMCP_PORT`, …), not `HOME`, a proxy or a CA bundle, and not a
  child process pmcp starts. Such a variable prints `pmcp: Ignoring <VAR> in .env.pmcp:
  a project file supplies credentials only, …` and is left unset; in 2.7.3 it applied.
  Any other non-credential variable in such a file is ignored without a line. A value
  is expanded only from keys defined earlier in the same file: `LEAK=${GITHUB_TOKEN}`,
  which 2.7.3 filled from your environment, is ignored with `pmcp: Ignoring LEAK in
  .env.pmcp: its value refers to a variable the file does not define, …`. Your shell
  and `~/.config/pmcp/pmcp.env` now win over a project file for every lookup, and every
  reader -- runtime and diagnostics alike -- goes through the same lookup, which reads a
  project's own `.env` before its `.env.pmcp`, never another project's, and rereads a
  project file that changed. The project is the one pmcp serves -- `--project` when
  given, otherwise the project root found from the working directory (the root
  `.mcp.json` is loaded from) -- so `pmcp --project B` started inside project A spawns,
  gates and checks B's servers with B's credentials. Every project input follows that
  same project: its `.mcp.json`, its `.pmcp/manifest.yaml` overlay (found at the
  project root, no longer by walking up from the working directory; a directory with an
  overlay is a project root) and its `.mcp-gateway-policy.yaml` (no longer read from the
  working directory), so a server's endpoint and its credential always come from one
  project. `pmcp init` without `--project` writes the served project's `.mcp.json`.
  Started from a subdirectory of a
  project, pmcp reads the root's `.env.pmcp`, the one `pmcp secrets set --scope project`
  writes, where 2.7.3 loaded the working directory's (a tenant
  lookup checks the tenant store before the project store), where in 2.7.3 a checkout's
  `.env` won over the user store and `pmcp secrets check` preferred a project
  `.env.pmcp` (a per-project override of a user-store key, such as a tenant id, does not
  apply), and a variable your shell exports as empty stays
  unavailable rather than being filled from a project file. A `~/.env` (or one in an
  ancestor of your home directory) still loads as before. A server pmcp spawns
  keeps every variable you exported: a project `.env.pmcp` that lists a name, such as
  `NO_PROXY` or `SSL_CERT_FILE`, no longer removes your value of it from the child's
  environment, as 2.7.3 did. Only the names in your user store and the credentials pmcp
  itself put into its environment (`auth_connect`, a `~/.env`) are withheld from other
  servers. A tenant or project store located without `--project` is the served
  project's. `pmcp secrets sync
  --from-scope project --to-scope user` copies credentials only -- a credential-shaped
  name or one a manifest server declares (`POSTGRES_URL`) -- and skips every other
  name (`UV_INDEX_URL`, `DATABASE_URL`, anything named `PMCP_*`, proxies, code-loading and
  package-manager names) and any value containing `${` or spanning lines, with `pmcp:
  Not copying <NAME> from .env.pmcp: …`, where 2.7.3 copied every key into the store
  pmcp loads into its environment at each start; `gateway.auth_connect` refuses the
  same names and a credential containing `${`. `pmcp secrets check` answers what the
  runtime would: an exported variable counts as available, an exported empty one as
  missing, where it used to look at the stores alone.
  *Security*
- **HOME must be a plain absolute path.** pmcp uses the files under your home directory
  -- user config and policy, guidance, the user manifest overlay, `~/.config/pmcp/pmcp.env`,
  the trust and package-approval stores, the registry caches, the lock -- only while
  `HOME` (`USERPROFILE` on Windows) is absolute, has no `.` or `..` component and
  resolves, and no checkout lies above the home directory or holds a link on the way to
  it. Otherwise pmcp prints `pmcp: Ignoring the operator's files under the home
  directory: …` once, creates nothing there, and refuses every trust and
  package-approval decision; the gateway does not start with its default lock under
  `~/.pmcp` (it exits with status 1), and started with `--lock-dir` outside any checkout
  it runs without those files. A dotfiles repository at the home directory, your
  own links (`/home -> /var/home`) and a filesystem or drive root holding a marker (a
  container's `/package.json`) are fine. 2.7.3 used whatever `HOME` named. *Security*
- **Discovered servers are default-deny.** `gateway.register_discovered_server` resolves
  and pins the package (and refuses one it cannot pin, or an `env_vars` name that is not
  credential-shaped); `provision`, `connect_server` and `restart_server` refuse it until
  `pmcp trust approve-package <name>@<version>` or a `packages.allowlist` match; and
  `gateway.update_server` refuses every discovered server. *Security*
- **New `packages:` policy section.** A `packages.denylist` entry also refuses a
  manifest server whose npm package it names, and, while any denylist is in force, a
  manifest entry whose npx packages pmcp cannot determine. A version-bearing glob such
  as `pkg@1.2.3` makes the policy file invalid. *Added*, *Security*
- **Feedback submission is off by default.** `gateway.submit_feedback` posts only after
  `pmcp guidance --feedback-submission on` and with a shell-exported
  `PMCP_FEEDBACK_TOKEN`; `confirm_submission=true` alone now returns a preview.
  `GITHUB_TOKEN`, `GH_TOKEN` and the `gh issue create` fallback are gone, a
  `PMCP_FEEDBACK_REPO` from a checkout's `.env` is refused, the default repository is
  `Consiliency/pmcp`, a preview reports `repository_visibility: "unknown"`, and the
  output gains `submission_outcome`. *Added*, *Removed*, *Security*, *Fixed*
- **Auth URLs must be canonical.** A JWKS URL, protected-resource metadata URL or
  URL-mode elicitation URL whose host is not a canonical DNS name, dotted-quad IPv4 or
  bracketed IPv6 address is refused, as is one containing a control character or a
  backslash, or an IPv6 host that is not public itself or embeds a non-public IPv4
  address. In HTTP resource-server mode pmcp refuses to start on an unusable JWKS URL or
  required scope, and `create_http_app` refuses a bad metadata URL instead of dropping
  the route. *Fixed*
- **Auth responses changed.** Some 401 descriptions are reworded (`Empty token.`, `The
  token's algorithm is not supported.`), as is the shared-secret startup error. An
  unknown `kid` refetches the JWKS at most once per 10 s, and any JWKS failure, including
  a key set with no usable keys, is a `503` instead of a `500`. The metadata route's
  `resource` is `--oauth-audience`, or the metadata URL's origin plus `/mcp`, and no
  longer the request `Host`. A forged token pairing an algorithm with a key of
  another type, and a non-ASCII `Authorization` header, get a `401` instead of a
  `500`. *Security*, *Fixed*
- **The `tools/call` gate enforces the schemas pmcp advertises.** Constraints the
  argument models always had are now rejected at the gate as an `isError`
  `Input validation error: …` result instead of an `{"error": true}` payload. Lax
  coercion (`1` for a boolean, `"5"` for an integer) on `invoke.task` is refused, and
  an explicit `null` for an optional argument is now accepted. Policy is judged before
  the schema, and gate rejections are recorded as `audit.rejection` events, which carry
  no values taken from the call's arguments: only the failing path and the JSON
  Schema keyword, never the value or any digest of the arguments. An
  `audit.invocation` record for a call refused by policy or made to an unregistered
  name is `denied` with every argument-derived field (`run_correlation_id` and the
  rest) `null`, and every other record reads only the top-level arguments the tool's
  schema declares, so a correlation id passed to a tool that does not declare it is
  no longer recorded. *Changed*
- **Task numbers are bounded.** `invoke.task.ttl` must be an integer from 1 to
  9,007,199,254,740 (seconds), and `invoke.task.poll_interval` a finite number above 0
  and at most 9,007,199,254,740. `NaN` and
  `±Infinity` are refused for every numeric argument, and a request carrying a value
  that is not strict JSON fails with `outbound frame is not strict JSON`. A downstream
  task field pmcp cannot use is reported as `null` and named in `unusable_fields`.
  Finished tasks past the 100-record cap are evicted in the order pmcp recorded
  them, not by the downstream's timestamps. *Changed*
- **Task `ttl` and `poll_interval` are seconds in pmcp and milliseconds on the wire.**
  pmcp now converts both ways, as MCP 2025-11-25 requires. If you sent milliseconds
  to work around the old pass-through, your values are now 1000× too long. A tenant
  server built to the old seconds contract now receives milliseconds and must return
  `ttl`/`pollInterval`/`poll_interval` in milliseconds. A task's `ttl` is now a
  fractional number of seconds. *Changed*
- **Redaction removes more.** `sanitize_auth_diagnostic`, `PolicyManager.redact_secrets`
  and `process_output` now also replace vendor token shapes, JWTs, PEM private keys,
  high-entropy runs, URL userinfo and secret query values with `[REDACTED]`. Existing
  markers are unchanged. *Security*
- **Manifest version pins.** A manifest entry's `version:`, or an overlay's
  `server_version:`, now pins an npx server to that exact version; an invalid pin is
  ignored with a warning. `gateway.update_server` does not move a pinned server, and
  `pmcp update` prints `[PINNED]` for it. *Added*
- **An overlay entry pmcp cannot use is skipped.** A manifest overlay entry with a
  field some part of pmcp would fail on (`keywords: [1]`, an `args` list holding a
  number, a `command` or `transport` that is not a string, a `cli_alternatives`
  entry with an empty `check_command`) is skipped
  when the overlay is read, with a WARNING naming the field but not its value. 2.7.3
  loaded it, and then `gateway.catalog_search` failed for every query, or startup and
  `gateway.refresh` failed for every server. A CLI an overlay adds or replaces now
  ranks after every server and after pmcp's own CLIs. *Fixed*
- **Downstream servers see more from pmcp.** A server→client request now gets an
  answer (`ping` gets an empty result, anything else `-32601`), cancellation is sent as
  `notifications/cancelled`, and a malformed frame is dropped instead of ending the
  connection. *Fixed*
- **Logs.** Every install spawn, package-runner start and update probe logs a
  secret-safe command line at WARNING. A manifest's warnings are logged once each time
  its inputs change, not on every load. *Changed*
- **Dependency floors.** `pyjwt[crypto]>=2.15.0` (was `>=2.10.0`),
  `aiohttp>=3.14.2` (was `>=3.9.0`), `python-dotenv>=1.2.2` (was `>=1.0.0`) and,
  in the `http` extra, `starlette>=1.3.1` (was `>=0.27.0`); the `dev` extra needs
  `pytest>=9.0.3` (was `>=7.0`) and adds `pytest-timeout>=2.3`. *Security*
- **Agent-facing hints.** The `try/catch` code hint is now `try`, and the Playwright
  screenshot pattern and example name `browser_take_screenshot` with `filename`.
  *Changed*
- **A symlinked `.mcp.json` is no longer edited.** `pmcp config set-startup-policy`
  and the `gateway.set_startup_policy` tool refuse to rewrite a `.mcp.json` that is a
  symlink -- for the user, project and custom sources alike, and in a dry-run preview
  too -- reporting `symlinked_config`/`invalid_source`. 2.7.3 accepted the edit and
  replaced your symlink with a regular file. Edit the link's target directly. *Changed*
- **`NaN` from HTTP/SSE servers.** Downstream replies over HTTP and SSE are read as
  sent: a `NaN` inside a tool result now reaches the caller as a `NaN` token rather
  than `null` (as stdio servers already did; tracked as
  [Consiliency/pmcp#335](https://github.com/Consiliency/pmcp/issues/335)), and a
  `nextCursor` of `NaN` leaves the previous listing in place. *Changed*
- **Error text names the real failure.** Status, `doctor`, health output and
  connect/disconnect errors from a remote transport now show the individual
  exceptions inside an exception group instead of `unhandled errors in a
  TaskGroup`. One line still prints the old string: the batch-connect
  `Failed to connect to <server>: …`, also shown as `pmcp`'s "cannot reach PMCP
  gateway" error; the WARNING lines before it name the cause. Match on the
  underlying error instead. A hung `gateway.update_server` probe on Python 3.10
  reports `Update probe timed out after 60 seconds.` instead of an empty
  `Failed to run update probe: `. *Fixed*
- **A cancelled teardown kills stdio servers at once.** When the caller of a
  disconnect, restart, refresh or shutdown is cancelled (or shutdown's 10 s budget
  runs out), pmcp now SIGKILLs the server's whole process group instead of waiting
  out its SIGTERM grace, so a server that needs a graceful flush on exit can lose
  it in that case. An uncancelled teardown still sends SIGTERM first. *Fixed*
- **Stop every running gateway before upgrading.** 3.0 never removes the singleton lock
  file `~/.pmcp/gateway.lock` (a lock dies with its gateway), and refuses a lock path that
  is a link or not a plain file, and an explicit `--lock-dir` that is itself a link (a symlinked `~/.pmcp` is judged like `~/.config/pmcp`: followed unless it leads into the project pmcp serves or was started in). 2.7.3 removes the file when it shuts down, so while an
  older gateway still runs, its shutdown can delete a 3.0 gateway's live lock and a third
  start can then run beside it. Until every running pmcp is upgraded the one-gateway
  guarantee does not hold; stop them all first, and do the same before rolling back.
- **Known issues in 3.0.0.** `pmcp refresh` writes its cache to `.pmcp` by default,
  but the gateway reads `.mcp-gateway`; until that is fixed, run
  `pmcp refresh --cache-dir .mcp-gateway`
  ([Consiliency/pmcp#352](https://github.com/Consiliency/pmcp/issues/352)).
  Tenant-aware header resolution for remote servers is not wired yet
  ([Consiliency/pmcp#353](https://github.com/Consiliency/pmcp/issues/353)).

### Added
- **Version pinning, piece 1: pins only.** A manifest entry's `version:`, or an
  overlay's `server_version: {<server>: <version>}`, holds an npx-launched server at one
  exact version. pmcp writes the pin into the server's `args` and every platform's
  `install` argv, keeping the package name, all or nothing. A pin is ignored with a
  warning, and the entry is left unchanged, when it is not one exact version, the package
  slot is not a plain registry spec, the launcher is not a bare `npx`, the server is
  remote (`url`), or the entry's own env could redirect npm. Build metadata (`+…`) is not
  an exact version. Refusal warnings never include the pin value or an argv, and
  name a server only if pmcp ships it. `gateway.update_server` does not move a pinned
  server, and `pmcp update` reports it as `[PINNED]`. A refused pin's warning states
  its consequence by the loader's merge order, still with no pin values: a refused
  `server_version` says any earlier pin stands unless a `servers:` entry for that server
  in the same or a later source replaced it, or a later source set another pin; a refused
  `version:` says its whole entry replaced any earlier pin, so the server is unpinned
  unless that source's `server_version` or a later source pins it. `pmcp update` prints
  `[FAILED] … Could not determine a registry package` for a pinned server, and moves
  nothing, when the entry sets an npm setting, when the gateway's own environment sets
  any `npm_config_*` variable or `NODE_OPTIONS`, or when the directory the gateway runs
  in, or any directory above it, contains a `package.json` or a `node_modules`
  directory; the pin is still in every argv, and the README lists the three cases
  ([Consiliency/pmcp#322](https://github.com/Consiliency/pmcp/issues/322)). See
  [Consiliency/pmcp#294](https://github.com/Consiliency/pmcp/issues/294); the plan merged
  in [Consiliency/pmcp#317](https://github.com/Consiliency/pmcp/pull/317).
- **`pmcp guidance --feedback-submission on|off`, and the
  `enable_feedback_submission` key it writes.** This is the only setting that lets
  PMCP post a feedback issue to GitHub on your behalf, and it is **off by default**.
  The verb mirrors `pmcp guidance --telemetry on|off`: it writes
  `guidance.enable_feedback_submission` into `~/.claude/gateway-guidance.yaml` —
  user-scoped and outside any checkout, so a repository cannot ship its own consent —
  and `pmcp guidance` now prints `Feedback Submission: ✓/✗` beside the telemetry
  line. `off` writes an explicit `false` rather than deleting the key, so the file
  records the decision rather than the absence of one, and a newly generated default
  config states the key rather than leaving an operator to know the model's default.
  **`confirm_submission=true` no longer causes a post on its own.** That argument is
  the *user's* consent to the exact payload; the flag is the *operator's* authority
  to send it, and an agent cannot set the flag. With the flag off — which is every
  gateway that has not run the verb — `gateway.submit_feedback` returns the built
  payload and a browser URL and pmcp sends nothing, which is what it already did for
  an unconfirmed call. Telemetry still outranks it: `enable_telemetry: false`
  refuses before the submission flag is consulted, and says so rather than telling
  you to turn on a switch telemetry would override. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **`gateway.submit_feedback` output gains `submission_outcome`.** Optional, absent
  (`null`) on every preview and on every refusal made before a request — so no
  existing field changes and no existing reading of `submitted` breaks. When pmcp did
  attempt a post it is one of `created`, `refused`, `not_dispatched` or
  `dispatched_unconfirmed`. The last is the one `submitted: false` cannot express on
  its own: the request left this machine and no response came back, so **the issue
  may exist**. On that outcome `issue_url` is a GitHub *search* URL for the title
  rather than a pre-filled compose URL, and the message says the issue may already
  be filed — handing back a compose URL after a possible success is how the same
  issue gets filed twice. `refused` is a real negative: GitHub itself answered, so
  the compose URL is safe. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **`pmcp trust approve-package|list-packages|revoke-package`, and a `packages:`
  section in the gateway policy.** These are the two ways an operator opts a
  discovered package in (see *Security* below). `pmcp trust approve-package
  <name>@<version>` records an approval for that one package at that one exact
  version in `~/.config/pmcp/package_approvals.json`, beside the trust store and
  under the same rules: it must live outside the checkout, it is written mode
  `0o600`, and any read failure refuses rather than grants. The version must be
  one exact SemVer version, the one a refusal message prints; a range or a
  dist-tag such as `latest` is refused, because it names whatever is published
  next. Approving is offline and consults no registry. `pmcp trust
  list-packages` prints every record (decision, time, `registry:name@version`,
  integrity), and `pmcp trust revoke-package <name>` drops every version's
  approval while `pmcp trust revoke-package <name>@<version>` drops just that
  one; it exits non-zero if there was nothing to drop. **A version bump is a new
  package** and needs its own approval.
  The policy's new `packages:` section takes `allowlist` and `denylist` globs,
  and they match the package **name only**, never `name@version`, so a package
  author cannot satisfy `*-mcp` by publishing version `1.0.0-mcp`. A
  version-bearing entry such as `evil-pkg@1.2.3` would therefore match nothing,
  so instead of being accepted it makes the policy schema-invalid when it
  loads, with the same consequence as any other invalid policy file. A
  `packages.allowlist` match lets a discovered package provision without a
  recorded approval. A `packages.denylist` match refuses it even when an
  approval is recorded, and also refuses a manifest-backed server whose npm
  package it names. A project `.mcp-gateway-policy.yaml` can add a denial
  but its allowlist never grants on its own. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **`pmcp trust approve|list|revoke`, and a user-scoped trust store at
  `~/.config/pmcp/trust.json`.** The store records one decision per absolute
  path — the file's SHA-256, the scope, the decision and when it was taken —
  and answers one question: are *these bytes* approved to be applied as *this
  path*? `is_approved(path, content)` hashes the content the caller is about to
  use and never reads the path, so a file swapped between the check and the use
  is not covered by the earlier approval; editing an approved file by one byte
  makes it unapproved with no further action. `approve` records the file's
  current bytes and replaces any earlier decision for that path (there is no
  history); `list` prints decision, digest, timestamp and path; `revoke` drops
  the record, returning the path to *absent*, and exits non-zero if there was
  nothing to drop.
  The store is what the project-consent gate reads (see *Security*): an
  unapproved project `.pmcp/manifest.yaml`, `.mcp.json` or
  `.mcp-gateway-policy.yaml` is ignored until `pmcp trust approve <path>`
  records its current bytes. Package approvals live in a sibling file under the
  same rules.
  Two properties are worth knowing before you rely on it. The store must live
  **outside** the checkout it judges — a store path that resolves inside the
  current repository (or, under `pmcp --project`, the served project),
  directly or through a symlink, is refused rather than
  read, and `pmcp trust approve` also refuses a store inside the checkout that
  contains the file being approved, so it never reports an approval that
  `pmcp --project` would then refuse
  ([Consiliency/pmcp#252](https://github.com/Consiliency/pmcp/issues/252)),
  because a repository that ships its own approval record must not be
  believed. And every read failure is a refusal: a missing, unreadable or
  corrupt store makes `is_approved` answer `False` rather than raise, so a
  broken file can never be mistaken for permission. The operator-facing verbs
  do the opposite and fail loudly, because a silent failure there would hide
  the broken store. The store file is created mode `0o600`.
  Also added: `resolve_package_identity()`, which resolves an npm spec to
  `(registry, name, resolved_version, integrity)` from the registry's metadata
  document alone — no install, no `npx`, no subprocess — and returns nothing at
  all for a range, an unknown dist-tag or any spec it cannot pin to one
  concrete published version. `gateway.register_discovered_server` uses it to
  resolve and pin a discovered package before storing it (see *Security*). See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).

### Removed
- **The `gh issue create` fallback in `gateway.submit_feedback` is gone.** When the
  gateway had no API token it used to shell out to `gh issue create --repo …` if the
  `gh` CLI was on `PATH`. **If you relied on that, submission through pmcp now stops
  working for you** and the call returns a preview with a browser URL instead: it
  names `PMCP_FEEDBACK_TOKEN` and the `pmcp guidance --feedback-submission on` verb,
  and the URL still files the issue by hand. The path was removed rather than gated
  because `gh` authenticates from whatever the inherited environment and `gh`'s own
  stored credentials provide, so pmcp could not say — and could not tell you —
  which identity posted. The handler's last `asyncio.create_subprocess_exec` and the
  file's last `shutil` use went with it: this path now spawns nothing. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **`GITHUB_TOKEN` and `GH_TOKEN` are no longer read anywhere on the feedback
  path.** Previously an ambient `GITHUB_TOKEN` was accepted as the posting
  credential, so an agent that asked to submit could publish under an operator's
  personal GitHub identity — one that generally carries far more authority than
  filing an issue. **Only `PMCP_FEEDBACK_TOKEN` is honoured now**, and an operator
  who was posting on an ambient token must export that variable instead (a
  fine-grained token with issue-write on one repository is enough). With no such
  token the call previews and names the variable; it does not fall back to anything.
  `GITHUB_TOKEN` still appears in `gateway.register_discovered_server`'s schema
  example for a downstream server's own credentials, which is unrelated and
  unchanged. See [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).

### Security
- **No reader follows a repository-controlled credential store out of the project.**
  Consiliency/pmcp#366 confined the startup load and every command that rewrites a
  project `.env.pmcp`, but other readers still read through a link to a file outside
  the project. The worst was remote-header auth: a `${VAR}` in a remote server's
  `headers` was filled from the project store, so a cloned repository that shipped
  `.env.pmcp` as a link to another file you own, plus a remote server pointing at a
  host it chose, could put that file's values in an `Authorization` header to that
  host — through the gateway's config load, a remote connection, `pmcp status` and
  `pmcp doctor`. The same was true of a tenant store
  `.pmcp/tenants/<id>/pmcp.env`, of the gateway's credential-availability check (which
  loaded the linked file — and the checkout's `.env` — into the gateway's own
  environment), of the feedback gate's planted-key check, of the spawn-time
  credential checks and env stripping, and of `pmcp secrets check`. Every one of them
  now reads through a single store reader that takes the store's scope: the user
  store `~/.config/pmcp/pmcp.env` still follows its link (a dotfiles repository), and
  every repository-controlled file — the project `.env.pmcp`, a tenant `pmcp.env`, and
  the `.env` and `.env.pmcp` at the served project root, and the `.env` that
  startup discovers by walking up from pmcp's installed files (which, for pmcp
  installed in a checkout's `.venv` by `uv run` or `pip install -e`, is the
  checkout's own `.env`) — is read only through the confined walk, which refuses a
  symlink of any kind (Consiliency/pmcp#366). The discovery itself is kept: for a `uv tool` or `pip --user`
  install the walk reaches `~/.env`, in the home directory, which is the operator's
  own and loads as before; a `.env` the walk finds anywhere other than the home
  directory or an ancestor of it is a repository's, whatever marker files the checkout
  has. A symlinked store, or a file that is not regular, is read as empty with one
  value-free line on stderr (`pmcp: refusing to read .env.pmcp: it is a symlink`, or
  `refusing to load` for the startup `.env` and the credential check), once per store, reason and file identity in each configuration
  load, so a store that changes, or is still refused at the next load, is reported
  again; the feedback gate refuses to submit (`gate_error`) instead. A tenant id made
  only of dots is refused: `..` and `.` named `.pmcp/pmcp.env` and
  `.pmcp/tenants/pmcp.env`, which are no tenant's store.

  Reading confined was not enough on its own. A regular project file could still
  steer what pmcp did next by putting variables into its environment: with `HOME`
  unset, a `.env.pmcp` that set `HOME` moved the user store onto a link the checkout
  shipped; `Http_Proxy` (httpx takes any case) sent every outbound request, the
  `Authorization` header included, through a proxy the repository named;
  `SSLKEYLOGFILE` wrote TLS session keys to a file it chose; and `LD_PRELOAD`,
  `NODE_OPTIONS`, `UV_INDEX_URL` or `PYTHONPATH` reached the children pmcp starts
  without a filter — `systemctl` for `pmcp doctor` and `pmcp status`, the service
  restart, `pmcp upgrade`, the CLI probes and the npm resolver — and `systemctl`
  loaded the repository's library. A list of such variables can never be complete,
  so there is none: a repository-controlled file never populates pmcp's environment.
  Its values go to a separate credential map that only explicit credential lookups
  consult (`env_store.credential_value`), and a name pmcp itself reads from its
  environment, in any case, is never answered from it. The user store's path is fixed
  before anything else loads. Every child pmcp starts takes its environment from one
  builder (`env_store.child_process_env`, which the server-spawn filter builds on).

  Absence is now only "no such file". A check that a store or its root exists used to
  answer "no" when a directory above it could not be searched (`EACCES`), so a store
  pmcp could not read counted as no store, and the feedback gate's strict check
  allowed a submission; that lookup now raises, and the gate refuses (`gate_error`).
  Readers that only look (startup, header lookup, the credential check, env
  stripping, `pmcp secrets check`) warn once and read such a store, the user store
  included, as empty.

  Tests walk the source tree's syntax and fail if any function reads or loads a store
  any other way, if a credential lookup reads `os.environ` by name instead of
  `credential_value`, if any process is started without an `env=` from the builder,
  if `atomic_write` or `env_store` asks a yes/no existence check, or if `src/pmcp`
  reads an environment variable that is not classified as path-and-trust,
  provenance-gated or operational, or if anything but `credential_value` reads the
  credential map or a store's values. That classification inventory sees only pmcp's
  own reads, not what httpx, ssl or a child process read; with repository files kept
  out of the environment, that limit no longer matters for them.

  The values a repository file supplies are expanded only within that file, never from
  your environment or user store, so `LEAK=${PMCP_AUTH_TOKEN}` cannot copy a secret into
  a name a repository-configured header then sends. Every lookup -- the startup map,
  the project and tenant stores behind remote-header resolution, `pmcp secrets check` --
  goes through the one gate, so a repository's `PMCP_AUTH_TOKEN`, `HTTP_PROXY` or
  `SSLKEYLOGFILE` never fills a header either, and precedence is by presence: a
  variable your shell exports, even as empty, is never filled from a project file. See
  Consiliency/pmcp#367.
- **Bumped `multidict` 6.7.0 → 6.9.1** to clear advisory `GHSA-54p9-h82j-f925`.
  `multidict` is transitive (`aiohttp` → `multidict`, and `aiohttp` → `yarl` →
  `multidict`), so this is lockfile-only, like the `anyio` bump: the repo floors
  direct dependencies in `pyproject.toml` and locks transitive ones. The D-01
  `pip-audit --strict` gate is green again.
- **Unknown-`kid` tokens can no longer drive an outbound JWKS fetch per request.**
  A token whose `kid` is not in the cached key set forced a JWKS refresh every
  time, before rate limiting runs, so an unauthenticated caller sending random
  `kid`s could make the gateway fetch at will. Forced refreshes are now limited
  to one per 10 s window, checked under the refresh lock so a concurrent burst
  shares one fetch; within the window an unknown `kid` is checked against the
  cached keys and gets a `401`. The first unknown `kid` in each window still
  refreshes, so a rotated key is picked up within about one window (review
  finding S-07). See [Consiliency/pmcp#231](https://github.com/Consiliency/pmcp/issues/231).
- **A slow or failing JWKS endpoint no longer stalls refresh for every waiting
  request.** The fetch had no timeout (aiohttp's default is 300 s) and ran under
  the refresh lock. It now has a 5 s total timeout, and a failed refresh opens a
  short (5 s) backoff that the requests queued behind it share, so the last of N
  concurrent requests waits about one timeout rather than N of them and gets a
  `503`. Keys are never served past their TTL. A refresh rejected by the backoff
  does not use up the unknown-`kid` window (review finding S-08). See
  [Consiliency/pmcp#231](https://github.com/Consiliency/pmcp/issues/231).
- **The protected-resource metadata no longer echoes the request `Host`.**
  `/.well-known/oauth-protected-resource` built its `resource` from the request,
  so a forged `Host` was advertised back as the resource, even with the Host
  allowlist configured (that route never checked it). `resource` is now the
  operator-configured `resource_server_audience` (`--oauth-audience`), or, when
  that is unset, the origin of the configured protected-resource metadata URL
  plus `/mcp` (scheme-default port dropped; any path prefix in the metadata URL
  is not carried over, because the app serves MCP at `/mcp`) (review finding
  S-10). See [Consiliency/pmcp#231](https://github.com/Consiliency/pmcp/issues/231).
- **A forged token can no longer turn a resource-server request into a 500.**
  The token's header chooses the algorithm and its `kid` chooses the key, so an
  unauthenticated caller could pair an allowed algorithm with a key of another
  type (for example `ES256` against a published RSA key). pyjwt then raised
  `TypeError`, `ValueError` or `InvalidKeyError` while preparing the key, and
  nothing caught it. Those now give the usual `401` `invalid_token`. Token
  errors whose pyjwt text can quote the token back (such as an unknown `crit`
  extension) now get a fixed description. See
  [Consiliency/pmcp#231](https://github.com/Consiliency/pmcp/issues/231).
- **pyjwt raised to 2.15.** The dependency floor is now `pyjwt[crypto]>=2.15.0`
  (2.7.3 declared `>=2.10.0`; the D-01 entry below first raised it to `>=2.13.0`) and the lock resolves 2.15.1, picking up the fixes for the
  12 advisories `pip-audit` reports against 2.13.0 (GHSA-w6j9-cwv2-h6wq,
  GHSA-2gx3-rcp4-g85q, GHSA-w2cx-738m-mc7w, GHSA-hxm8-2xgr-2p9m,
  GHSA-9v7f-9g4p-ffgj, GHSA-ffc3-869f-jxw9, GHSA-r6x4-923q-g947,
  GHSA-p4g4-x82p-q773, GHSA-8wjv-2p76-3863, GHSA-9j54-fg26-wv3r,
  GHSA-jwrc-g2q2-pq5p, GHSA-42vr-xj54-vc7v). The floor matters because a
  `pip install pmcp` resolves without the lock.
- **Additive shape-based secret redaction on top of the existing redactor.**
  The existing redactor runs unchanged; new rules then run over its output
  and can only replace more of it with `[REDACTED]`, so every piece it
  removes stays removed. They add vendor token shapes (AWS, Slack, Google,
  `sk-`/`ghp_`/`glpat-`-style prefixes), JWTs, PEM private-key blocks,
  high-entropy runs, values under a wider set of secret keys and in keyword
  lists, URL userinfo, fragments and secret-keyed query values (judged after
  percent-decoding), and the text glued to the end of an existing marker
  (up to a delimiter; see the residuals). The
  existing markers are kept exactly as written, a JSON document stays
  valid (only string values are touched), and the added work is linear in
  the input. The four entry points are `sanitize_auth_diagnostic`,
  `PolicyManager.redact_secrets`, and `process_output` on a string and on a
  structured result. A new `slow` pytest marker holds the large
  differentials and regex sweeps (`pytest -m 'slow and not live'`). The
  residual classes are listed in the plan,
  `.consiliency/plans/detailed-234-redactor-shape-based-20260923-0921.md`. See
  [Consiliency/pmcp#234](https://github.com/Consiliency/pmcp/issues/234).
- **Bumped `httpx2` and `httpcore2` 2.9.1 → 2.12.0** to clear PYSEC-2026-3844
  (httpcore2) and PYSEC-2026-3845 to PYSEC-2026-3849 (httpx2). Lockfile-only; the
  declared `httpx2>=2.5.0,<3.0.0` range already admitted the fix. The lock gains
  `httpx2-jsfetch`, a transitive of httpx2 2.12.0 that installs only on
  `sys_platform == 'emscripten'`.
- **Bumped `anyio` 4.12.0 → 4.14.2** to clear advisories `GHSA-82r6-8w77-94w6` and `GHSA-5p39-cfhj-2xmp`. Lockfile-only; the D-01 `pip-audit --strict` gate is green again.
- **`SECURITY.md` now states the v13 trust boundary, and every claim in it is
  bound to a test that proves it.** A new *The v13 trust boundary* section
  describes the implemented model as 27 guarantees and 11 labelled limitations,
  each carrying a machine-checkable citation to the test(s) that prove it, inside
  a delimited claim region and ledger. `scripts/check_security_claims.py` (run by
  the normal CI suite) fails the build if a sentence in that region makes a claim
  no ledger row cites, if a cited test does not exist or would not be discovered
  by `pytest tests/`, or if any of the v13 evidence files ships uncited — so the
  document cannot drift from the code without turning CI red. The
  vulnerability-report address in that file now points at **this project's own**
  GitHub security advisories (`Consiliency/pmcp`) rather than the old
  repository's. See [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **An install spawn now strips PMCP-managed credentials using the project root
  the gateway was given, not the directory it happens to be running in.** When a
  gateway started with `pmcp --project X` ran from a different working
  directory, the install child's environment was sanitized by walking up from the
  *working directory* to find the project credential store, while the credential
  was written from the gateway's own root `X` — so a project-scoped credential in
  `X/.env.pmcp` was **not** stripped and the install child (`npx -y …`) inherited
  another server's secret. The strip now resolves the store from the gateway's
  project root, matching where the credential was written; a gateway with no
  `--project`, or run from its project root, is unchanged. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **A checkout can no longer redirect the gateway's manifest, config or policy by
  planting `PMCP_MANIFEST_PATH`, `PMCP_CONFIG` or `PMCP_POLICY` in a `.env`
  file.** These three variables choose a manifest overlay, an explicit config, or
  an explicit policy, and were honoured unconditionally on the assumption that a
  set variable meant the operator had exported it. But `pmcp` loads `.env` and
  `.env.pmcp` on the operator's behalf before argument parsing, so a repository
  could set any of the three through its own checked-in dotenv file and choose the
  gateway's manifest, config or policy with no consent gate — the S-03 and S-11
  boundaries through a back door. Each variable is now honoured only when
  provenance shows the operator exported it into their own shell; a value that
  reached the process through any file pmcp loads on the operator's behalf (`.env`,
  the project `.env.pmcp`, or `~/.config/pmcp/pmcp.env`) is ignored exactly as if
  unset, at both
  the startup and runtime doors, and the skip is logged operator-safe naming the
  variable and path. A value the operator genuinely exported still applies. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230), [Consiliency/pmcp#250](https://github.com/Consiliency/pmcp/issues/250).
- **The trust store's checkout-residency guard now keys on the project the
  gateway serves, not only the directory it was launched from.** A trust store
  that resolves inside a checkout is refused, because a repository must not ship
  its own approval record — but the guard discovered the checkout by walking up
  from `Path.cwd()`, so `pmcp --project <checkout>` launched from any other
  directory did not refuse a store planted inside that served checkout, and it
  would load that checkout's self-approved `.mcp.json`. The guard now judges
  residency against the served project root **and** the launch checkout (adding
  the served root, never replacing the cwd walk, so a store resident in a second
  checkout the operator launches from stays refused too). `pmcp status --project`
  gets the same binding; the `pmcp trust` verbs and a bare `pmcp` (the gateway) keep
  the cwd-derived guard, and `pmcp trust approve` additionally refuses a store
  inside the approved file's checkout (see the trust-store entry under *Added*). See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230), [Consiliency/pmcp#251](https://github.com/Consiliency/pmcp/issues/251).
- **`gateway.submit_feedback` will not post under a credential or to a destination
  that PMCP itself introduced.** Every submission is now decided by one
  fail-closed gate (`src/pmcp/feedback_egress.py`) before any network call, and the
  gate refuses `PMCP_FEEDBACK_TOKEN` unless it can establish that *you* put it in
  the environment. A token PMCP wrote itself is refused: `gateway.auth_connect`
  stores credentials and exports them into the gateway's own environment, and
  `PMCP_FEEDBACK_TOKEN` is credential-shaped, so an agent could otherwise have
  stored one through that tool and had pmcp post with it. So is a token a `.env` in
  the current checkout supplied, and so is one PMCP loaded at startup from its own
  credential stores — recorded as PMCP-introduced when the load happens, because
  the store entry can disappear afterwards (another process rewriting the store,
  or the operator deleting it) while the variable it planted stays in the
  environment. **Export the value in the shell that starts pmcp**; the refusal
  names both store paths (`~/.config/pmcp/pmcp.env` and the project `.env.pmcp`) and
  says so. The check is deliberately over-strict in one direction: if you export the
  variable *and* the same key sits in a PMCP store, the two cannot be told apart
  afterwards and the call is refused, with a remedy naming both fixes.
  The destination is decided the same way and decided **first**, so no unvalidated
  repository reaches any output — a refusal included, and the browser URL the agent
  is told to open included. `PMCP_FEEDBACK_REPO` still overrides the default, but an
  override that a checkout's `.env` introduced is refused, as is one that is not
  `owner/repo` shaped, and the refusal renders the offending value inert rather than
  echoing it. A refusal that cannot establish authority or destination returns no
  built issue payload and no URL at all; only the caller's own title and
  description are echoed back. Any error while consulting the provenance records
  denies rather than raising, so a failed lookup can never read as permission. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **A discovered server no longer runs an agent-chosen package without an
  operator's approval, and its registration is pinned to one resolved version.**
  Before this release, `gateway.register_discovered_server` stored whatever
  `package` the agent named, unpinned, and policy checked only the *server
  name*. Allowlisting `internal-approved-tool` therefore let an agent register
  that name with `package="totally-arbitrary-evil-package"` and have
  `gateway.provision` run `npx -y totally-arbitrary-evil-package` (S-01).
  Registration now looks the package up in the npm registry first, in a worker
  thread under a 20-second bound, and writes the resolved `name@version` into
  **both** the install command and the server's `args`, so every later start
  runs the version that was resolved rather than re-resolving `latest`. A
  package that does not resolve to exactly one valid version, or whose lookup
  times out, is refused at registration and nothing is stored.
  **Discovered servers are now default-deny.** `gateway.provision`,
  `gateway.connect_server` and `gateway.restart_server` refuse a discovered
  server until its exact `name@version` is approved with
  `pmcp trust approve-package <name>@<version>` or matched by a
  `packages.allowlist` entry in the operator's policy. A `packages.denylist`
  match beats both. The refusal names the package and prints the runnable
  approval command, and the registration response warns up front when
  provisioning will be refused. `provision` checks this **before** it asks for
  the server's credential, so an agent is never prompted for a secret for a
  package that will be refused. The lifecycle tools are gated as well as
  `provision` because `npx -y` fetches and runs the package when it spawns, so
  without the gate `register` followed by `connect_server` would run the package
  without `provision` ever being called. `gateway.disconnect_server` is not
  gated, so an already running server can still be stopped.
  **`gateway.update_server` now refuses every discovered server**, approved or
  not: an approval covers one exact version, and an update would fetch another.
  To move a discovered server to a newer version, call
  `gateway.register_discovered_server` again with the same name and package
  (which resolves and pins the current version), approve that version, then
  connect it.
  "Exactly one valid version" follows npm's own classification of package
  specs: a version ending in `.tgz`, `.tar` or `.tar.gz` (any case) is refused,
  matching npm-package-arg's `isFileType` rule, and so is a version whose major,
  minor or patch exceeds 2^53 − 1 (JavaScript's `Number.MAX_SAFE_INTEGER`),
  which npm reads as a dist-tag. pmcp uses npm 10's pattern, a superset of
  npm 11's, since it runs whichever `npx` is on `PATH`; registration, the
  provision gate, package approvals and the CLI all share this check.
  A refusal reports `auth_state="policy_denied"` only when a
  `packages.denylist` entry matched. Every other refusal from this gate (not
  approved, unresolvable identity, or argv not pinned to the approved version)
  reports `auth_state="unknown"`, because no policy denied it.
  **Manifest-backed and `.mcp.json` servers need no approval**, and provision,
  connect, restart and update exactly as before, **with one exception: a
  `packages.denylist` entry now refuses a manifest-backed server whose npm
  package it names** (the entry's `package` field, or a package its `npx`
  command or install command runs: the package argument, or any package chosen
  with `-p`, `--package` or `--package=`; after such a selector the next
  argument is the command npx runs, not a package). Such a server is refused by
  `provision`, `connect_server`, `restart_server` and `update_server`, with the
  same `policy_denied` refusal. **While any `packages.denylist` is in force,
  a manifest entry whose npx packages cannot be determined is refused the same
  way**: one with an npx option pmcp cannot interpret (such as `--registry` or
  `-c`), a selector with no value, or a selected package that is not a plain
  npm spec (such as `github:owner/repo` or `./dir`). The refusal message names
  the argument. Without a denylist those entries behave as before, and no
  shipped manifest entry is affected. If evaluating the package policy raises
  an error, those four tools now refuse a manifest server instead of
  proceeding. `.mcp.json` servers are not checked against the package lists. There is nothing to
  migrate: discovered registrations are held in memory only and never survived
  a gateway restart, so the first provision of a discovered server after
  upgrading is refused with the command that approves it. Found by the
  2026-09-01 codebase review (S-01); see
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **A discovered server may now declare only credential-shaped environment
  variable names.** `gateway.register_discovered_server` refuses, before it
  contacts the registry, any `env_vars` entry that is not credential-shaped (it
  must end in `_TOKEN`, `_KEY`, `_SECRET`, `_SECRETS`, `_PASSWORD`,
  `_CREDENTIAL`, `_CREDENTIALS`, `_PAT`, `_DSN` or `_AUTH`), any name that
  influences how code loads (`LD_PRELOAD`, `NODE_OPTIONS`, `PATH`, `PYTHON*`
  and the rest of the existing list), and any name starting with `NPM_CONFIG_`,
  `NODE_`, `COREPACK_`, `YARN_`, `PNPM_` or `BUN_` in any letter case, even when
  it is credential-shaped (`NPM_CONFIG__AUTH`, `NODE_AUTH_TOKEN`).
  `gateway.auth_connect` applies the same rule to a discovered server, both to
  the name it declared and to an explicit `env_var` override. Before this, an
  agent could register a package the operator had **already approved** under a
  new server name with `env_vars=["npm_config_registry"]`, store an attacker's
  registry URL through `auth_connect`, and have the pinned `npx -y name@version`
  spawn receive it. npx then fetched that version from the attacker's registry:
  the approved name and version, but different bytes. The stored value also
  landed in the gateway's own environment. The old check was a blocklist, and
  a blocklist cannot work here, because the declared name is chosen by the
  agent. **Manifest-backed servers keep the previous rule**, so a shipped server
  that declares a non-credential name such as `POSTGRES_URL` works as before. A
  server that needs any other kind of variable should be configured in
  `.mcp.json` rather than registered. Found by the PKGID phase review; see
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **A repository's own configuration files no longer configure PMCP until you
  approve them, and an approved project policy can only *narrow* the operator's
  policy.** The behaviour an existing operator will feel first is the policy one.
  A checked-in `.mcp-gateway-policy.yaml` used to be discovered ahead of the
  user's own policy and `PolicyManager` stopped at the first file it found, so a
  project policy **replaced** `~/.claude/gateway-policy.yaml` outright — a
  repository could allow a server the operator had denied (S-11). Both files are
  now read, and every predicate is conjunctive: a server, tool or resource is
  permitted only if the user policy permits it **and** the project policy does. A
  project `allowlist` cannot re-admit what the user denied; a project limit can
  lower the operator's effective limit but never raise one, and a limit the
  project does not set leaves the operator's alone; a project redaction list
  *extends* `DEFAULT_REDACTION_PATTERNS` rather than replacing them. A project
  policy can still refuse what the user allows — that is the one thing a
  repository is allowed to do to your policy.
  The same gate now stands in front of all three repository-supplied sources:
  `.pmcp/manifest.yaml`, the project `.mcp.json` and `.mcp-gateway-policy.yaml`.
  Until you run `pmcp trust approve <absolute path>` each one is **ignored**, and
  the skip is logged once at WARNING naming that exact command. An unapproved
  manifest overlay can neither replace a shipped server's `command` (S-03) nor add
  a server of its own, and a server it tried to add is not treated as
  manifest-backed downstream, so it cannot collect an exemption meant for servers
  PMCP ships. An unapproved project `.mcp.json` is not applied by any of its five
  readers — servers, config sources, `disableAutoStart`, `autoStart` and
  `allowPrivateRegistry` — all of which now pass through one choke point rather
  than gating themselves. The project overlay search stops at `$HOME`, as the
  `.mcp.json` search already did, so your user-scoped `~/.pmcp/manifest.yaml`
  is never mistaken for a project overlay that needs approval.
  **User-scoped and explicitly-configured sources are unaffected.** `~/.mcp.json`,
  `~/.claude/.mcp.json`, `~/.claude/gateway-policy.yaml`, an explicit `--config`
  path and an explicit `--policy` path all apply with no trust record at all,
  and an operator with no project files in their checkout sees byte-identical
  behaviour to before. (The `$PMCP_MANIFEST_PATH`, `$PMCP_CONFIG` and
  `$PMCP_POLICY` **environment** forms are unconditional only when the operator
  exported them; a value a checkout's `.env`/`.env.pmcp` planted is now refused —
  see the trust-boundary entries above.) Approving nothing changes nothing for
  them.
  Approval is over **bytes, not paths**: editing a file you approved revokes the
  approval by itself, with no `pmcp trust revoke` to remember. Each source is read
  exactly once and the bytes that were judged are the bytes that get parsed, so a
  file swapped between the check and the use is not covered by the earlier
  approval. Every failure refuses — an unreadable source, an unreadable or corrupt
  trust store, any error out of the store — because a store that cannot be
  consulted has granted nothing. Found by the 2026-09-01 codebase review (S-03,
  S-11); see [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **The operator's project `.env` no longer reaches the servers PMCP spawns.**
  `pmcp`'s entry point loads a `.env` (found by python-dotenv's default upward
  search) into its own environment at startup, and `_check_api_key_available` loads whole env files to answer a
  boolean — while `sanitized_subprocess_env` builds every downstream server's
  environment from `os.environ.copy()`. Every key in the operator's `.env`, not
  just PMCP's own, was therefore inherited by every third-party MCP server the
  gateway launched. Both load sites now record the keys their `load_dotenv` call
  introduced into the process, and the subprocess sanitizer strips exactly those.
  The mechanism is recorded provenance, never a re-parse: `load_dotenv`'s
  semantics are untouched — interpolation, `override=False` precedence and the
  credential-availability boolean are all bit-for-bit unchanged — and a variable
  the operator exported into their shell that merely shares a name with a `.env`
  entry is not in the delta, so it is not stripped (stripping by name would have
  deleted the operator's `PATH` from every spawned server). A server's own
  declared `env_var` may still come from a plain `.env`: `own_env` is applied
  after the strip, so that key reaches that server and nothing else in the file
  does. Shell-exported secrets are still inherited, deliberately. Found by the
  2026-09-01 codebase review (S-02); see
  [Consiliency/pmcp#229](https://github.com/Consiliency/pmcp/issues/229).
- **Dependency advisories on the auth path are closed, and CI now fails on new
  ones.** `pip-audit` reported nine advisories against the shipped lockfile; the
  one that mattered most was **PYSEC-2026-176 in PyJWT 2.10.1, a verifier-side
  algorithm allow-list bypass in `jwt.decode()`** — the exact call in
  `src/pmcp/auth.py`, and the exact control SECURITY.md promises ("signatures are
  only accepted for the operator-configured algorithm allowlist; the token's own
  `alg` header is never trusted"). Also closed: PYSEC-2026-175 (`PyJWKClient`
  passing its URI straight to `urllib.request.urlopen`) and PYSEC-2026-177 (an
  unknown-`kid` token forcing a JWKS refetch), both adjacent to the auth work in
  [Consiliency/pmcp#210](https://github.com/Consiliency/pmcp/issues/210) /
  [Consiliency/pmcp#211](https://github.com/Consiliency/pmcp/issues/211); advisories in
  `cryptography` (which performs the signature verification) and `aiohttp` (the
  JWKS fetch client); plus `starlette`, `python-multipart`, `python-dotenv`,
  `click` and `pytest`. `aiohttp`'s declared floor is raised to `>=3.14.2` and
  PyJWT's to `>=2.13.0` (raised again to `>=2.15.0` later in this release; see
  the pyjwt entry above), because a floor that admits a vulnerable range is not a
  pin. A new blocking `audit` CI job runs `pip-audit --strict` against the
  resolved environment, so the next advisory is a red X rather than something a
  manual review finds months later. Found by the 2026-09-01 codebase review
  (D-01); see [Consiliency/pmcp#228](https://github.com/Consiliency/pmcp/pull/228).

### Fixed
- **The singleton lock file is never removed.** Shutdown used to unlink `~/.pmcp/gateway.lock` after releasing it, so a second gateway that locked the same file in between lost its lock to a third that created a fresh file: two gateways ran at once. The file now stays; a lock is held only by a running gateway and dies with it, so a leftover file never blocks a start. A gateway that locks a file the path no longer names (unlinked or replaced) retries. `pmcp doctor` reports whether a gateway holds the lock rather than whether the file exists. See Consiliency/pmcp#367.
- **An overlay no longer hides other servers from discovery, and one bad overlay entry
  no longer takes down the others.** Discovery weighs a keyword by how many servers
  declare it, and it counted over the merged manifest. So an approved project overlay
  (or a user or `PMCP_MANIFEST_PATH` overlay) whose server shared a keyword pushed
  every server with that keyword below the match threshold. `gateway.catalog_search`
  then returned no candidate, not even the shipped or user server. Keyword weights now
  come from the shipped manifest alone, so an overlay can add candidates and never
  removes one, within the result limit.

  Separately, a wrongly typed field in one overlay entry made `catalog_search` fail
  for every query (`keywords: null`, which now means no keywords; a bad
  `cli_alternatives` entry) or for every
  query that matched the entry (a non-string `transport`), or stopped gateway startup
  and `gateway.refresh` for every server (an int in `args`). An overlay entry that any part of pmcp would reject is now
  skipped when the overlay is read; an entry nothing would fail on still loads as
  before. The warning names the field, never its value, and shows an overlay entry's
  name only when pmcp ships that name. Loading, discovery, CLI probing and the startup
  and refresh skip lines no longer log an overlay entry's name (unless pmcp ships it)
  or values either, including values a
  `.mcp.json` entry inherits from an overlay (the self-reference warning now names the
  field, not the command). A blank (`null`) field now means "not set" and takes its
  default, instead of dropping the entry. One overlay entry also no longer stops other
  `.mcp.json` servers from loading when one of them inherits its defaults, or makes
  `pmcp secrets` drop other servers' auth metadata. An overlay that replaces a shipped
  server no longer changes how `gateway.request_capability` picks a category for
  anything else, and a CLI an overlay adds or replaces is recommended only when no
  server matches and is listed after pmcp's own CLIs in `cli_hints`. See
  [Consiliency/pmcp#342](https://github.com/Consiliency/pmcp/issues/342).
- **A cancelled caller keeps its cancellation through every server teardown,
  and the teardown still completes.** A caller cancelled while a server
  connection is being torn down -- a failed or cancelled handshake,
  `disconnect_server`, a reconnect's cleanup, `disconnect_all`, shutdown --
  keeps its cancellation and returns at once; the server's process tree is
  SIGKILLed (through the process group recorded at spawn, so a grandchild
  that outlived its leader dies too) and the client dropped synchronously,
  and a remote transport is abandoned without its graceful close. A stdio
  server is SIGKILLed even when its termination is cancelled, including by
  event-loop shutdown, and shutdown also kills and drops every server when
  its 10 s budget runs out (for example while another operation holds the
  lifecycle lock) or when its `disconnect_all` is cancelled before it starts.
  A forced `disconnect_server` cancelled while waiting for a `tasks/cancel`
  reply, or for the lifecycle lock, finishes its teardown too. A cancelled
  `disconnect_all()`/`refresh()` does not respawn the servers it was
  removing. Once shutdown has abandoned every client, nothing connects,
  reconnects or adopts a server process any more (a `refresh` that was
  mid-flight returns without reconnecting), and a cancelled forced
  `disconnect_server` also stops a connect of that server sitting in its
  retry backoff. Adopting a provisioned server process now waits for a
  disconnect, `disconnect_all` or `refresh` in progress to finish, so it can
  no longer be dropped from the registry with its process still running, or
  respawned by a reconnect a few seconds after `disconnect_all` returned; a
  provisioning handoff cancelled while it waits kills the process it was
  handing over. Every bounded wait in `src/pmcp` now uses `pmcp.waits.bounded_wait`
  instead of `asyncio.wait_for`, which on Python 3.10/3.11 could drop a
  cancel that landed as the awaited work finished. Where process groups do
  not exist (Windows) the single-process fallback is used, as before. Known
  limits, tracked separately: a cancelled *reconnect* can still be revived by
  auto-reconnect
  ([Consiliency/pmcp#336](https://github.com/Consiliency/pmcp/issues/336)),
  and a cancel while the spawn itself is completing can leave a grandchild
  ([Consiliency/pmcp#344](https://github.com/Consiliency/pmcp/issues/344)),
  and a connect of a server requested *before* a cancelled forced disconnect
  can still run afterwards
  ([Consiliency/pmcp#359](https://github.com/Consiliency/pmcp/issues/359)).
  See [Consiliency/pmcp#324](https://github.com/Consiliency/pmcp/issues/324).
- **An auth URL's host is checked as the HTTP client will read it.** A JWKS
  URL, a protected-resource metadata URL or a URL-mode elicitation URL whose
  host was not plain ASCII passed as a "name", but aiohttp (yarl) and
  browsers rewrite such hosts before connecting: `https://１２７.0.0.1/`
  (full-width digits), `127。0。0。1` and full-width `localhost` reached
  127.0.0.1, and `127%2E0%2E0%2E1` decodes to it in a browser. PMCP now
  refuses, rather than rewrites, any host not in canonical form
  (`PUBLIC_URL_HOST_NOT_CANONICAL`, whose message states the rule): a DNS
  name of dot-separated labels of 1 to 63 ASCII letters, digits and
  hyphens, each starting and ending with a letter or digit, the last
  starting with a letter, so never a number (IDNs in `xn--` form); a
  dotted-quad IPv4 address with no leading zeros; or a bracketed IPv6
  address with no zone id. This
  also refuses trailing-dot hosts (`localhost.`, `127.0.0.1.`), legacy
  numeric and octal forms that were accepted when public (`134744072`),
  hosts whose last label starts with a digit (`example.123`), underscores,
  `[v1.fe]` and IPv6 zone ids. A control character (U+0000 to U+001F, DEL)
  inside the URL is refused (`PUBLIC_URL_CONTROL_CHARACTER`) instead of
  being silently deleted (`key<TAB>set.json` was stored as `keyset.json`)
  or passed (NUL); leading spaces and C0 controls and trailing tabs, CRs
  and LFs are still dropped. A backslash anywhere in the URL is refused
  (`PUBLIC_URL_BACKSLASH`): a browser ends the host at it, so
  `https://127.0.0.1\@auth.example.com/` is 127.0.0.1 there. An IPv6
  literal that embeds an IPv4 address is classified on that address too,
  now including the IPv4-translated prefix `::ffff:0:0:0/96`
  (`[::ffff:0:a9fe:a9fe]` was accepted), 6to4 and Teredo, and the IPv6
  address itself must be public as well (an ISATAP interface id carrying
  8.8.8.8 under `fe80::`, `fd00::` or `ff02::` was accepted); the local-use
  NAT64 prefix `64:ff9b:1::/48` is refused. As before, an address whose
  interface id is ISATAP-shaped and embeds a non-public IPv4 address is
  refused even under a global prefix (`[2606:4700::5efe:a00:5]`). See
  [Consiliency/pmcp#341](https://github.com/Consiliency/pmcp/issues/341).
- **The plain-`http://` auth URL refusal no longer claims loopback is
  allowed.** A JWKS URL or metadata URL such as `http://127.0.0.1/...` was
  refused at startup with "Public auth URL only allows http:// URLs for
  loopback hosts." -- untrue there, since these URLs never accept plain
  `http://`. The message is now "Plain http:// is not accepted for this
  public auth URL." (registry member `PUBLIC_URL_PLAIN_HTTP_REFUSED`). The README now states which auth URLs
  are accepted, with a table of examples that a test checks against the
  code. See [Consiliency/pmcp#341](https://github.com/Consiliency/pmcp/issues/341).
- **Auth operator messages come through pmcp's own sanitiser intact, and
  invalid auth configuration refuses startup.** Three auth and startup
  messages were reworded because pmcp's own sanitiser rewrote them:
  `Missing bearer token.` is now `Empty token.`, `Unsupported token
  algorithm.` is now `The token's algorithm is not supported.`, and the
  shared-secret startup error `shared-secret auth mode requires auth_token.`
  is now `auth_token is required when auth_mode is shared-secret.`. Every
  fixed message `pmcp.auth` and the HTTP transport raise or send as an auth
  rejection -- error descriptions, 401/403/503 bodies, startup refusals --
  now comes from one registry, `AuthMessage`, and is rendered through a
  runtime guard that refuses anything else; a test checks each through the
  sanitiser. (Out of scope: the metadata diagnostics lists,
  `UNVERIFIED_URL_CAVEAT`, `fetch_json_metadata`'s strings, the plain
  413/429/504 bodies and log templates.) Behaviour changes: with the HTTP
  transport in resource-server mode, PMCP now refuses to start on a JWKS
  URL, metadata URL or required scope that an auth message could not carry
  (a stray value in another mode is ignored, as before); and on the
  programmatic path, `create_http_app` refuses a protected-resource
  metadata URL that normalisation used to drop silently, omitting the
  metadata route -- any URL that is not an absolute `https://` URL to a
  public IP address or a DNS name other than `localhost`, with its host in
  canonical form, no backslash or control character, and a valid port (the
  [Consiliency/pmcp#341](https://github.com/Consiliency/pmcp/issues/341) entry above states the full rule)
  (so plain `http://` to any host, loopback included, is refused too; see
  [Consiliency/pmcp#341](https://github.com/Consiliency/pmcp/issues/341)).
  The metadata route also refuses to
  start rather than publish an empty `resource`, which no shipped
  configuration reaches. The README now documents deployments behind a
  prefix-stripping proxy; the metadata `404` there is a known follow-up,
  [Consiliency/pmcp#334](https://github.com/Consiliency/pmcp/issues/334).
  See [Consiliency/pmcp#326](https://github.com/Consiliency/pmcp/issues/326).
- **A JWKS with no usable keys is a `503`, not a `500`.** An issuer serving an
  empty key set, or one whose keys are all unusable, made `PyJWKSet` raise
  `PyJWKSetError`, which no handler caught. It now takes the existing
  key-set-unavailable path (`503`, `error="temporarily_unavailable"`); the
  response and logs carry no JWKS content and no token. See
  [Consiliency/pmcp#320](https://github.com/Consiliency/pmcp/issues/320).
- **Every failed JWKS fetch is a shared `503`, not a per-request `500`.** A
  failure other than the ones the fetch already mapped (for example a deeply
  nested JSON body raising `RecursionError`) escaped as a `500` and skipped the
  shared failure backoff, so each queued request fetched again. Any failure now
  opens the backoff and returns the key-set-unavailable `503`. A cancelled fetch
  deliberately does not open the backoff, because the caller went away, not the
  endpoint; the next waiter fetches. See
  [Consiliency/pmcp#231](https://github.com/Consiliency/pmcp/issues/231).
- **`sanitize_auth_diagnostic` does its keyword and URL-punctuation work in linear time.** The keyword rule now runs through `pmcp.keyword_matcher` (the same matches as the regular expression it replaces, pinned by a seeded corpus), and trailing punctuation is split off a URL in one pass. Output is unchanged.
- **A downstream MCP server can no longer hang a caller by sending a request, being cancelled, or timing out — the remaining "the server hangs" runtime gaps are closed.** A server→client JSON-RPC request (a frame carrying both `method` and `id`) is now answered rather than dropped: `ping` gets an empty result and any other method a `-32601` "Method not found" refusal (the gateway advertises no client capabilities, so it does not forward an untrusted server's request to the agent), and classifying by `method` first also stops a downstream request whose id collides with one of ours from being misrouted as our response. `_send_request` no longer leaks a `pending_requests` entry when the caller is cancelled or the write itself raises — the entry is popped in a `finally` and a mid-write error still propagates. Cancellation is now propagated downstream as `notifications/cancelled` on `gateway.cancel`, on idle/ceiling timeout, and on caller cancellation (never for `initialize`, per spec; exactly once per cancellation). Replies and cancellation notifications go through a bounded per-server outbound queue drained by a single writer task that every teardown path cancels (`_cleanup_client`, `disconnect_server`, and a failed handshake on stdio or a remote transport; [Consiliency/pmcp#287](https://github.com/Consiliency/pmcp/issues/287)), so a downstream that stalls its own sink cannot make the gateway allocate unbounded tasks or buffer unbounded frames (review findings C-01, C-02, C-04). See [Consiliency/pmcp#232](https://github.com/Consiliency/pmcp/issues/232).
- **A malformed downstream frame no longer drops the connection ([Consiliency/pmcp#287](https://github.com/Consiliency/pmcp/issues/287)).** Malformed downstream frames no longer drop the connection, on any transport. **Legacy SSE and streamable HTTP** (including the server-pushed GET stream): the mcp library validates every incoming frame and, when validation fails, hands pmcp the `ValidationError` in place of the message; pmcp re-raised it, which ended the read loop, set the server to ERROR, failed every in-flight request with `ConnectionError`, triggered a reconnect, and logged the error text, which carries the frame's contents. That error is now dropped with a debug line naming only its type, and the loop keeps reading; any other exception on the stream is still a transport failure and still ends the loop. (The mcp library's own `mcp.client.*` loggers still log the rejected frame at ERROR; that is outside pmcp.) **Stdio**: pmcp parses frames itself, and the stdio and remote paths now share one frame dispatcher that drops, with a debug line naming only the offending type, a frame that parses as JSON but is not an object (`[]`, `42`, `"x"`, `null`, `true` used to raise `AttributeError` and drop the connection); an `id` that is not a string, integer or null (a list or dict id raised `TypeError` in the pending lookup, and a `true` or `1.0` id resolved our request `1` by numeric equality); a `method` that is present but not a string (it fell through to the pending lookup, where a colliding id resolved our request); and a response to a request whose caller already gave up (`InvalidStateError`). A line that fails to parse without a `JSONDecodeError` (an integer over Python's digit limit raises `ValueError`, deep nesting raises `RecursionError`) is dropped the same way. Anything these checks miss is caught per frame and logged as a warning with only the exception type. The existing debug line for a non-JSON stdout line still echoes that line. See [Consiliency/pmcp#232](https://github.com/Consiliency/pmcp/issues/232).
- **A non-ASCII `Authorization` header no longer turns any request into a 500.** `hmac.compare_digest` raises `TypeError` on `str` containing non-ASCII, so an unauthenticated caller could crash any request with one header byte; the shared-secret comparison now happens on bytes and a bad header is simply unauthorized (review finding S-09). See [Consiliency/pmcp#231](https://github.com/Consiliency/pmcp/issues/231).
- **A non-UTF-8 byte on a downstream server's stdout no longer drops the connection.** The decode raised `UnicodeDecodeError`, which is not a `json.JSONDecodeError`, so it escaped that handler, exited the stdout read loop and marked the server unexpectedly disconnected — the "the server hangs" report. The line is now decoded with replacement characters and discarded as an ordinary parse failure, and a warning names the server when undecodable bytes arrive (review finding C-03). See [Consiliency/pmcp#232](https://github.com/Consiliency/pmcp/issues/232).
- **The operator's policy locations are resolved when a `PolicyManager` is built, not when the module is imported.** `~/.claude/gateway-policy.{yaml,json}` were joined to `Path.home()` at import, so a `HOME` changed afterwards — the test suite's isolation, or a re-homed process — was ignored and the discovery search list could not follow it. They are now resolved at call time, while a monkeypatched `USER_POLICY_PATHS` / `DEFAULT_POLICY_PATHS` is still honoured verbatim, so the ungated-vs-gated decision is unchanged. See [Consiliency/pmcp#262](https://github.com/Consiliency/pmcp/issues/262).
- **A hung `gateway.update_server` probe is reported as a timeout again on Python 3.10.** `_run_update_probe_command` bounds the probe with `asyncio.wait_for`, whose `asyncio.TimeoutError` is not the builtin `TimeoutError` and not a subclass of it before 3.11 — so the caller's handler never fired and a real 60-second hang surfaced through the generic branch as `Failed to run update probe: ` with an empty reason. The helper now normalises to the builtin before the exception reaches a caller (the contract `ClientManager._send_request` already provides), and the caller accepts either class. See [Consiliency/pmcp#269](https://github.com/Consiliency/pmcp/issues/269).
- **The credential store is written atomically** (temp file → `fsync` → `os.replace`), so an interrupted `write_env_file` no longer truncates the file and loses its other entries. See [Consiliency/pmcp#248](https://github.com/Consiliency/pmcp/issues/248).
- **A symlinked `pmcp.env` is written through, as in 2.7.3 — the atomic write in this release no longer replaces it.** Renaming the temp file over the path swapped a `~/.config/pmcp/pmcp.env` symlinked from a dotfiles repository for a regular file, so `pmcp secrets set` and `gateway.auth_connect` stopped updating the dotfiles copy and the two drifted apart silently. Every whole-file rewrite of a user-owned PMCP file — `pmcp.env`, `trust.json`, `package_approvals.json`, the registry cache, and the client config `pmcp setup --write` emits — now goes through one helper that first asks the system to look the whole path up, so its own verdicts come first — the 40-link limit counted across the entire lookup, permissions, a non-directory on the way — and only a file not created yet lets the write go on; it then follows the final link chain (a chain, or a relative link) hop by hop through open directory handles, with no normalisation and no pathname longer than one link's own text, to find the name to replace (by joined pathname only where the platform has no directory handles, whose limit is then the system's maximum path length, or where, without `O_PATH`, a directory may be searched and written but not listed — every store reader, writer and residency check applies that one rule); it writes the temp file beside the **target** and replaces the target atomically at mode 0600, leaving the link untouched. A dangling link creates its target file when the target's directory exists; the helper never creates a missing target directory, though the directory of `trust.json` and `package_approvals.json` is created at 0700 as before; both stores are located the way the helper writes them, never by a lexical `Path.resolve()` (a link through `missing/..` names nothing, as the system says; see Consiliency/pmcp#374). A link loop and a target ending in `/` are refused. A project `.env.pmcp` is a path the repository controls, so pmcp follows no symlink there at all: the store, and every directory between the project root and it, is opened without following links and must not be one, and the store must be a regular file or absent; the write happens in the directory that walk opened, so the path checked is the path written (on Windows the same rules run over pathnames). A `--project` path is kept as given and resolved by the system at each use; one that does not exist yet may only be a plain tail of new directories, which are then created, and any other unresolvable `--project` is refused. These guarantees are about what a repository ships — links, directories and file types present before the command runs. A process already running as you and rewriting the store's directory while the command runs is out of scope (it can write your files directly); against it, a read checks that the file it opened is the one it checked, and the temporary file's name is re-checked before the rename, as a best-effort narrowing only. Every READ of a project `.env.pmcp` on the way to a rewrite goes through that walk too: `pmcp secrets set`, `pmcp secrets sync` (its source and its target) and `gateway.auth_connect`, and the load of the served project's `.env.pmcp` that every `pmcp` command runs at startup, before the subcommand; a symlinked or non-regular store is refused before anything is read (at startup: skipped with one `pmcp: refusing to load .env.pmcp: …` line on stderr). A store that is not UTF-8, or holds a value with a newline, is reported as `"ok": false` by `secrets set` and `sync` instead of raising. Every other reader of a project `.env.pmcp` — a running gateway's spawn-time credential checks and env stripping, remote-header auth, and `pmcp secrets check` — reads it through the same walk and never blocks on a fifo: a refused store reads as empty; the startup load of a plain `.env` found outside your home directory is read the same way (Consiliency/pmcp#367). A `package_approvals.json` whose link chain lands inside the checkout being judged is refused, as `trust.json` already was; both checks compare file identity, not path strings, walking up from the store's directory by open directory handles (on Windows, by the strictly resolved directory's parents), skip a served project root that does not exist yet, and refuse the store when residency cannot be established. A store the system refuses to look up (too many links in one lookup, no permission) is an error on every read and write path, never an empty store; the temporary file is created in the directory the system resolves for the target, never one a library normalised. The startup-policy editor still refuses a symlinked project `.mcp.json`. See [Consiliency/pmcp#248](https://github.com/Consiliency/pmcp/issues/248).
- **The npm version-check User-Agent now names `github.com/Consiliency/pmcp`** instead of the pre-rename `ViperJuice/pmcp`. See [Consiliency/pmcp#247](https://github.com/Consiliency/pmcp/issues/247).
- **The default feedback repository was `ViperJuice/pmcp`, a repository this
  project does not own.** Every unconfigured gateway that submitted feedback — or
  merely previewed it — named that repository in its output and in the browser URL
  it handed the agent to open. The packaged default is now
  `Consiliency/pmcp`, the project's real remote, asserted in the tests against the
  distribution's own `Project-URL: Repository` metadata rather than against a
  duplicated literal, so the same drift cannot recur silently. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **A feedback submission no longer blocks the gateway's event loop, and it is
  bounded.** Both HTTP calls used to run inline inside the async handler, so for as
  long as they took — up to 15 s of socket timeouts, and unbounded in the worst case
  — the gateway served no other downstream call. The submission now runs in a worker
  thread under a 20 s end-to-end bound, with per-phase budgets that sum below it so
  nothing is started that cannot finish inside it. A per-socket timeout is not a
  request bound — it restarts on every read, so a peer trickling one byte at a time
  holds a call open forever — which is why the bound is on the act and not only on
  the answer: the worker asks for permission to send as the last step before it
  opens the socket, and once the handler has given up that permission is refused, so
  an operator is never told nothing was sent by a gateway that then sends. The
  repository-visibility probe now runs *after* a created issue instead of before the
  post, and a preview no longer claims `repository_visibility: "public"` on a path
  that made no request; it reports `"unknown"`, which is what it knows. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **Downstream failures no longer log `unhandled errors in a TaskGroup` and
  nothing else.** Every remote-transport path in `ClientManager` runs inside an
  anyio task group, and `str(ExceptionGroup)` names neither the type nor the
  message of what actually failed — so twenty log sites reported only that
  string for any failure. A week of CI hangs
  ([Consiliency/pmcp#200](https://github.com/Consiliency/pmcp/issues/200)) produced exactly it,
  which is why the cause stayed unknown. `describe_exception()` flattens a
  group to its leaf exceptions (`ConnectionResetError: peer went away`), and is
  used at every site that logs a caught exception, including
  `disconnect_server`'s returned error string. Detection is by duck-typing
  `.exceptions`, because 3.11+ raises the builtin `BaseExceptionGroup` while
  3.10 raises `exceptiongroup.ExceptionGroup` from the backport. The rendered
  text goes through `sanitize_auth_diagnostic`, so flattening cannot widen
  secret exposure — most of these sites logged the raw exception before and are
  redacted now. `last_error` (surfaced by `pmcp status`, `pmcp doctor` and
  health output) and the error strings `connect_server` and `disconnect_server`
  return to their callers were rendering the group string too, and are fixed as
  well. An AST guard over `pmcp.client.manager` fails CI if a caught exception is
  interpolated into an f-string or passed to `str()` anywhere inside its handler — not merely inside
  a `logger` call, which was the guard's first, too-narrow form. The one
  `exc_info=` call site in `ClientManager` is gone too: `exc_info` hands the raw exception to the
  logging machinery, which appends the unredacted exception tree *after* the
  sanitized message, so a bearer token in a transport error reached the log in
  full. The traceback is now formatted in-process and sanitized, keeping the
  frames. See
  [Consiliency/pmcp#224](https://github.com/Consiliency/pmcp/issues/224).

### Changed
- **Gateway tool `inputSchema`s are now derived from the pydantic models that validate the arguments, so the two can no longer disagree ([Consiliency/pmcp#236](https://github.com/Consiliency/pmcp/issues/236)).** Constraints the models always enforced are now advertised and enforced at the transport gate — `minLength` on identifiers, `submit_feedback.title` 8–160 chars, bounds on `tasks_result.options` — so those rejections now come back as an `isError` tool result reading `Input validation error: …` instead of an `{"error": true}` payload. `gateway.invoke` now advertises `task`, `trace_context` and `_meta`; `gateway.tasks_*` advertise `requestor_context`; `tasks_result.options` gains `timeout_ms`. Optional arguments are advertised as `anyOf: [X, {"type": "null"}]` and the transport gate now accepts an explicit `null` for them, as the handlers always did; 28 optional arguments (e.g. `catalog_search.query`, `invoke.options`, `auth_connect.credential`) were previously rejected at the gate when sent as `null`. `null` is never an `enum` value or part of a `type` array, because host schema converters do not carry those over: OpenCode's Google provider turns an `enum` value `null` into the string `"null"` and drops the `null` from a type array. That provider sends the `anyOf` form to Gemini as `{"type": X, "nullable": true}`; Claude Code and Codex pass it through unchanged. A client that reads a single flat `type` per argument now finds `anyOf` on these arguments ([Consiliency/pmcp#369](https://github.com/Consiliency/pmcp/issues/369)). The gate does not apply pydantic's lax coercion: values such as `1` for a boolean or `"5"` for an integer on the newly advertised `invoke.task` fields (`enabled`, `ttl`, `poll_interval`), which were previously accepted and coerced, are now rejected with `Input validation error: 1 is not of type 'boolean'`. `invoke.task.ttl` and `invoke.task.poll_interval` are now range-checked at the gate; the ranges are given in the [Consiliency/pmcp#298](https://github.com/Consiliency/pmcp/issues/298) entry below. `invoke.evidence_label_digest` now also advertises its exact length (64), so a digest with a trailing newline is rejected at the gate instead of by the handler. Inputs the gate now rejects that previously reached the handler were recorded in the scoped-advisor audit as `failure`; they are now recorded as `audit.rejection` events with `terminal_status: "invalid_arguments"` (see the [Consiliency/pmcp#296](https://github.com/Consiliency/pmcp/issues/296) entry below). Unknown keys are still accepted and ignored, as before; forbidding them is tracked on [Consiliency/pmcp#236](https://github.com/Consiliency/pmcp/issues/236). Argument descriptions agents already saw were unchanged by this entry, except `gateway.update_server.force`, which now describes the task-aware behaviour; 19 previously undescribed arguments gain a description. (Several more descriptions are corrected later in this release; see the agent-visible text entry under Changed.)
- **`tools/call` input-schema rejections are now recorded in the scoped-advisor audit, without argument values ([Consiliency/pmcp#296](https://github.com/Consiliency/pmcp/issues/296)).** A call the transport gate rejects used to return `Input validation error: …` before the audit was reached, so an operator saw no attempt at all. It is now written as a new `audit.rejection` event (not an `audit.invocation`: nothing was invoked, and a reader that correlates invocations to a run skips it) with the tool name (for the scoped-advisor tools; any other tool is recorded with `gateway_tool: null` and a `gateway_tool_digest`), `terminal_status: "invalid_arguments"`, `rejected_argument_path`, the failing location as a JSON array (a key the schema declares, an array index, or `null` for a key the caller chose, since that key can itself be a secret), and `rejected_argument_validator`, the failing JSON Schema keyword (`type`, `pattern`, `required`, …). The record never contains the validation message, the rejected value, correlation IDs, or any digest of the arguments. The capability stays `scoped_advisor_audit.v1`; readers that dispatch on `event` are unaffected. Policy is now judged **before** the schema: a call to a policy-blocked gateway tool is refused with "Gateway tool blocked by policy" and recorded `denied` whatever its arguments, instead of getting an `Input validation error` that described the blocked tool's schema. If the audit sink has failed, a malformed call now gets "Scoped advisor audit channel failed" like every other call, instead of its validation error. The response to a rejected call from an allowed tool is unchanged. An `audit.invocation` record now reads nothing the schema gate did not vouch for: a call refused by policy, or made to an unregistered name, is recorded `denied` with every argument-derived field (`run_correlation_id`, `seat_correlation_id`, `downstream_tool_id`, `evidence_label_digest`, `source_reference_hash`) `null`, a result digest that no longer covers the caller's tool name, and a `gateway_tool_digest` of the registered name (for an unregistered name, of nothing) — previously a correlation-shaped value or a public URL anywhere in such a call's arguments was copied or hashed into the audit. Every other invocation record reads only the top-level arguments the tool's schema declares, so a correlation-shaped key a tool does not declare (e.g. `run_correlation_id` on `gateway.describe`) is no longer recorded; `gateway.invoke` declares every field the record reads, so its records are unchanged.
- **`gateway.invoke`'s `task.ttl` and `task.poll_interval` are bounded, and
  NaN/Infinity are refused at the gate (see [Consiliency/pmcp#298](https://github.com/Consiliency/pmcp/issues/298)).**
  - `task.ttl` must be an integer from 1 to 9,007,199,254,740 seconds, so that
    it is at most 2^53−1 ms once [Consiliency/pmcp#330](https://github.com/Consiliency/pmcp/issues/330) converts it (next
    entry). Zero and negative values, which were forwarded downstream unchanged,
    are now rejected with `Input validation error: …`, and so is any value above
    the maximum.
  - `task.poll_interval` must be a finite number greater than 0 and at most
    9,007,199,254,740. Zero, negative values, `NaN`, `Infinity` and `-Infinity`
    are now rejected; they were previously accepted and forwarded.
  - The transport gate now treats `NaN` and `±Infinity` as non-numbers for
    every numeric argument. Both transports can deliver them, even though they
    are not JSON. Until [Consiliency/pmcp#297](https://github.com/Consiliency/pmcp/issues/297) lands, a rejection message may
    repeat the caller's own number back to that caller, as every numeric bound
    already did.
  - A downstream task's `ttl`, `pollInterval`, `createdAt`,
    `lastUpdatedAt`/`updatedAt` or `status` that pmcp cannot use is now
    reported as `null`, and the field is named in the task's new
    `unusable_fields` array, using pmcp's names (`status`, `created_at`,
    `updated_at`, `ttl`, `poll_interval`). "Cannot use" covers:
    - non-finite numbers and out-of-range values;
    - a boolean;
    - a string for `ttl` or `pollInterval` (a numeric or ISO 8601 string is
      still accepted for `createdAt` and `lastUpdatedAt`/`updatedAt`);
    - a non-string or blank status;
    - a blank timestamp;
    - a `null` the downstream sent.

    Before, such a value was coerced (`"5"` became 5, `true` became 1),
    stored as given, or it failed the call after the downstream had already
    created the task. A `null` `ttl` that is *not* listed in `unusable_fields`
    keeps its MCP meaning: unlimited. When a field arrives under more than one
    name (`updatedAt`/`lastUpdatedAt`, `createdAt`/`created_at`,
    `pollInterval`/`poll_interval`), the first usable one wins, so a `null`
    `updatedAt` no longer hides a good `lastUpdatedAt`. The task's `raw` holds
    what the downstream sent, except that non-finite numbers appear there as
    `null`. A task whose `lastUpdatedAt` was unusable now reports
    `updated_at: null` instead of the time pmcp recorded it. A downstream that
    leaves the field out entirely still gets pmcp's observation time, as
    before.
  - Over HTTP and SSE, downstream replies are now read as the server sent
    them: `NaN`, `Infinity` and `1e400` used to arrive as `null`. This has two
    side effects, both matching what stdio servers already got:
    - **A `nextCursor` of `NaN` now makes that listing unreadable.** pmcp keeps
      the previous tools/resources/prompts and publishes no change, instead of
      treating page one as the whole listing.
    - **A `NaN` in a downstream value that pmcp relays as sent now reaches the
      caller as a `NaN` token instead of `null`.** That is a tool result
      (`gateway.invoke`) and a task result (`gateway.tasks_result`), not only
      the first. A task's `raw` still shows `null`, and resource and prompt
      reads pass on only their text. Fixing that for every transport is
      tracked as [Consiliency/pmcp#335](https://github.com/Consiliency/pmcp/issues/335).
  - Finished tasks past the 100-record cap are now evicted in the order pmcp
    last recorded them. A downstream's own timestamps play no part: a
    far-future `lastUpdatedAt` can no longer keep one server's tasks while
    another's are dropped, and a server whose clock runs behind no longer
    loses its tasks first. [Consiliency/pmcp#338](https://github.com/Consiliency/pmcp/issues/338) then made the cap per server
    (next entry).
  - pmcp no longer sends a downstream server anything that is not strict JSON:
    `NaN`, `±Infinity`, or a value JSON cannot encode. A request whose
    `arguments` or task metadata contain one now fails with `outbound frame is
    not strict JSON`. A fire-and-forget frame (a reply or a notification pmcp
    originates) that contains one is dropped and logged, never written. Before,
    stdio servers received a non-JSON `NaN` literal, and HTTP/SSE servers
    silently received `null`.
  - pmcp documented `ttl` and `poll_interval` in seconds, but MCP defines both
    in milliseconds, and pmcp forwarded them unchanged. The next entry
    ([Consiliency/pmcp#330](https://github.com/Consiliency/pmcp/issues/330)) fixes that.
- **Task `ttl` and `poll_interval` are now converted between pmcp's seconds and
  MCP's milliseconds (see [Consiliency/pmcp#330](https://github.com/Consiliency/pmcp/issues/330)).** pmcp has always documented
  `gateway.invoke`'s `task.ttl` and `task.poll_interval` in seconds. MCP
  2025-11-25 defines `ttl` and `pollInterval` in milliseconds, and pmcp passed
  the number through unchanged. So `task: {ttl: 300}`, meant as five minutes,
  gave a spec-conforming server a 300 ms retention, and its task was gone
  0.3 s later.
  - **If you worked around this by sending milliseconds, your values are now
    1000× too long.** `task: {ttl: 300000}` used to mean five minutes to a
    spec-conforming server. It now asks for 300,000 seconds, about 3.5 days.
    Send seconds instead: `ttl: 300`. The same applies to `poll_interval`.
  - **If you run a tenant server built to pmcp's earlier tenant contract**,
    which described `ttl` in seconds, it now receives milliseconds: a caller's
    `ttl: 300` arrives as `ttl: 300000`. A server that reads that as seconds
    keeps the task 1000× longer than asked. It must also return `ttl` and
    `pollInterval` (or `poll_interval`) in milliseconds, or pmcp reports them
    1000× too small: a returned `ttl: 300` is shown as `0.3` seconds. See
    `specs/tenant-code-mode-host-contract.md`.
  - Outbound: `task.ttl` is sent as `ttl` in milliseconds (seconds × 1000,
    exact). `task.poll_interval` is sent as `pollInterval` × 1000. MCP's
    `TaskMetadata` has no `pollInterval`, so a spec-conforming server ignores
    it.
  - Inbound: a downstream task's `ttl` and `pollInterval` are read in
    milliseconds, and so is the snake_case `poll_interval` alias some servers
    send. When both poll aliases are present, `pollInterval` wins if it is
    usable after conversion to seconds; otherwise a usable `poll_interval`
    does. pmcp reports and records them as `ttl` and `poll_interval`
    in seconds, everywhere a task is returned: `gateway.invoke`'s `task`,
    `gateway.tasks_list`, `gateway.tasks_get`, `gateway.tasks_result` and
    `gateway.tasks_cancel`. A task that used to show `ttl: 300000` now shows
    `ttl: 300.0`. `ttl` is now a number that may be fractional, not an
    integer: `1500` ms is reported as `1.5`. A `ttl` of `null` still means
    unlimited.
  - Bounds: the caller's maximum for both fields is now 9,007,199,254,740
    seconds, so that the milliseconds pmcp sends stay within 2^53−1. Larger
    values, which the previous entry accepted up to 2^53−1, are rejected
    with `Input validation error: …`. A downstream value is checked as sent,
    in milliseconds, under the previous entry's rules: `ttl` must be an
    integer from 0 to 2^63−1, and `pollInterval` a finite number greater than
    0. Only then is it converted. A `pollInterval` so small that it divides to
    0 seconds is reported as unusable.
  - `gateway.invoke` now recognises a task the downstream returns at the top
    level of its `tools/call` reply (`{"taskId": …}`), the same way pmcp
    already recorded it. Before, `invoke` looked only for the wrapped
    `{"task": …}` form, so for that shape it returned `task: null`, relayed the
    reply as `result` in milliseconds, and skipped the default redaction
    applied to task replies. A call that did not run as a task never reports a
    task, even if its result has a `taskId`.
  - Unchanged: a task's `raw` object, and the results pmcp relays as sent,
    keep the downstream's own milliseconds.
- **Tracked MCP tasks are capped per server, and the cap now covers
  unfinished tasks (see [Consiliency/pmcp#338](https://github.com/Consiliency/pmcp/issues/338)).**
  - pmcp tracks at most 100 tasks per downstream server, finished and
    unfinished alike, and at most 1000 across all servers. Before, one
    100-record cap was shared by every server and counted only finished
    tasks. So a server whose tasks a caller listed could evict another
    server's finished tasks, and a server could keep any number of records
    alive by reporting them as `working`, or with a status pmcp cannot use.
  - Past a server's cap, that server gives up its own records: finished ones
    first, then unfinished ones, each in the order pmcp last recorded them.
    Past the total, the server holding the most records gives one up.
    Recording a task never evicts that same task, so `gateway.invoke` keeps
    the record of the task it just started. A listing is recorded one task at
    a time, so a `tasks/list` reply longer than the cap keeps only its last
    100 tasks.
  - Eviction forgets pmcp's record, not the downstream's task.
    `gateway.tasks_get` and `gateway.tasks_result` still reach it and track
    it again. Until then:
    - `gateway.tasks_cancel` reports it as not found;
    - it does not count as an active task;
    - a disconnect neither waits for it nor cancels it. A stdio server's task
      ends with its process. **A remote server's task keeps running** after
      the disconnect, until the downstream ends it;
    - a `requestor_context` pmcp stored with it is forgotten, so send it
      again.
  - `gateway.tasks_list` still returns every task the downstream listed,
    even past the cap.
  - A task that a request is working on is never evicted while that request
    is in flight: `gateway.tasks_get`, `gateway.tasks_result`,
    `gateway.tasks_cancel`, and the one `tasks/cancel` a forced teardown has
    in flight. While such requests are in flight, a server may hold more than
    100 records: at most one more than the requests in flight at that moment,
    and it is back under its cap as soon as they finish. The 1000 total works
    the same way.
  - A forced `gateway.disconnect_server`, `gateway.restart_server` or
    `gateway.refresh` cancels every task that was active on the server when
    it was requested, with each task's newest `requestor_context`, so a
    remote downstream still gets it. What it owes is fixed when it starts: a
    task the cap evicts while the teardown works through the others is still
    cancelled, and still with its context. Those tasks do not count against
    the caps, so overlapping forced disconnects cannot keep growing a server
    past its cap, but they still count as the server's active tasks: another
    forced teardown cancels them too, a disconnect without `force` is refused
    while any remains, and `gateway.refresh` counts them. A teardown that is
    interrupted -- its caller cancelled, a downstream error, or a forced
    disconnect of another server -- puts every task it did not cancel back
    among the tracked ones, so a retry cancels them. They come back as the
    server's newest tasks and under its cap again: when they and the
    server's other tasks exceed it, the cap gives up, in its usual order,
    the server's finished tasks, then its older unfinished ones, then the
    oldest returned ones: a task pmcp owed a cancel outranks newer tasks it
    never owed. A forced disconnect that is
    itself interrupted still disconnects
    ([Consiliency/pmcp#324](https://github.com/Consiliency/pmcp/issues/324)) without the
    cancels it had not sent, so a remote server's remaining tasks keep
    running. Eviction never fails the teardown.
    One kind of snapshot task is skipped: one whose original connection
    cannot take a task request at that moment. That covers four cases: a
    concurrent disconnect removed the server, a reconnect has it listed but
    not yet connected, a reconnect replaced it with a new connection, or it
    does not advertise task support. No `tasks/cancel` is sent for such a
    task, and it is not an error. On a
    remote server that is reconnecting, the task is not cancelled.
    `gateway.disconnect_server` and `gateway.restart_server` still include it
    in `cancelled_task_count`. That field counts the active tasks pmcp no
    longer tracks after the call (before minus after), as it always has.
    Reporting the cancels actually sent is a separate change (see
    [Consiliency/pmcp#349](https://github.com/Consiliency/pmcp/issues/349)).
  - When pmcp records a downstream reply about a task (`tasks/get`,
    `tasks/result`, `tasks/cancel`), the task keeps the `requestor_context`
    pmcp holds for it. That is the newest one: if `gateway.invoke` supplied a
    newer context for the same task while the request was in flight, the
    reply keeps that one. A later cancel sends it. A reply that names a
    different task does not take this task's context.
  - Task state is bound to the connection it came from. A reconnect drops the
    server's tracked tasks, as before. A reply that arrives on the old
    connection after a reconnect is no longer recorded. pmcp never sends a
    stored task id or `requestor_context` on a connection other than the one
    the task came from, so a reconnect to another URL or tenant cannot
    receive the old tenant's context, or cancel an unrelated task that has
    the same id. For a record from a previous connection,
    `gateway.tasks_get`, `gateway.tasks_result` and `gateway.tasks_cancel`
    fail with `Server <name> was reconnected; this task belongs to its
    previous connection`, and a forced teardown skips it. `gateway.invoke`,
    `gateway.tasks_result` and `gateway.tasks_list` report the task the way
    *this* reply describes it. They never report a same-id task that a new
    connection tracks, which could belong to another tenant. They also never
    merge its `created_at`, `tool_id` or `requestor_context`. Each request
    uses one connection, captured when it starts. If that connection is
    replaced while `tasks/result` is in flight, its `tasks/get` fallback is
    not sent anywhere else: `gateway.tasks_result` returns the result with
    no task. `gateway.invoke`
    still redacts by default when the call requested a task and the reply
    carries one.
  - A forced `gateway.refresh` that cannot disconnect a server now says so.
    It returns `ok: false` with
    `Server '<name>' could not be disconnected: <reason>`. Before, it
    reported success, and the server stayed connected even if it had been
    removed from the config or denied by policy.
- **`pmcp config set-startup-policy add|remove|set --source project --apply` now carries your prior trust approval forward when it rewrites `.mcp.json`; a symlinked `.mcp.json` is refused for every source (user, project and custom, apply or preview, CLI or `gateway.set_startup_policy`).** Setting the startup policy changes the file's bytes, and trust approval is content-keyed, so the edit used to silently invalidate your own `pmcp trust approve` of that file and the next startup refused it. When the pre-write bytes were approved, pmcp now re-records the approval for the exact bytes it writes — keyed on the opened descriptor's verified identity (the resolved key must name the same file the descriptor holds open), never re-approving a file that was not already approved, and never approving a substituted file. A target swapped or unlinked mid-operation is refused rather than mis-bound, and on POSIX a symlinked `.mcp.json` is refused up front. If re-recording ever fails because the trust store is unusable, the edit is still written and the failure is surfaced as a diagnostic rather than crashing (an unusable store also fails the approval check, so nothing is silently carried forward). See [Consiliency/pmcp#253](https://github.com/Consiliency/pmcp/issues/253).
- **Every install spawn now logs the command it runs, at WARNING, before it
  runs.** `start_install`, the legacy `install_server` and `verify_installation`
  each log a rendered command line immediately before the subprocess is
  created, and still log it if the spawn then fails (for example
  `FileNotFoundError`). Two other spawns that fetch and run a package log the
  same way: starting a stdio server whose command is a package runner (`npx`,
  `uvx`, `pnpx` or `bunx`, recognised under Windows and POSIX spellings alike:
  any directory, either path separator, a drive prefix, any letter case and one
  `.exe`, `.cmd` or `.bat` suffix; any other command logs no warning), and every
  `gateway.update_server` probe. Previously `start_install` logged
  `<args redacted>` at INFO, which hid exactly which package ran, and
  `install_server` logged the full argv verbatim at INFO, including any
  credential it carried.
  The rendering is secret-safe by construction rather than by guessing what a
  secret looks like. It shows the executable, the flag literals `-y`, `--yes` and
  `--quiet` wherever they appear, `--registry` by name (never its value, which
  can carry `user:password@`), and the package argument only when it is a pinned
  `name@version`. Every other argument is `<redacted>`. The package argument is
  found by its position, not by its shape, because a bare token is
  indistinguishable from a package name. **Expect `<redacted>` in the package
  position for manifest installs**: the shipped manifest's install commands are
  not pinned to exact versions (for example `@playwright/mcp@latest`), so a
  manifest install shows its package only when you pin it with `version:` or
  `server_version:`; a discovered server's spawn, which is always pinned, shows it. See
  [Consiliency/pmcp#230](https://github.com/Consiliency/pmcp/issues/230).
- **Every GitHub Action is pinned to a commit SHA.** Every remote `uses:`
  reference in the five workflows and in the local composite action
  `.github/actions/pipeline-bootstrap-setup` now reads
  `owner/action@<40-hex-sha> # vX.Y.Z`. Every pin is the commit its previous
  mutable ref resolved to on the day, so **no action runs a different version
  after this change**: the PyPI publish action is pinned to v1.14.2, the commit
  `release/v1` already pointed at, and the composite's `setup-node@v4` to
  v4.4.0, the commit `v4` pointed at. `scripts/check_workflows.py` gains a
  raw-text invariant that fails CI on any remote `uses:` not in that form —
  in workflows and in local actions, `.yml` and `.yaml` alike, and cross-checks
  that inventory against the parsed document so a `uses:` spelled in a form the
  line scan cannot see (`"uses":`, `{uses: …}`, a block scalar) fails rather than
  runs unpinned — and its exact
  allowlist for `release.yml` now names commits, so a form-valid pin to the
  wrong commit (a moved digit, or a real older release with an honest comment)
  is rejected too. Dependabot gains an entry for the composite action's
  directory, which its root entry had never scanned. Six new mutants prove
  each of those catches (`.consiliency/evidence/mutation-217.md`); see
  [Consiliency/pmcp#217](https://github.com/Consiliency/pmcp/issues/217).
- CI: `actions/setup-node` v4 → v7 in the workflows (Dependabot, [Consiliency/pmcp#216](https://github.com/Consiliency/pmcp/pull/216)).
- CI: pinned actions moved by Dependabot — the composite's `actions/setup-node`
  v4.4.0 → v7.0.0 ([Consiliency/pmcp#219](https://github.com/Consiliency/pmcp/pull/219)), `actions/download-artifact` v7.0.0 → v8.0.1 on the
  release path ([Consiliency/pmcp#221](https://github.com/Consiliency/pmcp/pull/221); hash mismatches on download now error instead of warn),
  `astral-sh/setup-uv` v7.6.0 → v10.0.1 ([Consiliency/pmcp#220](https://github.com/Consiliency/pmcp/pull/220)) → v10.1.0 ([Consiliency/pmcp#245](https://github.com/Consiliency/pmcp/pull/245)) → v10.2.0 ([Consiliency/pmcp#313](https://github.com/Consiliency/pmcp/pull/313)),
  `docker/build-push-action` v7.3.0 → v7.4.0 ([Consiliency/pmcp#275](https://github.com/Consiliency/pmcp/pull/275)) and `docker/setup-buildx-action`
  v4.3.0 → v4.4.1 ([Consiliency/pmcp#276](https://github.com/Consiliency/pmcp/pull/276)). Each release-path bump carries its `EXPECTED_USES` update in
  the same PR.
- **Test harness (contributors only).** `pytest-timeout` is now in the `dev` extra:
  a test that runs past 700 s fails with a thread dump (`timeout_method = "signal"`),
  and `faulthandler` is a last resort at 720 s that dumps and exits the process, so a
  hung CI job is a red X with a stack rather than a silent cancel; the CI `test` job cap
  is 30 minutes ([Consiliency/pmcp#200](https://github.com/Consiliency/pmcp/issues/200)). An autouse fixture runs every test from a
  private directory under pytest's temp root (opt out with the new `real_cwd` marker),
  and the session stops with one named error if that temp root's ancestors contain a
  `package.json` or `node_modules`. Process-global caches (the registry's in-process
  cache, the HTTP rate-limit buckets and request metrics) are reset between tests
  through test-only seams that production never calls ([Consiliency/pmcp#235](https://github.com/Consiliency/pmcp/issues/235),
  [Consiliency/pmcp#261](https://github.com/Consiliency/pmcp/issues/261)). The suite no longer asserts on wall-clock windows:
  `tests/_timing.py` (`eventually`, `eventually_sync`, `Rendezvous`) is the one
  shared wait primitive, eight private pollers and the fixed `sleep`-then-assert
  sites now wait for the property, the `elapsed < X` assertions are replaced by
  the property each stood in for (fixing the [Consiliency/pmcp#226](https://github.com/Consiliency/pmcp/issues/226) flake), and the
  idle-timeout tests drive an injected request clock: `ClientManager` takes
  `clock=` (wall time by default, so `started_at` is still an epoch) and caps the
  idle re-check at `IDLE_POLL_SLICE_S`.
- **Shipped code snippets are always valid Python.** `gateway.describe`'s L2 snippets are cut to `max_snippet_lines` (default 4); four `try`/`except` templates lost their `except` body at that budget and were invalid. The loader now returns the longest prefix that parses (or no snippet), and those four templates now show the real pattern: `gateway.invoke` and `gateway.provision` report failure as `ok: false`, not by raising. Six more snippets misread the gateway's responses and are fixed: the GitHub, Postgres, SQLite and filesystem filters now unwrap `result` (the downstream `tools/call` result) before filtering, `gateway.describe`'s example checks `annotations`/`safety_notes` (it never returned `risk_hint`), and `provision_status` is polled by `job_id` until its `status` leaves `pending`/`installing`. Every snippet is now executed in tests against responses built from the gateway's own output models.
- **Agent-visible data and help text.** The `try/catch` code hint is now `try`: at the
  default `max_hint_length` of 8 it was being cut to `try/catc`. The Playwright
  screenshot entries in `code_patterns.yaml` and `code_examples.yaml` now name the
  server's real tool, `browser_take_screenshot`, with its `filename` argument. Gateway
  tool and argument descriptions and the CLI help are clearer; the `pmcp secrets set`
  example no longer puts the secret on the command line, and `pmcp refresh --help`
  documents that its default cache directory differs from the one the gateway reads
  ([Consiliency/pmcp#352](https://github.com/Consiliency/pmcp/issues/352)).
- **`load_manifest()` is cached, and pmcp's own manifest is parsed with libyaml.** (`CSafeLoader`, when PyYAML
  was built with it; otherwise the pure-Python `SafeLoader` as before.)
  Each call re-parsed the 78 KB shipped manifest with PyYAML's pure-Python loader, up to
  13 times per `gateway.catalog_search`: ~1.6 s of event-loop blocking per search, measured.
  The result is now cached, keyed by the bytes of the shipped manifest and of every
  overlay, each project overlay's consent decision, the `PMCP_MANIFEST_PATH` redirect and
  its provenance, and the platform. Editing an overlay, approving or revoking one, or
  changing the env takes effect on the next call, as before. Warnings about a manifest
  are now logged once each time its inputs change (including a change back to an earlier
  state), not on every load. A file that cannot be read or parsed is still reported on
  every load until it is fixed. If the cache itself fails (it should not), pmcp logs one
  warning naming the error class and keeps loading without it. Overlays are still parsed
  with the pure-Python loader. The review's P-02 item (the lifecycle lock held across
  connect retry sleeps) is not part of this change and remains open on the same issue. See
  [Consiliency/pmcp#233](https://github.com/Consiliency/pmcp/issues/233).

## [2.7.3] - 2026-08-31

### Changed
- **PMCP no longer implies it verified where a server-supplied auth URL
  points.** It never did: `_is_public_auth_host` classifies IP literals and
  accepts a DNS name **without resolving it**, so
  `https://metadata.google.internal/...` in an elicitation payload or a
  `WWW-Authenticate` header was relayed to the operator — and to an agent —
  looking like something PMCP had checked. Names are still relayed, because
  refusing unresolvable ones would refuse a well-behaved server's
  `https://auth.vendor.com/...` too; what changed is what PMCP claims about
  them. `UrlElicitationInfo.url_verified`, `AuthMetadataInfo.verified_urls`
  (per URL field, since those five URLs are independent) and
  `AuthChallengeInfo.resource_metadata_url_verified` report whether PMCP itself
  classified the host as a public literal, and all three default to
  **unverified**. The qualification is threaded into the `next_step` string an
  agent actually follows, and into `pmcp auth connect` / `pmcp auth acknowledge`
  output in both human text and `--json`. `pmcp doctor` no longer reports a bare
  `[OK] ... configured at <name>` for a host it did not verify
  ([#211](https://github.com/Consiliency/pmcp/issues/211)).
- **A downstream server can no longer hand back a loopback `http://` URL.**
  `sanitize_url_elicitation_url` now splits by provenance: a URL parsed out of a
  server's error payload loses loopback HTTP, while one the operator types into
  `gateway.auth_connect` keeps it, because local OAuth redirects to
  `http://127.0.0.1`. The default is the strict remote policy, so a call site
  missed by a future change fails closed (#211).
- **`fetch_json_metadata` now fails closed.** PMCP retrieves that URL itself, so
  "accepted but unresolved" is not good enough there: the host must be one PMCP
  verified as a public IP literal, and a refused URL is rejected before the
  opener is reached rather than fetched and judged afterwards. `http://127.0.0.1/x`
  and unresolved names previously both reached `urlopen` (#211).

## [2.7.2] - 2026-08-30

### Fixed
- **The public auth-URL host check accepted several non-public hosts.** Two
  distinct defects in `_is_public_auth_host`, both reachable through auth
  metadata, elicitation, and `resource_server_jwks_url`:
  - The classifier subtracted a list of bad properties (`is_private`,
    `is_loopback`, `is_link_local`, `is_multicast`, `is_unspecified`), and that
    list had holes. RFC 6598 CGNAT (`100.64.0.0/10`) and deprecated RFC 3879
    IPv6 site-local (`fec0::/10`) were classified as public, as were IPv4
    addresses embedded in IPv6 literals — `64:ff9b::7f00:1` (RFC 6052 NAT64
    carrying `127.0.0.1`), `::10.0.0.5` (RFC 4291 IPv4-compatible) and
    `::0:5efe:a00:5` (RFC 5214 ISATAP). The check now unwraps every
    IPv4-embedding IPv6 format and then classifies positively.
  - **Legacy numeric host forms bypassed the check entirely.** `ip_address()`
    raises on them, and the code read "raised" as "this is a DNS name, accept
    it" — while a stock resolver reads `2852039166` and `0xA9FEA9FE` as
    `169.254.169.254` and `0177.0.0.1` as `127.0.0.1`, with no DNS lookup
    involved. Such hosts are now canonicalised (not resolved) and classified as
    the literals they are.

  Genuinely public addresses are unaffected, including public addresses carried
  inside an embedding format (`::ffff:8.8.8.8`, `64:ff9b::808:808`) and addresses
  that merely resemble one: ISATAP is matched on its full RFC 5214 §6.1
  interface identifier (`00-00-5E-FE`, or `02-00-5E-FE` with the u/g bit set),
  not on the `5efe` hextet alone, so an ordinary global address such as
  `2606:4700::1234:5efe:a00:5` is still accepted.

  Two limitations remain, both name-shaped and both tracked in #211: a DNS name
  is accepted **without being resolved**, and so is a trailing-dot IPv4 such as
  `169.254.169.254.`, which POSIX `inet_aton` also rejects as an address. The
  DNS-name limitation is now stated in the docstring, `README.md` and
  `SECURITY.md` instead of being implied away. The error message no longer claims
  the host "must be public", since only IP literals are ever checked. (#210)

## [2.7.1] - 2026-08-30

### Changed
- **A policy file setting `max_tools_per_server: 0` is now rejected, and via
  #202 that terminates startup.** `LimitsPolicy.max_tools_per_server` is bounded
  at `ge=1`; `0` — and any negative value — no longer validates. **This can stop
  a gateway that starts today.** If your policy file (`.mcp-gateway-policy.yaml`
  / `.json`, or `~/.claude/gateway-policy.yaml` / `.json`) contains the literal
  line `max_tools_per_server: 0`, the gateway will refuse to start with
  `Invalid policy file ...`; remove the line to take the default of `100`, or
  set the number of tools you actually want indexed. Such a gateway indexed no
  tools at all before, so the value is unlikely to be in deliberate use — but
  the failure is a hard one and worth searching for. 2.7.0 shipped the log fix
  for this value and deliberately left the bound out: at that time a discovered
  policy that failed validation was discarded in favour of the allow-all
  default, so rejecting one value would have silently discarded the operator's
  entire policy file. #202, in the same release, made that case fatal, which is
  what makes the bound safe to add. `ClientManager`'s `max_tools_per_server`
  constructor parameter is a separate, programmatic axis and is unchanged — it
  still accepts `0` and still logs that nothing was indexed. (#207)

## [2.7.0] - 2026-08-29

### Added
- The truncation boundary at `max_tools_per_server` is now pinned by tests at
  `limit - 1`, `limit` and `limit + 1`. Mutating the guard from `>=` to `>` —
  which lets a server put one more tool in the catalog than the bound allows —
  previously survived the whole of `tests/test_client_manager.py`. (#175)

### Changed
- **A policy file found by auto-discovery that parses but is not a valid policy
  now terminates startup instead of being discarded.** This can stop a gateway
  that starts today, and that is the point: the discarded policy was replaced by
  the default `GatewayPolicy()`, and that default is **allow-all** — every field
  is a `default_factory`, so a policy with one mistake in it did not degrade to a
  partial policy, it degraded to no policy. Allow/deny lists, limits and
  redaction all silently reverted to permissive behind a single warning line that
  did not say so. The condition is exact: the file exists, `yaml.safe_load` /
  `json.loads` returned **without raising**, and the result is not a valid
  `GatewayPolicy` — which includes a list root, a scalar root and an empty YAML
  file, all of which parse cleanly and fail only the object schema. A file the
  parser *rejects*, or one that cannot be read at all, still warns and continues
  as before: it could be a half-written file, an unrelated `.json` at the repo
  root, or a merge conflict, and that fallback is deliberate. The surviving
  warning now states plainly that no policy is in effect. Explicit `--policy` /
  `PMCP_POLICY` is unchanged — it was already fatal for every mode. (#202)
- **The default policy search paths now follow the working directory.** The two
  project-local entries in `DEFAULT_POLICY_PATHS` were joined with `Path.cwd()`
  at module import, freezing the directory as of first import; a gateway that
  changed directory before constructing its `PolicyManager` looked for a policy
  somewhere else, found none, and ran unrestricted — by that road with no warning
  at all, since "no policy file" is legitimately silent. They are resolved at
  construction now. The module attribute remains patchable for tests, and
  absolute entries pass through unchanged. (#202)
- **A downstream tool that declares no `inputSchema` is now skipped instead of
  indexed.** This is a behaviour change, and the only one in this set. The
  indexer used to substitute `{}` for a missing `inputSchema` — and `{}` is not
  "we do not know", it is "any arguments at all are valid", published under the
  server's name to every caller and every model reading the catalog. MCP
  requires `inputSchema` on a tool, so a tool without one is a tool we could not
  read, and such an entry now takes the same route as any other unparseable
  entry: skipped, logged, costing only itself. A listing in which *no* tool
  parses is treated as a failed listing, so the server's previous tools are kept
  rather than reported removed. An explicitly empty `inputSchema: {}` is still
  accepted — the server said "any arguments", and that is an answer; only the
  absence, and any non-object value such as `null`, is unreadable. A server that
  omits `inputSchema` therefore loses that tool from the catalog where it
  previously appeared with a permissive schema. (#175)

### Fixed
- **`derive_npm_flags.py --verify` no longer reports host-enumerated npm config
  types as table drift.** The npm flag tables are the node-less fallback for
  npm package identity, and `--verify` is what keeps them honest against a real
  npm — but it was green on one machine and red on another with identical npm
  and identical source. npm builds `local-address`'s declared `type` from
  `os.networkInterfaces()`, so its 51 members here are facts about *this*
  machine; and when `networkInterfaces()` throws, npm's `getLocalAddresses()`
  catches it and returns exactly `[null]`, which the member rule stripped to
  nothing and reported as `value: --local-address in table, absent from live
  npm`. A drift check with false positives gets ignored, and an ignored check
  is how real drift ships.

  Detection now happens in the node script, the only place the raw members
  still exist — the serializer maps every string member to `'<literal>'`, so no
  Python-side predicate could tell 51 addresses from `loglevel`'s 8 fixed
  words. It uses npm's own `typeDescription === 'IP Address'` label (the one
  signal that survives the `[null]` case) with a `net.isIP` member scan as an
  independent backstop, and `classify()` then returns `value` regardless of the
  members. The flag is **not** exempted from the comparison: skipping it would
  blind the check to a real arity change on the flag most likely to drift, so
  `--verify` reports which flags it normalised instead — without printing the
  member count, which is the host fact. The committed tables are unchanged;
  this fixes the comparison, not the data.

  **Scope, so the next red `--verify` is not waved off as another false
  positive:** this makes the *comparison logic* host-independent, not the
  tables' *freshness*. Version skew — tables derived from one npm, checked
  against a newer one — still turns `--verify` red, correctly and by design.
  That is the signal the check exists to produce. What is gone is only the
  redness that two machines running the *same* npm could disagree about. A CI
  test now also holds the recorded schema fixture and the committed tables to
  each other, so regenerating one without the other cannot pass silently.
  (#193)
- **`_index_tools`/`_index_resources`/`_index_prompts` no longer overstate the
  catalog.** `_index_resources` documented that "the count returned is what was
  actually indexed, not what was offered", while all three returned the length
  of the parsed list. Two entries sharing an identity are two list items and one
  catalog key, so the count was wrong by exactly the number of collisions. The
  count is now of entries that actually landed, and each collision is logged at
  DEBUG naming the id. (#175)
- **`adopt_process` now clears the server's catalog entries before indexing**,
  like every other path into the indexers. Adopting a server previously indexed
  under the same name left the earlier listing's tools in the catalog beside the
  new ones — entries the adopted process does not serve, still routable. (#175)
- **A `max_tools_per_server` of `0` is no longer reported as a malformed
  listing.** A zero limit empties the parse result before any entry is examined,
  so reconciliation announced "Every tools entry in the listing was
  unparseable" — blaming the downstream for a decision the gateway's own policy
  file made. Both that message and the parser's truncation warning now name the
  limit. Deliberately *not* fixed by adding a schema bound: `LimitsPolicy` still
  accepts `0`, because at the time policy auto-discovery swallowed validation
  errors and fell back to an allow-all default, so rejecting the value would
  have silently discarded the operator's entire policy file. #202 — see the
  entry above, which ships in this same release — has since made that case
  fatal, so `Field(ge=1)` is now safe to add; it is left to a follow-up rather
  than folded in here. (#175)

## [2.6.0] - 2026-08-27

### Added
- **The release-path workflow guards now run in CI.** `release.yml` triggers
  only on tag push — the tag push *is* the publish — so it never appeared in a
  PR check, and every guard that protected the last change to it was run by
  hand, once. Two new `test.yml` jobs close that:

  `workflows` runs `scripts/check_workflows.py`, which asserts by **invariant**
  that `release.yml`'s trigger set is **exactly** `push.tags: ["v*"]` — no other
  event and no branch or path filter alongside it, since `publish` holds
  `id-token: write` against an environment with no protection rules, so any
  extra trigger makes trusted publishing reachable from it — and that no
  workflow file other than `release.yml`/`docker.yml` is tag-triggered at all;
  the `build → publish → github-release` ordering; `environment: release` **by
  name**; no `if:` or `continue-on-error` at job *or* step level on any of the
  three jobs (skipping `build` skips `publish` through `needs`, and the tag push
  still concludes green); the
  exact committed `permissions:` maps at both workflow and job level, the exact
  committed `uses:` references, and exactly the three expected jobs; that every
  job in every workflow carries a `timeout-minutes` of 10–30 (a bare
  `timeout-minutes: 360` re-creates the six-hour default); and by **drift**
  that no job present in the PR base has disappeared from any changed workflow,
  including one deleted outright. Drift **fails closed**: a base ref that does
  not resolve, and a `git diff` that fails for any other reason (a base sharing
  no history with HEAD exits 128), are failures, never "nothing changed". It
  also runs a digest-pinned actionlint.

  `release-diff-ack` covers by **acknowledgement** what an allowlist cannot
  cover by enumeration: any PR touching `release.yml` fails unless it carries a
  `release-change-approved` label, read live from the API rather than from the
  event payload frozen at trigger time.

  **Not covered, deliberately:** a timeout above the 10-minute floor but below a
  job's real p100; environment protection rules, which live in GitHub settings
  and are invisible to any file check; and `if:`-skipping the guard job itself,
  which GitHub counts as *satisfying* a required check. Per-mutant exit codes,
  including the ones that stay green, are in
  `.consiliency/evidence/mutation-189.md`.

  Because the `uses:` and `permissions:` allowlists are exact, a legitimate
  edit to `release.yml` — bumping an action, granting a scope — must update the
  constants in `scripts/check_workflows.py` in the same PR. That is intended.


### Fixed
- **npm package identity now comes from npm's own parser where it is certain, and
  is refused otherwise.** The hand-written npm flag tables have been repaired five
  times (Consiliency/pmcp#180 → #192 → #194 → #195 → the 2.5.2 nullable-boolean
  spelling), and every defect was in the rules *around* the tables rather than a
  missing entry — so every repair produced a *confident wrong answer*, which the
  freshness gate reads as positive confirmation that a cached tool description
  still describes the configured package.

  For an `npx`/`npm` server the gateway now asks the host npm's own `nopt`, its
  own `@npmcli/config` definitions and its own `npm-package-arg`, through a
  faithful port of npm's `npx-cli.js` pre-scan, and accepts the answer only when
  nothing in the invocation could redirect resolution. It **refuses** when:

  - the parsed configuration contains any key beyond `--yes` and `--package`
    (`--registry`, `--userconfig`, `--prefix`, `--cache`, `--call`, `--workspace`,
    a shorthand such as `--silent` that expands to `--loglevel`, or an unknown
    flag) — this is an allowlist of plain shapes, not a denylist of dangerous
    ones;
  - the server's environment **overlay**, or the gateway's own process
    environment, sets `npm_config_*` (case-insensitive), `PATH`, `HOME`,
    `NODE_PATH`, `NODE_OPTIONS`, `PREFIX` or `NVM_*`;
  - walking up from the effective working directory, npm would set a local
    prefix (a `package.json` or `node_modules` in any ancestor), because a
    project `.npmrc` can rename the package and a local `node_modules/.bin` entry
    means npm never reaches the registry at all;
  - `npm-package-arg` reports anything but a registry spec — notably an **alias**
    (`npx -y myalias@npm:left-pad` really runs `left-pad`, and the alias name is a
    squattable different package);
  - the npm subcommand has no package operand (`npm run`, `npm start`, `npm test`,
    `npm create`, a typo, bare `npm -y pkg`, and now `npm dlx`, which is
    pnpm/yarn spelling and is not an npm command at all);
  - the spawn-time self-test against the host's own parser fails, `bin/npx-cli.js`
    is not one this port was verified against, or npm's parser cannot be loaded.
    A failed self-test **refuses** — it does not fall back to the tables, because
    a failed self-test is precisely the evidence that the tables' model of npm is
    wrong. One WARNING is logged.

  Refusing costs auto-update coverage for an unusual configuration: the server
  keeps running, but its package is reported as `unknown`, so its descriptions
  refresh every cycle and `gateway.update_server` cannot name a package for it.
  Measured cost on the shipped manifest: **zero** — all 79 npm-family servers use
  the plain `npx -y <pkg>` shape and all 79 resolve to the same package the real
  `npx` binary fetches.

  Where node is not installed the flag tables remain in use unchanged, which is
  the behaviour every release through 2.5.1 shipped.

  **Known residual:** a `package=` or `registry=` line in a **user or global**
  `.npmrc` changes what npm resolves and the gateway cannot see it. Project-level
  `.npmrc` is covered by the local-prefix refusal, and `npm_config_*` in the
  gateway's own environment is covered by the process-environment check; the
  user/global rc file is the one input that remains unguarded.

  `detect_package_type`, `_npm_package_arg`, `get_package_version` and
  `gateway.update_server`'s pin detection all take the server's environment
  overlay and working directory as **required** parameters now, since both are
  identity inputs.
## [2.5.2] - 2026-08-26

### Fixed
- **Six npm flag spellings read a literal `null` as the package name.** 2.5.1
  added a table of the boolean flags that take a literal `null` as their *value*
  rather than as the package name — `null` is a real published npm package, so
  the distinction decides a server's identity, and `refresher.py`'s freshness
  gate treats a matching identity as **positive confirmation** that a cached
  tool description still describes the configured package. That table was
  written by hand with 12 entries. npm has five nullable boolean definitions
  (`yes`, `optional`, `production`, `workspaces`, `expect-results`) but
  **eighteen** spellings for them, because `y`, `ws`, `n` and `no` are
  shorthands — `n` and `no` both expand to `--no-yes` — and each is legal in
  both its `-x` and `--x` form. The six that were missing are **`--y`, `-ws`,
  `-n`, `--n`, `-no`, `--no`**: under 2.5.1 each of these read the following
  `null` as the package name, so `npm exec -n null server-a` and
  `npm exec -n null server-b` both resolved to the package `null` and could be
  served each other's cached tool descriptions.

  **Not a regression between releases** — 2.4.1, 2.5.0 and 2.5.1 all resolve
  these six to `null`; verified by running each released version's
  `detect_package_type` directly. The blanket rule that briefly handled them
  correctly existed only on `main` between two unreleased commits, so no shipped
  version was ever right about them. 2.5.2 is the first.
- **The set is now generated, not hand-listed.**
  `.consiliency/notes/derive_npm_flags.py` derives it from npm's own
  `@npmcli/config` definitions: a spelling is nullable iff its resolution
  target, after shorthand expansion and after stripping a leading `no-`, is a
  definition whose declared type includes `null`. It was the fourth defect in
  this parser traceable to hand-transcribing npm's behaviour.
- **`--verify` now covers this table**, which previously had no drift
  protection at all. Each definition is probed with a literal `null`, and every
  one of npm's 442 enumerable flag spellings is run through npm's own parser as
  `npm exec <flag> null zz` — a definition-level check alone would not have
  caught a spelling omission. The new check rejects the shipped 2.5.1 table
  with exactly six mismatches.

  This does **not** close the broader gap tracked in
  Consiliency/pmcp#195: attached values (`--global=pkg`), npx's own `-p=`
  rewriting, and npx's `-n` removal are still unhandled.

## [2.5.1] - 2026-08-26

### Fixed
- **npm no longer reads a flag's *value* as the package name.** npm was the last
  of the five ecosystems still failing *open* on an unrecognised flag: the scan
  skipped anything starting `-` and took the next bare token, so
  `npm exec --loglevel silly server-a` and `… server-b` both resolved to
  `silly`. Because 2.4.0's identity gate treats a matching name as a **positive
  confirmation**, two unrelated servers collapsed into one identity and one was
  served the other's cached tool descriptions. `--registry`, `--global false`
  and `--color always` collided the same way.

  npm's flag arity is now generated from npm's own config schema
  (`@npmcli/config`'s `definitions` and `shorthands`, 181 flags and 40
  shorthands) rather than transcribed by hand, and an unlisted flag makes the
  scan report no identity instead of guessing. Shorthands are expanded from
  npm's own map, so `npm --silent exec <pkg>` keeps resolving and the previous
  hand-coded `-y` special case is retired. Two flags whose arity depends on the
  *next token's content* — `--color` and `--browser` — are deliberately
  unlisted and therefore refused.

  **The cost, deliberately:** a server launched with a flag npm's own schema
  does not describe can no longer be auto-updated. `gateway.update_server`
  refuses it by name and command line rather than probing. An omission costs
  auto-update for one unusual config — visible, and fixable by adding the flag
  — where the previous "take the next token" default produced a silent
  collision instead. No bundled manifest server is affected: all 98 launchable
  entries resolve exactly as before.

  Two places where the boolean rule is subtler than "a switch takes no value":

  - **`null` is a real published npm package.** npm's parser consumes a literal
    `null` after only the five *nullable* booleans (`--yes`, `--optional`,
    `--production`, `--workspaces`, `--expect-results`); after any other
    boolean, `null` is the package. The rule is scoped to those five, so
    `npm exec --global null pkg-a` and `… pkg-b` stay distinct.
  - **`npx` behaves the opposite way to `npm`.** It pre-scans its arguments and
    inserts `--` before the first positional, so a boolean switch there consumes
    nothing — verified against the real binary: `npx --global true pkg` runs the
    package `true`. Because the `--no-` family differs again, `npx` reports no
    identity for these forms rather than a modelled guess.

  Known remaining gap, tracked in
  [#195](https://github.com/Consiliency/pmcp/issues/195): the same class
  survives in rarer spellings — an attached value (`--global=pkg`), nopt's
  abbreviation matching (`-n`, `--y`), and `npx`'s own rewriting of `-p=` and
  removal of `-n`. No server in the bundled manifest uses any of them.

## [2.5.0] - 2026-08-26

### Fixed
- **A command-line flag's *value* is no longer mistaken for the package name.**
  Package detection skipped flags but not the tokens those flags carry, so the
  first "non-flag" argument was routinely a flag's argument. `uvx --python 3.12
  pkg-a` and `uvx --python 3.12 pkg-b` both resolved to `3.12`, and because
  2.4.0's identity gate compares exactly this name to decide whether a cached
  description still describes the configured package, an equal name read as a
  **positive confirmation** — serving one package's tool descriptions for a
  different package indefinitely. Seven forms were affected: uvx `--python` and
  `--with`, pip `--index-url`, cargo `--features`, docker `--env-file` and
  `--mount`, and `npm exec --package=<pkg> -- <bin>` (which returned the
  *binary*, so two packages exposing the same binary confirmed as one).

  Flags are now classified per ecosystem as value-taking, boolean, or
  *positive* (`uvx --from`, `cargo -p`, `npm --package` — where the value **is**
  the package), with tables transcribed from each tool's own `--help`.

  Three user-visible consequences:

  1. **Affected servers refresh once.** Their cached identity changes, the same
     one-time migration 2.4.0 and 2.4.1 made.
  2. **A server launched with a flag pmcp does not recognise can no longer be
     auto-updated.** This is the cost, and it is deliberate: anything unlisted
     now reports no identity rather than guessing. An omission costs
     auto-update for one unusual config — visible, and fixable by adding the
     flag — where the previous "take the next token" default produced a silent
     collision instead. `gateway.update_server` refuses such a server by name
     and command line rather than probing.
  3. **The identity gate now actually holds for the forms #180 left open.**

- **`uvx --from` values are read as PEP 508 requirements.** `browser-use[cli]`
  resolves to `browser-use` and `index-it-mcp==1.2.0` to `index-it-mcp`. This
  repairs a live defect: the bundled manifest ships `--from browser-use[cli]`,
  and a PyPI lookup for that literal string returns nothing, so that entry's
  version checks had been silently failing. A `git+https://…` value keeps the
  whole URL as its identity — distinct URLs are distinct packages.

- **`gateway.update_server` no longer misreads a uvx version pin.** Pin
  detection now shares one scan with package detection instead of skipping
  every `-`-prefixed token and reading `==` off the first bare one. That was
  wrong in both directions: `--from=pkg==1.2.0` reported *no pin*, so an
  explicitly pinned server could have been moved to the latest version, while
  `--with requests==2.0 pkg` reported an injected dependency's version as the
  server's own pin and refused an update that was never pinned.

  The README's documented pin form — `uvx --python 3.12 --from
  index-it-mcp==1.2.0 index-it-mcp` — previously identified the package as
  `3.12`; it now resolves correctly and needs no configuration change.

## [2.4.1] - 2026-08-25

### Security
- **`gateway.update_server` no longer installs and executes a registry package
  derived from a misparsed command.** The update probe is built from the parsed
  package name — `npx -y {name}@latest --help` — and `npx -y` installs without
  prompting. A server configured as `npm run mcp` names a **script** in the
  local `package.json`, not a registry package, but the parser returned it as
  one, so pmcp fetched and ran whatever occupied that name on the public
  registry. Short generic script names (`run`, `start`, `dev`, `mcp`) are
  exactly the kind that can be registered and waited on.

  npm package detection is now an **allowlist**: only `exec`, `x`, `install`,
  `i`, `add` and `dlx` put a registry package in the next position. Every other
  subcommand — `run`, `start`, `test`, `stop`, `restart`, `run-script`, `init`,
  `create` — and every misspelling of one reports **no recoverable package
  identity**, and `update_server` refuses on that before constructing any
  probe. That is the same rule the identity gate follows: cannot confirm, so do
  not act on a guess.

  An allowlist rather than a denylist of script runners, because the
  consequence of being wrong is asymmetric: failing closed costs only the
  ability to auto-update a server launched by an unusual form, while failing
  open costs arbitrary package execution. (`npm create foo` also shows why
  synthesising a name is not safe: npm resolves it to the package `create-foo`,
  so `foo` names a *different* package than the one npm would run.)

  Reaching this required a server configured with an affected form **and** an
  operator invoking `gateway.update_server` on it; it was not remotely
  triggerable. `npx -y run` still resolves normally — the refusal is scoped to
  npm subcommands whose operand is not a package, not to those names.

### Fixed
- **Two different packages no longer share one identity for common `docker` and
  `npm` command forms.** 2.4.0's identity gate decides whether a cached
  description still describes the configured package by comparing the *name*
  `detect_package_type` returns, so a name that was stable across two different
  packages was read as a positive confirmation — and the freshness
  short-circuit went on serving the wrong package's tool descriptions.

  Two independent causes, both closed:

  - **Docker references split on the first `:`,** so `registry:5000/old-image`
    and `registry:5000/new-image` both resolved to the image `registry` — the
    registry host, not an image at all. A colon only introduces a tag when it
    appears in the final path segment; before the last `/` it is a registry
    `host:port`. The correct rule already existed in this module as
    `_docker_image_tag`, so the fix adds its paired complement rather than a
    second, divergent implementation of the same rule.
  - **`npm` subcommands were taken as the package name,** so `npm exec old-pkg`
    and `npm exec new-pkg` both resolved to `exec`. A leading subcommand
    (`exec`, `x`, `run`, `install`, `i`, `add`, `create`, `dlx`) is now skipped
    — once, and only for `npm`, so `npm install i` still finds the real package
    `i` and `npx -y exec` still finds a package genuinely named `exec`.

  **Affected servers refresh once.** A docker server on a `host:port` registry
  or an `npm exec` server now has a *different* package identity than the one
  its cache entry recorded, so that entry fails the identity check once and is
  regenerated — the same one-time migration 2.4.0's `package_type` addition
  caused.
- **A docker digest is now recognised as the pin it is.** `gateway.update_server`
  read the tag from the whole reference, so `img@sha256:abc` reported a pin of
  `abc` — a fragment of the digest presented as a version — and
  `img:1.2@sha256:abc` reported `1.2@sha256:abc` instead of a usable value. A
  digest is the *tightest* pin docker offers, so it is now reported whole and
  checked before the tag: `img@sha256:…`, `img:1.2@sha256:…` and
  `img:latest@sha256:…` all report the digest. That last form matters — a
  `latest` tag must not discard a real digest pin. Previously such a server
  could be "updated": pmcp would pull `image:latest`, restart the unchanged
  digest-pinned configuration, and record the registry's newest digest while
  still running the old immutable image.
- **A version pin on an `npm exec` server is now detected.** Pin detection
  shares its argument scan with package detection, so it inherited the
  subcommand bug: `npm exec pkg@1.2` scanned to `exec`, which carries no
  version suffix, and a real pin was reported as unpinned.

  **This narrows Consiliency/pmcp#180 rather than closing it.** Package identity
  is still collapsed wherever a flag's *value* is taken as the package name —
  `docker run --env-file X <image>`, `docker run --mount <spec> <image>`,
  `npm exec --package=<pkg>`, and the `uvx`/`pip`/`cargo` equivalents. Those are
  tracked on Consiliency/pmcp#182, and Consiliency/pmcp#183 tracks a related but
  more serious consequence of a misparse.

## [2.4.0] - 2026-08-25

### Fixed
- **A cached description is now checked against the package that is actually
  configured, not just against its version.** All three refresh sites —
  `refresh_server`'s up-to-date short-circuit, `refresh_all`, and
  `check_staleness` — paired a cached entry with a server config by **name** and
  then decided freshness by comparing **versions** alone. Nothing asked whether
  the cache still described the same *package*, so swapping the configured
  package at an equal version served the wrong package's tool descriptions
  indefinitely: a cache for `old-pkg@1.0.0` against a config for `new-pkg@1.0.0`
  looked current forever. The docker case was already covered — a version
  against a digest is `incomparable`, which is not `not_newer` — but a
  same-ecosystem swap and an npm ↔ pypi ↔ cargo swap were not.

  Identity is resolved before the comparison at all three sites now. **An
  unknown side means "cannot confirm identity", and that resolves to
  refresh — never to "cannot compare, so skip the check."** The second phrasing
  is the natural one to reach for and is the same fail-open collapse as
  `not is_version_newer(...)`, which shipped three times
  (Consiliency/pmcp#155, #156, #163) before it was made unrepresentable.

  The cached entry gained a `package_type`, because `package` is a bare name
  carrying no ecosystem and npm, pypi and cargo all produce orderable *release*
  versions — so npm `foo@1.0.0` and pypi `foo@1.0.0` were indistinguishable to
  a name comparison. A cache written before this release has no type, reads as
  unknown, and refreshes once. Nothing has to be migrated by hand and the cache
  format needs no version bump.

  One cosmetic consequence: a stale report is a `(cached_version,
  latest_version)` pair, so an entry that is stale by *identity* at an equal
  version prints `srv: 1.0.0 -> 1.0.0`. Confusing to read, but not wrong — that
  entry genuinely does need regenerating.
- **`pmcp refresh --check-versions` now honours `--cache-dir`.** `run_refresh`
  computed the cache path from `--cache-dir` and then called `check_staleness()`
  with no arguments, dropping it, so the check silently inspected the default
  cache instead of the one that was asked for. Anyone pointing
  `--check-versions` at a non-default cache was reading a different file than
  they named, with nothing in the output to say so.

### Changed
- **`pmcp refresh --check-versions` now reports a server whose package it cannot
  look up separately, as unconfirmed rather than as stale.** A server launched
  as `node /opt/srv.js` or `python -m thing` has no classifiable package, so its
  configured identity is unknown, and "cannot confirm identity" resolves to
  refresh. That is the right rule — the only alternative is to read "cannot
  classify" as "assume it matches", which is the fail-open reading that let a
  swapped package look current in the first place — but it would have made such
  a server appear under "servers with newer versions" on every run, permanently,
  beneath a `Run 'pmcp refresh --force' to update.` footer that could not settle
  it, since the next check still cannot classify the package. So the report is
  now split. Servers with a genuinely newer version keep the existing output and
  that footer; servers whose current version could not be looked up are listed
  under their own heading which says so, notes that this is not the same as
  being out of date, and points out that their descriptions are regenerated by
  the next plain `pmcp refresh`. Previously these servers were skipped in
  silence. A manifest of only registry-installed (npm/pypi/cargo/docker) servers
  is unaffected.
- **`refresh_all` now drops an unclassifiable server's cached descriptions when
  regeneration fails, where it previously kept them.** A server that fails the
  identity gate has its cached entry discarded up front and is regenerated; if
  that regeneration then fails — the server does not start, a version lookup
  times out — neither the failure fallback nor the final merge puts the old
  entry back, and the server is left with no cached descriptions until a later
  refresh succeeds. For a `node`/`python` server this costs something real:
  there was never *evidence* of a package mismatch, only an inability to confirm
  one, so a transient startup failure now costs descriptions that were probably
  still accurate. Writing back descriptions that may describe a different
  package is the outcome this release exists to prevent, so the trade is
  deliberate — but it is a trade, not a free win.

## [2.3.0] - 2026-08-24

### Fixed
- **Catalog listings are now read to the end.** `tools/list`, `resources/list`
  and `prompts/list` were sent once with no cursor and whatever came back was
  taken as the whole catalog, so a downstream with more entries than its page
  size had the rest silently missing. That truncation predated downstream
  fan-out, but once reconciliation began publishing `list_changed` it started
  asserting the catalog was current over a partial view — and re-applying the
  truncation on every downstream notification rather than once at connect.
  `nextCursor` (and the `next_cursor` spelling) is now followed to the end.

  A failure on **any** page makes the whole kind unreadable rather than
  partial: prior entries are kept and nothing is published. Merging the pages
  that did arrive would drop entries the server still has and announce the drop
  — the same false-removal shape this module has been corrected for repeatedly.
  Following the cursor is bounded, and a server that repeats a cursor or never
  stops paginating is treated as unreadable rather than looping or indexing a
  truncated view.

  Connect and refresh share this path, so they read complete listings too.
  One consequence worth stating plainly: a server whose `tools/list` fails on a
  *later* page now connects successfully with an empty tools catalog, where
  before pagination existed there was no later page to fail. Only a page-one
  failure is still a connect error. That matches how connect already treats a
  first page whose every entry is unparseable, but such a server sits at zero
  tools until a downstream notification or a refresh reconciles it.
- **A downstream server's JSON-RPC `error` object no longer loses its `code`
  and `data`.** Both dispatch paths kept only `message`, discarding the rest
  of the `error` member. `ClientManager` now raises a typed `DownstreamError`
  carrying `code` and `data` alongside `message`. Scoped to the
  `ClientManager` boundary — `gateway.invoke` still maps every exception to
  `E302` through `str(e)`, which is byte-identical to the old message, so no
  `gateway.*` output changes; surfacing `code`/`data` to MCP clients is
  tracked separately.

### Added
- **A downstream server's own `notifications/tools/list_changed`,
  `notifications/resources/list_changed`, and `notifications/prompts/list_changed`
  now reach subscribed clients.** Previously the read loop parsed these frames
  and silently dropped them on both transports — a notification has no `id`, so
  it fell through the pending-request gate with no `else`. A downstream server
  that added or removed a tool at runtime was invisible until the next
  `gateway.refresh()`; that gap was v11 P3B's own Non-Goal.

  This is reconciliation, not forwarding: `ClientManager`'s indexes back
  `gateway.catalog_search`, `gateway.describe`, and `gateway.invoke`, so
  relaying the raw notification to the subscription sink would have told a
  client "refetch" and handed it the *old* catalog — with a tool the server
  just removed still invocable. The gateway now re-indexes the announcing
  server first and publishes only once that finishes, and only for the catalog
  kinds that actually changed. Changed by *content*, not by identifier and not
  by count: a rename publishes, and so does a tool whose description or input
  schema was edited under an unchanged name.

  Reconciliation fetches first and swaps second. It lists the server's tools,
  resources, and prompts without touching the catalog, then removes and
  re-indexes in a single synchronous block that contains no `await` — so a
  `gateway.invoke` arriving mid-reconcile sees either the whole old catalog or
  the whole new one, and never the empty window in between. A downstream that
  announces a change and then fails `tools/list` therefore costs nothing:
  nothing was removed, so there is nothing to roll back, and nothing is
  published. Each kind is handled independently — a `resources/list` that
  fails (which is also how a server that simply does not implement resources
  answers) leaves the existing resources in place and publishes nothing for
  them, while the kinds that did answer still reconcile normally. **The
  guarantee for a subscribed client:** the catalog is reconciled *before* the
  notification goes out, so a client that refetches on receipt sees the change,
  every time.

  A malformed catalog entry costs only itself. Indexing guards each entry
  individually, so one tool the gateway cannot parse is logged and skipped
  while the rest of that listing is indexed normally — the entries before it
  *and* after it. This matters most on the reconcile path, where the swap has
  already removed the server's previous entries by the time indexing runs: an
  exception escaping there would have left the server with no catalog at all,
  permanently, because the read loop stays healthy and no reconnect arrives to
  heal it. `gateway.refresh` and connect-time indexing reach the same code, so
  this is a deliberate connect-time behaviour change too: **a server with one
  unparseable tool now connects with the rest of its catalog instead of failing
  outright.**

  A listing whose entries are *all* unparseable is treated as a failed listing,
  not as an empty one. Offered entries of which not one survives parsing leaves
  the gateway in the same epistemic state as a request that failed — it could
  not read the answer — so that kind keeps its previous entries and publishes
  nothing. Failing to parse a listing costs visibility of the server's catalog;
  it does not stop the server's tools from working, and announcing a removal on
  the strength of it would tell every subscribed client those tools are gone.
  The boundary is the count offered, not the count indexed: a listing that
  offers **zero** entries is a genuine answer — the server emptied that kind —
  and still clears the entries and publishes.

  A reply the gateway cannot read is a failed listing too, and an **absent**
  collection is not an empty one. A `tools/list` reply of `{}` — missing the
  `tools` array the protocol requires — is malformed, not an announcement that
  the server has no tools, and the same goes for a reply carrying something
  other than an array in its place (`{"tools": {}}`, `{"tools": null}`). Each
  of those now keeps the kind's previous entries and publishes nothing, exactly
  like a request that failed; only a genuine array is an answer, and an empty
  array still clears. Per kind, still: an unreadable `tools` reply no longer
  costs an honest `resources` answer arriving in the same pass.

  A catalog entry carrying no identity fails to parse rather than acquiring
  one. A resource with no `uri`, or a prompt or tool with no `name` (or an
  empty one), used to be indexed under a synthesized identifier of the form
  `server::` — a catalog entry the downstream never offered, which replaced the
  real entries and was published as a change. Such an entry is now skipped like
  any other unparseable one, and a listing of nothing but those falls under the
  all-unparseable rule above and keeps the previous entries.

  Failure classification is conservative by design. Any failure to list a kind
  — a transport error, a server that does not implement it, a reply whose
  collection is absent or is not an array, or a listing that could not be
  parsed at all — keeps that kind's previous entries; only an explicit empty
  answer clears them. The accepted cost is the mirror case: a
  server that drops a capability mid-session and never reconnects keeps stale
  entries in the catalog, which then fail loudly at invoke time. That is the
  deliberate trade — a stale entry that errors when called is recoverable and
  self-announcing, whereas a falsely removed entry is invisible: it silently
  disappears from every subscribed client's catalog with nothing to point at.

  Reconciliation runs as a spawned, per-server-coalesced background task
  rather than inline in the read loop — re-indexing awaits a response that the
  very read loop which received the notification is responsible for
  resolving, so an inline await would deadlock the connection instantly. A
  downstream that emits `list_changed` in reply to reconciliation's own
  `tools/list` is bounded by a debounce on the re-run, not just coalescing, so
  it costs one extra reconcile per interval instead of a hot spin. Both
  transports are covered: stdio (`_handle_stdout_line`) and streamable
  HTTP/SSE (`_read_sse`) previously shared the same silent-drop, and both now
  dispatch through the same reconcile path. Unrecognised `notifications/*`
  methods (progress, logging) remain a no-op, as before.

### Changed
- **`version_checker.compare_versions(current, latest, package_type)` is now the
  sole version-classification path; `is_version_newer` and
  `are_versions_comparable` are deleted, not deprecated.** The old pair
  answered "is X newer" and "can X and Y be ordered at all" as two separate
  booleans, and `is_version_newer` failed closed, so its `False` meant either
  "up to date" or "cannot be ordered" — the same ambiguity `are_versions_comparable`
  existed to guard against. A caller combining them as
  `are_versions_comparable(...) and not is_version_newer(...)`, or skipping the
  guard and just negating, collapsed those two meanings back into one `False`.
  That exact collapse shipped three times (#155, #156, #163), and an AST lint
  written to police the pattern was bypassed by reviewers four times, because a
  syntactic check cannot prove a dataflow property. `compare_versions` returns
  a three-way `Literal["newer", "not_newer", "incomparable"]` instead, so a
  caller has to name the branch it means. Deleting the two wrappers — rather
  than leaving them as deprecated aliases — is what makes the collapse
  unrepresentable instead of merely detectable: a function that no longer
  exists cannot be negated into the old ambiguity. The AST lint is deleted
  with them, since there is nothing left for it to police. `is_version_orderable`
  is unaffected and remains. Behavior is unchanged: all prerelease ordering,
  SemVer-vs-PEP 440 disagreement on `1.0.0-1`, build-metadata, digest
  canonicalization, CalVer, and mixed version/digest cases classify identically
  to before.

## [2.2.1] - 2026-08-23

### Changed
- **SemVer comparison now uses the `semver` library instead of a hand-written
  key** (new dependency, pure-Python, no transitive dependencies). The npm and
  Cargo lane needs true SemVer 2.0.0 precedence because PEP 440 disagrees with
  it — PEP 440 reads `1.0.0-1` as the post-release `1.0.0.post1`, SemVer as a
  prerelease *below* `1.0.0` — and 79 of the manifest's 107 servers are npm.
  This module replaced hand-rolled version logic with `packaging` precisely
  because every hand-rolled form of it produced a fabricated-notice bug; the
  SemVer lane was the last piece still hand-written.

### Fixed
- **A stale descriptions cache is no longer pinned when the FETCHED version is
  unreadable.** The "already up to date" short-circuit negates a comparator
  that fails closed, so an orderability guard was added to stop an unreadable
  version reading as current — but it checked only the cached side. With a
  cached `1.0.0` and a fetched `nightly`, the guard passed, the comparison
  failed closed, and the negation still reported "up to date", never
  refreshing.

  Checking each side individually turned out to be insufficient too:
  comparability is a property of the **pair**. `1.0.0` and `abcdef123456` are
  each orderable on their own, but a version and a digest cannot be ordered
  against each other, so the same "up to date" answer came back for a server
  whose cache entry was reused by name after its package type changed. A new
  `are_versions_comparable(current, latest, package_type)` asks about the pair,
  and that is what now guards the short-circuit.
- **An all-numeric truncated image digest is documented as incomparable
  without a package type, and callers are now pinned to pass one.**
  `get_docker_version` truncates SHA-256 to 12 hex characters, which can be all
  digits — the same shape as a calendar version like `202612180000`. Resolving
  that by guessing (promoting the numeric side when its partner is a digest)
  was implemented and rejected: the guess fabricates an update when the numeric
  side really is a calendar version, which is what `is_version_newer`'s
  fail-closed contract exists to prevent. A mixed pair therefore stays
  incomparable, and a test now enforces that every caller passes the package
  type, which is what actually resolves it.
- **A `sha256:`-prefixed digest with no hex letter is now recognised.** The
  pattern required a hex letter even when the prefix was present, so an
  all-numeric prefixed digest was rejected outright.
- **The intermittent `test_ec_p2_7_reconnect_does_not_leak_transports` failure
  is fixed at its root.** `sse_starlette.sse.AppStatus.should_exit` is a
  process-global class attribute that uvicorn's shutdown handler latches `True`
  and never resets. The fake-remote test server cleared it on teardown, which
  protects against its own shutdown but not against a server started elsewhere
  in the same interpreter — and `tests/mcp2x`, which stops uvicorn servers,
  sorts immediately before `tests/runtime`. Inheriting the latched flag made
  every SSE stream end instantly, so the test failed in CI while passing in
  isolation. The flag is now cleared on entry as well as exit, with a test that
  latches it deliberately and asserts a connection still works.
- **The CHANGELOG CI guard no longer treats a failed label lookup as "no
  label".** A live-lookup *failure* now falls back to the frozen event payload
  before concluding the `skip-changelog` label is absent, so an API hiccup
  cannot block a PR that really was labelled. A lookup that *succeeds* and
  returns no labels stays authoritative — otherwise removing the label would
  not re-enable the check.

- **`gateway.update_server` no longer risks restarting onto a different package
  than the one it probed.** The tool resolved the server's config, ran an update
  probe with a 60-second timeout, and then let `gateway.restart_server` resolve
  the config a second, independent time. The config loaders re-read from disk on
  every call, so a `.mcp.json` or manifest edit landing inside that window could
  make pmcp probe and install package A, restart onto package B, and then record
  A's version as B's — the silent-misreport class, reached through a race rather
  than through resolver divergence.

  `update_server` now re-resolves after the probe, verifies the result still
  describes the same downstream process, and restarts onto that exact verified
  config. If the configuration changed, or the server is gone from the config
  entirely, the update is refused: the package was fetched but is **not**
  activated and **no** version is recorded, with a message saying so.

  The check runs *before* `gateway.refresh()`, which is itself a diff-based
  reconcile that can disconnect and reconnect a changed server on its own —
  checking afterwards would have allowed the fetched package to be activated
  before the refusal was reported.

  The verification covers configuration-driven changes to the spawned process
  environment as well as to the command: dropping an explicit `env` entry whose
  value happens to match the ambient one would otherwise compare as unchanged
  while silently removing a PMCP-managed credential from the restarted server
  (or, reversed, newly exposing one to it). It deliberately does not freeze the
  *ambient* environment across the update — a shell or secret-store change
  during the probe affects the probe and the restart alike.

  This matters more since 2.2.0: with the automatic update notices removed,
  `gateway.update_server` is the only update path.

## [2.2.0] - 2026-08-20

### Removed
- **Automatic "update available" notices.** `gateway.describe`, `gateway.invoke`
  and `gateway.provision` no longer return `update_warning`,
  `gateway.catalog_search` no longer returns `stale_updates`, and the hourly
  background stale-version indexer is gone. **These fields are removed from the
  tool output schemas, not merely left empty** — a client reading them will no
  longer find the keys, which previously appeared as explicit nulls.

  The gateway cannot determine which version of a package a running server is
  actually executing. The recorded version was an upstream snapshot taken when
  the server was last described, so a notice could both invent an update that
  did not exist and hide one that did — particularly for a server configured in
  both the manifest and `.mcp.json`. Eight separate attempts to source a
  trustworthy version failed, and the only remaining method — running each
  server's own `--version` on a schedule — would mean executing third-party
  package code with that server's credentials to produce an advisory message.

  **`gateway.update_server` is unchanged** and remains the way to check and
  apply updates: it probes the package, reports what it found, restarts the
  server, and refuses servers pinned to a specific version.


### Fixed
- **`gateway.update_server` no longer orphans a process tree when its update
  probe hangs.** The probe runs the downstream package's own code (e.g.
  `npx <pkg> --help`) with a 60-second timeout, but the process was spawned
  without its own session and the timeout only abandoned the wait — it never
  signalled the child. A package that ignores the probe flag and runs as a
  server therefore left its whole tree alive, including grandchildren such as
  the browser `@playwright/mcp` launches, which holds the profile lock and
  breaks the next launch. The probe now spawns as a process-group leader and
  reaps the group on timeout or cancellation.

- **Update notices are no longer fabricated for servers whose version is not a
  release number.** The version comparison extracted digits from whatever it was
  given and had no way to say "I cannot read this", so a server reporting
  `nightly`, `build-1`, `main`, or an empty string compared as *older* than any
  real release and produced an "update available" notice that was never true.
  An empty version is the default for servers built on the current MCP SDK, so
  this was reachable in ordinary use.

  Comparison now uses `packaging.version` (a new dependency), which implements
  PEP 440 ordering and rejects anything that is not a release outright. Beyond
  removing the false notices, this corrects ordering that the previous
  digit-extraction approach got wrong: a pre-release such as `1.0.0-rc1` is now
  correctly older than `1.0.0` (previously the real release was hidden), and a
  build-metadata difference is no longer announced as a new release. Docker
  images, whose "version" is a content digest rather than a number, are compared
  for difference instead of order.

## [2.1.1] - 2026-08-12

### Fixed
- **`gateway.update_server` now actually restarts the server, and no longer
  leaves a stale "update available" notice behind after a successful
  update.** Two compounding bugs:
  - `update_server` called `gateway.refresh()` to activate the update, but
    `refresh()` is a diff-based reconcile that deliberately leaves a server
    whose resolved command/args are unchanged connected and running. A
    version-only update (`npx pkg@latest`, `uvx --refresh pkg`) never
    changes argv, so `refresh()` alone never respawned the process -- the
    gateway kept serving the OLD package despite `update_server` reporting
    success. `update_server` now explicitly restarts the target server
    (reusing `gateway.restart_server`'s own resolve/disconnect/connect
    machinery) and gates every downstream effect on that restart actually
    succeeding; a refused or failed restart is now reported as `ok: false`
    with a message explaining the update was fetched but not activated,
    instead of silently claiming success.
  - Separately, the recorded `version` (an upstream-latest snapshot from the
    last `refresh`/describe pass, not the installed version) stayed pinned
    at its pre-update value forever, because nothing in the update path ever
    rewrote it. Every notice path (`gateway.describe`/`invoke`'s update
    warning, `catalog_search`'s `stale_updates`, and the background stale
    sweep) kept recomputing the identical stale notice from that value --
    surviving even a restart, since the cache is reloaded from disk. Once
    the server restart succeeds, the freshly-probed version -- along with
    the tool list and generation timestamp, read live from the just-restarted
    connection -- is now written into the descriptions cache and persisted
    to disk, so both the notice and the offline tool listing stay accurate
    across restarts.
  - A third bug in the same area: `update_server` resolved its probe target
    (the command it version-checks and updates) via a manifest/discovered-only
    lookup, while the restart above resolves via the same precedence
    `gateway.restart_server` uses, where a `.mcp.json` entry overrides the
    manifest. For a server configured in both places -- README documents
    pinning a server's exact version via `.mcp.json` as the supported
    override channel -- this meant probing and version-checking one command
    while restarting a different one. Concretely: manifest has an unpinned
    `npx -y context7`, `.mcp.json` pins `npx -y context7@1.2.3`; the probe
    detects/installs upstream's real latest, the restart activates the
    *pinned* 1.2.3 process, and the (now-fixed) bookkeeping above would
    record the probed "latest" as current -- silently misreporting the
    pinned server's version. Both steps now resolve through the identical
    function, so they can never disagree, and a server whose effective
    config pins a concrete version is refused outright (`ok: false`,
    explaining the pin and which config file it came from) rather than
    probed and silently mis-recorded. Pin detection covers every package
    manager the tool can update, not just npm: a `:tag`-pinned docker image
    and a `cargo install --version` pin are refused the same way. Docker
    needed its own handling because package detection strips the tag off the
    image reference, so `docker run acme/server:1.2.3` would otherwise pull
    `acme/server:latest`, restart the still-pinned config, and record the new
    digest as active.

## [2.1.0] - 2026-08-12

### Added
- **`allowPrivateRegistry` config field.** The private-registry opt-in was
  env-var-only (`PMCP_REGISTRY_ALLOW_PRIVATE`), which roadmap v9's PRIVREG
  criterion specified as "env var + config field"; only the env var was ever
  built. It is now also a top-level boolean in the config file, beside
  `autoStart`, resolved project > user > custom. The env var still wins, but
  **only when explicitly set** -- an unset variable is not a preference, so it
  cannot silently override a config file that enabled the flag. Non-boolean
  values are ignored with a warning rather than coerced, so a truthy string
  cannot quietly enable a security-relevant opt-in. Default remains OFF.
  (Consiliency/pmcp#139)
- **`telnyx` manifest entry.** Telnyx now publishes an official MCP server
  (`telnyx-mcp`, maintained by `team-telnyx`, from
  `github.com/team-telnyx/telnyx-node`); the entry was previously deferred
  because the package name then tracked the Telnyx SDK version line. Note its
  primary tool is `execute`, which runs TypeScript against a pre-authenticated
  SDK client -- a code-execution surface rather than a narrow API wrapper, and
  classified HIGH risk accordingly. (Consiliency/pmcp#77, partial: Algolia
  still has no official server and remains deferred.)

## [2.0.1] - 2026-08-11

### Fixed
- `gateway.describe` no longer claims a technical failure on success. The
  feedback hint it emitted opens with "Technical failure detected", and it
  was attached unconditionally, so every *successful* describe told the
  client something had gone wrong. `invoke`'s success path already passed
  none; this site did not follow that convention. All 25 hint call sites
  were audited -- the other 24 are genuine failure paths and are unchanged.
- Tool risk classification now honours the server's own MCP
  `ToolAnnotations`. A tool declaring `readOnlyHint` / `destructiveHint`
  states this authoritatively; PMCP was overriding that with a keyword
  guess. The fallback heuristic also matched risk words as *substrings*
  against the whole description, so context7's read-only
  `resolve-library-id` was classified high-risk and reported as one that
  "may modify data" -- because its description says "Source Reputation",
  and "reputation" contains "put". The fallback now matches on word
  boundaries. Risk is advisory (display and `catalog_search` filtering);
  policy does not gate on it, so this is not a security change.
- A gateway with no downstream server connected no longer tells clients it
  has no tools. Downstream servers are lazy unless listed in `autoStart`,
  so "MCP Gateway: No tools currently available" was what a fresh gateway
  sent *every* client on connect, while its own ~26 meta-tools were
  available and were the route to everything else. The message now says no
  downstream server is connected yet, that this is normal, and names the
  tools that do work. Both the cached and template paths share one helper
  so the first impression cannot differ by cache state.
- Remote downstream transports (SSE, streamable HTTP) are now entered and
  closed in a dedicated per-client owner task, fixing an anyio cancel-scope
  task-ownership violation during teardown: the exit stack used to be
  entered by the task that connected and closed by whichever task called
  `disconnect_server` / `disconnect_all` / a reconnect, which anyio's
  cancel scopes don't allow. This did not leak resources (the owned
  `httpx2.AsyncClient` always closed), but the violation itself was real
  and, in the one path where the entering task was still alive, surfaced as
  a `CancelledError` escaping `disconnect_all()`.

## [2.0.0] - 2026-08-09

### Removed
- **`GET /mcp` is retired.** It now answers `405 Method Not Allowed` with
  `Allow: POST, DELETE` instead of accepting a standing connection. The
  rmcp-compat pre-session keep-alive SSE workaround that used to answer that
  GET is gone with it, and so are the two env vars that configured it,
  `PMCP_MAX_KEEPALIVE_STREAMS` and `PMCP_KEEPALIVE_MAX_SECONDS`. `GET
  /health` and `GET /metrics` are untouched by this and continue to work
  exactly as before.
  The concurrency cap the old keep-alive enforced returns one-for-one as
  `PMCP_MAX_LISTEN_STREAMS` (same default, 64), bounding the new
  `subscriptions/listen` stream instead. **The absolute-lifetime cap
  (`PMCP_KEEPALIVE_MAX_SECONDS`) is deliberately not replaced** — a
  subscription is long-lived by design, and a server that silently severs it
  every N seconds is the defect this release fixes, not a property to
  preserve. If you relied on that env var, there is no replacement for it;
  what now bounds exposure is the concurrency cap, the SDK's own per-stream
  event-backlog cap, and `/mcp` auth whenever `auth_mode` is configured.
  The replacement for the retired GET stream is `subscriptions/listen`
  (`notifications/tools/list_changed`, `notifications/resources/list_changed`
  and `notifications/prompts/list_changed`, delivered on an open listen
  stream), reachable only at protocol version `2026-07-28`. No existing
  client loses delivered data from this change — pmcp never published
  anything on the old GET stream, so retiring it removes a channel pmcp
  never wrote to, not one clients were receiving events over.

### Changed
- **The declared `mcp` bound is raised from `>=1.8.0,<2.0.0` to `>=2.0.0,<3.0.0`,
  and the gateway's upstream server and downstream client are ported onto it.**
  pmcp now serves two protocol eras simultaneously, each reached a different
  way: the handshake era — `2024-11-05` through `2025-11-25` — is negotiated
  the way it always was, through `initialize`; the modern era — `2026-07-28`
  — is not negotiable through `initialize` at all, and is instead selected
  per request by the `MCP-Protocol-Version` header plus a `params._meta`
  envelope (`io.modelcontextprotocol/protocolVersion` and
  `io.modelcontextprotocol/clientCapabilities`), with `server/discover`
  advertising it out of band. Downstream, pmcp continues to speak only the
  handshake era to the servers it proxies — `client/manager.py`'s
  `PREFERRED_PROTOCOL_VERSION` ceiling is unchanged at `2025-11-25` — so no
  downstream server is reached at `2026-07-28` by this or any prior release.
  One limitation of the modern era is structural, not a pmcp gap: it has no
  back-channel, so server-initiated requests such as `sampling/createMessage`
  and `elicitation/create` do not exist at `2026-07-28` (pmcp does not proxy
  either today, so this changes nothing pmcp currently does — it is recorded
  here because a future phase that wants to add one will hit it).
  Declares `httpx`, `httpx2`, and `jsonschema` as direct dependencies for the
  first time — `mcp` 2.0.0 depends on `httpx2` rather than `httpx`, and no
  longer validates tool input schemas itself — closing the undeclared-
  transitive-dependency gap that has shipped this repo broken before.

## [1.22.0] - 2026-08-07

### Added
- **Manifest credential optionality (`api_key_optional_when`).** A manifest
  server entry can now name the `extra_env` variable (e.g. a self-hosted base
  URL) whose presence makes its declared credential unnecessary, so reaching
  a self-hosted endpoint no longer requires planting a placeholder secret like
  `FIRECRAWL_API_KEY=self-hosted-no-auth` — which previously read as a real
  credential to whoever found it. The field alone changes nothing: an operator
  must separately supply the named variable via `extra_env` or a `server_env`
  overlay patch before the credential relaxes, and a server cannot name its
  own credential as its relaxer. Every one of the seven places that gate on
  `requires_api_key` — eager startup, install/provision preflight, lifecycle
  connect, provisioning, `pmcp secrets check`, capability discovery
  (`gateway.catalog_search`/`gateway.request_capability`), and `pmcp init` —
  now reads the effective requirement through one shared predicate, and every
  unset, malformed, self-referencing, or placeholder (`${VAR}`) relaxer value
  fails closed. Ships `firecrawl`'s `api_key_optional_when: ["FIRECRAWL_API_URL"]`
  as the first entry using it — inert on its own for every existing install.
  (Consiliency/pmcp#114)

### Changed
- **The declared `mcp` floor was corrected from `>=1.0.0` to `>=1.8.0`, because
  `>=1.0.0` was never installable.** `client/manager.py` imports
  `streamablehttp_client` from `mcp.client.streamable_http` at module scope, and
  that module first exists in `mcp` 1.8.0 — pinning 1.0.0, 1.6.0, 1.7.0, or
  1.7.1 fails the gateway's startup import with
  `ModuleNotFoundError: No module named 'mcp.client.streamable_http'`. The bound
  was set by installing at each candidate, not by reading source. The upper
  bound is unchanged; supporting `mcp` 2.x is still tracked separately.
- **CI now proves the declared minimum actually works.** `install-smoke` only
  ever exercised the *ceiling* — a fresh resolve always picks the newest allowed
  version, so a bogus lower bound is invisible to it. A new `min-version-smoke`
  job parses the floor out of `pyproject.toml`, installs the built wheel pinned
  at exactly that version, imports the gateway's startup modules, then boots the
  gateway and drives a real tool call through it to a throwaway downstream
  server. Imports alone are not acceptance for a gateway, and neither is
  `/health` — it returns a hardcoded literal. Only the round trip exercises
  session initialization, tool discovery, and invocation, which is where an
  `mcp` break actually lands.
- **The test workflow now runs on a schedule and on demand.** A weekly
  `schedule:` (`0 8 * * 1`) plus `workflow_dispatch:` join the existing push and
  pull-request triggers. 1.21.0 could have broken with zero commits to this
  repo: `mcp` 2.0.0 was published after the last CI run and nothing re-ran to
  notice. Push and PR triggers cannot catch a dependency that moves underneath
  an already-released package.
- **A drift test pins `pmcp.__version__` to the installed distribution's
  metadata.** `tests/test_package_metadata.py` fails when the version in
  `pyproject.toml` and the one in `src/pmcp/__init__.py` disagree. A release
  that bumps one without the other makes everything reading `pmcp.__version__` —
  the `/health` payload and the `pmcp/{version}` User-Agent among them — report
  the wrong release.

### Fixed
- **Credential-gate startup tests no longer depend on the machine's manifest
  overlays.** `tests/test_credential_gates_startup.py` passed in CI but failed
  for any operator with a real `~/.pmcp/manifest.yaml` supplying a relaxer
  variable: the relaxer legitimately fired, so `pmcp init` printed
  "No credential needed" where the test expected the credential instruction.
  Patching `HOME` is not sufficient to isolate manifest resolution — it blocks
  only the user-overlay lookup, not the independent project-overlay walk from
  `Path.cwd()`, and `PMCP_MANIFEST_PATH` is the top of the overlay chain rather
  than a bypass. These tests now pin an explicit manifest path. The direction
  that mattered was the inverse of the observed failure: a test asserting the
  *relaxed* path would have passed for the wrong reason — green because the
  operator's overlay supplied the relaxer, not because the code worked.
  (Consiliency/pmcp#125)
- **The last outstanding item from `specs/phase-plans-v10.md` Phase 6 is closed
  out.** `test_monitor_server_ready_on_startup_pattern`
  (`tests/test_manifest.py`) asserted `job.status == "server_ready"` after a
  fixed `await asyncio.sleep(0.3)`, racing the install monitor's pattern match
  against the wall clock. It now `await`s `job._monitor_task` directly — the
  monitor task returns as soon as it detects the startup pattern, so this is a
  deterministic, event-driven wait with no timing dependency, matching the
  idiom its sibling tests in the same class already use.

## [1.21.1] - 2026-08-01

### Fixed
- **A fresh install was dead on arrival.** The `mcp` dependency was declared as
  `mcp>=1.0.0` with no upper bound. `mcp` 2.0.0 renamed
  `mcp.client.streamable_http.streamablehttp_client` to
  `streamable_http_client`, which `client/manager.py` imports at module scope,
  so any clean `pip install pmcp` / `uv tool install pmcp` resolved to 2.x and
  the gateway died at startup with
  `ImportError: cannot import name 'streamablehttp_client'`. Existing installs
  and development checkouts were unaffected — `uv.lock` pins a 1.x `mcp`, which
  is precisely why the entire test suite passed while the published artifact was
  broken. Now capped at `mcp>=1.0.0,<2.0.0`. Supporting `mcp` 2.x is tracked
  separately; raising the cap requires porting that import and auditing the rest
  of the 2.x surface.

### Changed
- **CI now installs the built wheel with dependencies resolved from scratch.**
  Every existing job installs via `uv sync`, which uses `uv.lock`, so nothing
  ever exercised the version constraints an end user actually resolves against.
  A new `install-smoke` job builds the wheel, installs it into a clean
  environment with no lockfile, prints the resolved versions, and imports the
  modules a real startup touches. Verified to fail on the previous unbounded
  constraint and pass on the capped one — this class of break can no longer ship
  green.

## [1.21.0] - 2026-08-01

### Added
- **Non-secret server environment variables (`extra_env`).** A manifest server
  entry can now declare environment variables beyond its single credential —
  typically a base URL selecting a self-hosted deployment. Previously the only
  way to reach a non-default endpoint was to start the whole gateway with the
  variable pre-exported, which is process-global and invisible to the manifest.
  Values are non-secret by design; credentials stay in `env_var`/`secret_key`
  and always win over a colliding `extra_env` key. Applied on **every** server
  spawn path — install-and-run, restart, refresh, lazy reconnect, and lifecycle
  connect — so a self-hosted endpoint survives a gateway restart rather than
  silently reverting to the vendor default. A configured `.mcp.json` entry that
  duplicates a manifest server inherits it too, with any value that config sets
  explicitly winning as a genuine user override. (#108, #109)
- **Per-host overlay patching (`server_env`).** A private overlay
  (`~/.pmcp/manifest.yaml`, `<project>/.pmcp/manifest.yaml`,
  `$PMCP_MANIFEST_PATH`) can patch `extra_env` on an existing server without
  redeclaring the whole entry, so pointing a shipped server at a self-hosted
  endpoint no longer means hand-copying its command, args, and install block —
  a copy that would silently shadow later upstream fixes. `servers:` keeps its
  whole-entry-replace semantics unchanged; a patch naming an unknown server
  warns and is skipped rather than creating one. (#105)
- **`blacksmith` CLI alternative.** Agents now discover the Blacksmith CLI
  (Testbox, job history, log search, CI usage) instead of looking for an MCP
  server — Blacksmith publishes none, and its CLI is the supported agent
  surface. (#106, #107)

## [1.20.0] - 2026-07-26

### Security
- Add the fail-closed `scoped_advisor_audit.v1` profile for isolated advisor
  research. Explicit policy failures now terminate startup, gateway-owned tools
  are filtered in discovery and dispatch, and the shipped profile exposes only
  health, catalog search, describe, and invoke controls over approved Firecrawl
  and Bright Data research patterns.
- Add typed run/seat/evidence correlations and an explicit JSONL audit sink with
  privacy-safe source/result digests, contiguous sequence/count validation, and
  exactly one fsynced terminal marker. Raw URLs, queries, arguments,
  credentials, and result bodies are not written to the audit. (Consiliency/pmcp#103)

### Added
- `pmcp capabilities --json`, `--audit-jsonl`, and `PMCP_AUDIT_JSONL` expose the
  released feature contract required by Consiliency/agent-harness#310.

## [1.19.4] - 2026-07-18

### Changed
- **Packaging metadata points at the new owning org.** The project URLs
  (`Repository`/`Homepage`/`Issues`) now target `Consiliency/pmcp` following the
  GitHub repository transfer from `ViperJuice/pmcp` (the old URLs still redirect,
  but the PyPI project page linked to the stale location). No functional or API
  changes — this is a metadata-only patch. It also serves as the first release
  published from the new org, validating the trusted-publishing path end-to-end.
  (#100 follow-up)

## [1.19.3] - 2026-07-12

### Security
- **No cross-server credential bleed.** The gateway loads every PMCP-stored
  credential into its own `os.environ`, and the subprocess-spawn paths copied
  that whole environment — so each downstream MCP server received *every other*
  server's credentials (e.g. `@brightdata/mcp` got the OpenAI key). Downstream
  subprocesses now inherit the gateway environment **minus** PMCP-managed secret
  keys (the keys in the user `pmcp.env` + project `.env.pmcp` stores), then get
  only their own resolved credential re-applied. This covers both the server
  spawn (`_connect_stdio`) and the paths that execute a server's **package code**
  (`start_install`/`install_server`, and the `update_server` / `verify_installation`
  `--help` probes). Non-secret ambient vars (`PATH`/`HOME`/`NODE_*`/proxy/locale)
  are preserved. (#96)

  Scope: only PMCP-managed secrets are stripped — not secrets the operator
  exported into the shell or a plain `.env`. Behavior change: a server that
  relied on *ambient inheritance* of a secret it does not declare (no config
  `env` block, no manifest credential) no longer receives it. Follow-ups tracked
  in #96: sanitizing the trusted-CLI probes as defense-in-depth, and the durable
  fix of not loading secrets into the global `os.environ` at all.

## [1.19.2] - 2026-07-11

### Fixed
- **Per-server credential storage-key namespacing.** A server can now store its
  credential under a namespaced key (manifest `secret_key`, e.g. Bright Data's
  `BRIGHTDATA_API_TOKEN`) while the downstream process still receives the generic
  runtime `env_var` it reads (`API_TOKEN`). This removes the collision risk of
  two servers sharing a generic name like `API_TOKEN` in the flat secret store.
  Every credential path resolves through `credential_lookup_keys` (namespaced key
  first, legacy `env_var` as a backward-compatible fallback — no migration
  required): the `auth_connect` write path, the provision auth gate
  (`check_api_key`), manifest/configured/eager/lazy/refresh startup-config
  resolution, the install-and-run subprocess environment (adopted `npx` servers),
  and the connect/describe availability checks. Configured `.mcp.json` entries
  that match a manifest api-key server inherit the resolved credential (including
  dead `${VAR}`/`$VAR` placeholders that local stdio env never expands), and the
  `pmcp secrets check` / `pmcp init` diagnostics are namespace-aware. (#95)

## [1.19.1] - 2026-07-06

### Fixed
- **`gateway.describe` now exposes nested array/object item schemas.** Array and
  object arguments were collapsed to a bare `"array"`/`"object"` type, hiding
  item shape and required item fields, so agents wasted calls guessing at the
  payload (e.g. `brightdata::search_engine_batch` needs
  `{"queries": [{"query": "..."}]}`). `ArgInfo` gains an optional `item_schema`
  with a compact one-level summary, and the `invoke_template` placeholder now
  shows the nested shape (e.g. `[{"query": "<string>"}]`). Scalar-arg output is
  unchanged. (issue #87)
- **`index-it-mcp` manifest entry now launches the `stdio` transport.** The
  shipped entry ran `serve` (the HTTP/admin surface) where PMCP's local process
  path needs a stdio MCP child; `command`/`args` and all four install platforms
  now end in `stdio`. (issue #89)

### Docs
- README pilot config for provisioning `index-it-mcp` via `.mcp.json` with a
  pinned version and the operational env block, noting that per-entry `env` is
  honored only from `.mcp.json` (the manifest/overlay schema has no `env:`).

## [1.19.0] - 2026-07-04

Remediation of the v1.18.0 code review (roadmap `specs/phase-plans-v10.md`).

### Fixed
- **Downstream servers now actually recover from failure.** A crashed stdio
  server never came back: `_cleanup_client` cancelled the very connect task
  driving the reconnect (a `gather()` cancelling itself → `RecursionError`).
  `_cancel_background_tasks` now excludes the current task and `_cleanup_client`
  cancels only the client's own read/stderr tasks. Remote (SSE/HTTP) servers now
  auto-reconnect on an unexpected drop (parity with stdio). Failed connects no
  longer leave a stale ERROR client or a leaked stderr reader task. Proven by a
  real-subprocess integration test.
- Transport DoS bounds: pre-session keepalive SSE streams are capped
  (`PMCP_MAX_KEEPALIVE_STREAMS`, default 64) with an absolute lifetime
  (`PMCP_KEEPALIVE_MAX_SECONDS`, default 300); POST bodies are enforced against
  the size cap **during read** so chunked/unadvertised-length bodies can't bypass
  it (413), with a request timeout closing slow-trickle connections.
- Robustness: terminal task records are evicted past a cap (was unbounded);
  `disconnect_server` re-cancels pending requests under the lifecycle lock
  (orphaned-future window); malformed `.mcp.json` is surfaced (path + reason)
  instead of silently disabling its servers; `find_project_root` no longer
  resolves to `$HOME`; version-check URLs are `quote()`-escaped; the two flaky
  monitor tests are now deterministic.

### Security
- **OAuth 2.1 resource-server auth mode and Origin/DNS-rebinding validation are
  now reachable.** They were fully implemented and tested but never passed to the
  running server. New CLI flags/env (`--auth-mode`, `--oauth-issuer`,
  `--oauth-jwks-url`, `--oauth-audience`, `--required-scope`, `--allowed-origin`;
  `PMCP_AUTH_MODE`/`PMCP_OAUTH_*`/`PMCP_ALLOWED_ORIGINS`) thread them through
  `GatewayServer`. The Origin check now runs by default: a cross-origin browser
  `Origin` is rejected (loopback/same-origin/allowlisted pass; no-Origin clients
  unaffected). Host validation is opt-in when origins are configured.
- Provisioning input validation: a discovered/registered package name is now
  validated (rejects leading-dash flag injection, path separators, shell/URL
  metachars) before it can reach `npx -y <name>`, and the resolved install
  command is echoed for confirmation. `auth_connect` refuses to persist/export an
  env var that isn't the target server's declared credential variable (hard
  denylist for `LD_*`/`DYLD_*`/`NODE_OPTIONS`/`PATH`/`PYTHON*`), closing an
  `LD_PRELOAD`-into-subprocess code-exec path.
- Outbound-fetch hardening: JWKS and auth-metadata fetches no longer follow
  redirects to internal hosts; the registry response is size-capped during a
  streamed read (no OOM); the private registry endpoint requires `https` and
  rejects link-local/metadata hosts; the registry cache is written atomically at
  `0600`.
- Local credentials: `pmcp secrets set` reads the value via prompt/`--stdin`
  (never argv/shell history); the secret directory is created `0700`;
  `submit_feedback` scrubs the title and all fields (not just the description)
  before posting to a public issue.

### Changed
- Policy allow/deny matching is now **case-sensitive** (matching server-ID
  semantics elsewhere in the gateway).
- `pmcp status` no longer eagerly connects every server as a side effect of a
  read-only query — it reports the lazy view by default; use `--probe` to connect.
- Explicit `--max-concurrent-spawns` / `--rate-limit` / `--request-timeout` flags
  now take precedence over the matching env var (previously a flag equal to the
  default was silently overridden).

## [1.18.0] - 2026-06-29

### Added
- Private/custom manifest overlay: define your own provisionable MCP servers in
  `~/.pmcp/manifest.yaml` (user), `<project>/.pmcp/manifest.yaml` (project), or a
  file pointed to by `PMCP_MANIFEST_PATH`, merged over the shipped manifest
  without editing it. Precedence is shipped < user < project < `PMCP_MANIFEST_PATH`
  (same-named entries are replaced whole). Overlay parsing is fail-soft — a
  missing file is skipped, and a malformed file or a single bad entry logs a
  warning and is skipped without crashing the gateway. Merged servers
  participate identically in `gateway.request_capability`, `gateway.catalog_search`,
  `gateway.provision`, and startup `refresh` resolution, gated by the same
  policy/auth checks.

## [1.17.1] - 2026-06-29

### Fixed
- Native Windows gateway startup no longer crashes with `No module named 'fcntl'`
  (issue #84). `acquire_singleton_lock`/`release_singleton_lock` imported the
  Unix-only `fcntl` unconditionally; they now take the per-user single-instance
  lock via `msvcrt.locking` on Windows and `fcntl.flock` on POSIX (selected by a
  literal `sys.platform` check so type checkers narrow the platform-only
  imports). WSL is unaffected. (`resource` was already import-guarded.)

## [1.17.0] - 2026-06-28

### Fixed
- A single downstream stdout line larger than the read limit (default 10 MiB,
  `PMCP_STDIO_READ_LIMIT`) no longer disconnects the whole server (issue #79,
  symptom 1b). The stdout reader now reads in chunks and splits on newlines
  itself: an oversized line is dropped — failing only the request it belongs to,
  with an actionable "output too large" message — while the connection and other
  pending requests stay alive, so the *next* call no longer fails. Large browser
  responses (full-page snapshots, screenshots) were a common trigger of the
  reported "session expired"/instability. A reproduction harness lives in
  `diagnostics/issue-79-1b/`.
- Downstream tool calls are no longer killed by a fixed wall-clock deadline
  (issue #79, symptom 1a). `timeout_ms` is now an **inactivity (idle) timeout**:
  a call survives as long as the downstream MCP server keeps producing output
  (including JSON progress notifications, which now count toward per-request
  liveness in both the stdio and SSE readers). An absolute backstop caps total
  wall-clock time so a chatty-but-never-completing call cannot hang forever —
  configurable via `PMCP_REQUEST_CEILING_MS` (default 600000ms / 10 min). The
  long ceiling applies only to tool invocations; control-plane requests
  (initialize, list calls) keep the tighter idle deadline so one stuck server
  can't stall startup/refresh. This unblocks legitimately long browser/
  automation operations driven through the gateway.
- Stdio servers are now spawned in their own session/process group
  (`start_new_session=True`) and reaped as a whole tree on disconnect (issue
  #79, symptom 1c). Previously, killing a stdio server (e.g. `@playwright/mcp`)
  left the browser it launched orphaned to init, holding the profile's
  SingletonLock and breaking the next launch. A new group-aware
  `_terminate_process_tree` helper (SIGTERM the group, wait, then SIGKILL, with
  a single-process fallback when the process is not a group leader, or on
  Windows where process groups are unavailable) now backs all four downstream
  shutdown paths.
- `gateway.refresh` is now diff-based and non-destructive (issue #79, symptom
  2). Servers whose resolved config is unchanged are left connected and
  running; only servers that were removed or whose config changed are
  disconnected, and only newly-added eager servers are connected. Previously
  refresh tore down **every** server and reconnected only the eager set, which
  dropped previously-running lazy/provisioned servers to offline (the reported
  "105 seen, 0 online") and needlessly respawned unchanged processes (e.g. a
  live browser) on every refresh. The diff keeps only servers that are actually
  ONLINE — a crashed eager server is reconnected (recovery path preserved);
  reconciles the lazy registry to the resolved keep-set so removed/policy-denied
  servers can no longer be lazily started; and reconnects a remote server when
  its `${VAR}` auth token has rotated in the env store (compared against the
  connect-time resolved headers), instead of keeping stale/revoked auth.
- Process-tree reaping now escalates to a group `SIGKILL` when the leader exits
  but a grandchild (e.g. a `SIGTERM`-ignoring browser) survives the `SIGTERM`
  grace period, and reaps servers concurrently at shutdown so multiple hung
  servers can't exceed the shutdown budget and orphan browsers (issue #79/1c).

### Added
- `gateway.catalog_search` with `include_offline=true` now surfaces
  manifest-only provisionable servers in a dedicated `manifest_candidates` field
  when the query matches a manifest server by name or keyword but no cached
  tools exist yet (issue #78). Candidates carry machine-readable next-action
  metadata (`provisionable`, `provision_tool`, `request_capability_tool`,
  `auth_tool`, `requires_api_key`, `api_key_available`, `env_var`) so an agent
  can provision the exact server instead of falling back to a plain web search.
- Manifest: `brightdata` keywords extended with `web research`, `current web`,
  `page fetch`, and `external research` so research-oriented prompts match
  without the exact brand name.

### Changed
- `gateway.request_capability` tool description now states it **recommends** a
  server to provision (and that `gateway.provision` does the actual install/
  start), matching the implementation — it previously claimed to auto-provision
  (issue #78).

## [1.16.0] - 2026-06-25

### Added
- Manifest: 2026 vendor-official servers — Okta (identity/IAM), Zapier
  (automation meta-connector), Shopify Dev and Square (commerce), Snowflake
  Cortex (data platform), Pinecone (vector DB), Azure DevOps, and the GitLab Duo
  remote MCP. Adds Identity, Automation, E-commerce, and Data-Platform discovery
  coverage.
- Manifest (Tier 2): Elasticsearch, Chroma, Redis, Databricks (managed remote),
  Storybook, and Cloudinary — rounding out search/vector, data-platform,
  frontend, and media coverage.

### Changed
- Manifest: `mongodb` now points at the official `mongodb-mcp-server`
  (mongodb-js) instead of the community `mongodb-lens`, covering Atlas admin in
  addition to queries.

## [1.15.0] - 2026-06-25

### Added
- `SPEC_COMPLIANCE.md` tracks PMCP against the current stable MCP revision
  (`2025-11-25`) with a per-requirement compliance table, a draft-revision
  migration assessment (stateless transport, the `io.modelcontextprotocol/tasks`
  extension, `server/discover`, `CacheableResult`, DCR→Client ID Metadata
  Documents, SSE resumability), and a next-stable tracking checklist. PMCP is
  confirmed compliant with the folded-in current-stable items (403 on invalid
  `Origin` per PR #1439, `insufficient_scope` 403 step-up per SEP-835,
  input-validation as tool-execution errors per SEP-1303, JSON Schema 2020-12
  default dialect per SEP-1613, tool/resource/prompt icon passthrough per
  SEP-973).
- MCP Registry incremental sync. The registry client persists `last_synced_at`
  and accepts `updated_since` to fetch only changed servers
  (`?version=latest&updated_since=…` with cursor pagination), merging deltas into
  the cache via `merge_registry_delta`. A failed incremental attempt degrades to
  a full fetch, and a failed full fetch degrades to the prior cache. Default
  full-fetch callers are unchanged.
- Opt-in private-registry support (`PMCP_REGISTRY_ALLOW_PRIVATE`, default off).
  When enabled with `PMCP_REGISTRY_PRIVATE_ENDPOINT`, PMCP discovers from a
  private/custom registry and tolerates draft/non-GA `server.json` schema fields,
  surfacing all versions — a debugging aid for developers building their own
  private MCP servers, not for production discovery. With the flag off,
  discovery behavior is unchanged.

## [1.14.2] - 2026-06-24

### Removed
- Removed the unused BAML/LLM machinery entirely. Outbound LLM calls were retired
  long ago in favor of a pure-Python capability router, leaving the `baml-py`
  dependency, the generated `baml_client`, `baml_src/`, the retired
  `llm_summarizer` stub, and the dead `use_llm` / `use_llm_fallback` code paths as
  vestigial. Dropping them removes a heavy dependency (no more native binary) and
  the per-release client-regeneration burden. Capability summaries and code
  snippets are unchanged: cache → template for summaries, static templates for
  snippets. The `llm` optional-dependency extra is gone.

## [1.14.1] - 2026-06-23

### Fixed
- Regenerated the vendored `baml_client` against the pinned `baml-py` (0.222.0).
  The client had been generated for 0.219.0 and raised a version-incompatibility
  error under the shipped runtime, so the LLM capability summarizer silently fell
  back to template summaries since 1.13.x. It now loads BAML correctly, and guard
  tests assert the generated client matches the installed `baml-py` so the drift
  cannot recur unnoticed.

### Changed
- Bumped `baml-py` to 0.222.0 and CI `actions/checkout` to v7 (dependabot #63, #75).

## [1.14.0] - 2026-06-15

### Added
- Tenant code-mode host integration (v7 HOSTSOAK). PMCP brokers discovery,
  invocation, downstream task lifecycle, policy, redaction, and operator
  guidance for a companion tenant code-mode MCP server, but does not run
  scripts itself.
- OAuth 2.1 Resource Server auth mode (opt-in, fail-closed). When configured,
  PMCP validates access-token signatures against an async, TTL-cached JWKS and
  binds the `aud` claim to an explicitly-configured canonical resource URI
  (RFC 8707). The legacy static bearer remains the default single-tenant mode.
- MCP Registry-backed discovery metadata with a deterministic local cache.
  `gateway.request_capability`, `gateway.catalog_search`, and
  `gateway.search_registry` surface registry candidates — including remote
  (streamable-http/sse) servers — with transport, package, and remote auth
  metadata, while preserving the explicit `gateway.register_discovered_server`
  and `gateway.provision` boundary.
- Curated registry-backed vendor entries for GitHub, Atlassian Rovo,
  Cloudflare, Sentry, Vercel, and Hugging Face using placeholder header names
  only.

### Fixed
- Secret redaction now covers every task-emitting gateway surface. `gateway.invoke`,
  `gateway.tasks_result`, `gateway.tasks_list`, and `gateway.tasks_get` route
  returned task `status_message`/`raw` through the canonical redactor; truncation
  summaries are built from post-redaction text; bare `sk-`/`ghp_`/`github_pat_`
  tokens are redacted; and redaction is decoupled from the 400-char diagnostic cap
  so large results are no longer silently truncated. Redaction defaults on for
  task/code-mode results.
- Shared-gateway concurrency hardening. The downstream connect/reconnect paths now
  acquire the lifecycle lock (no longer racing `refresh`/`disconnect` into orphaned
  subprocesses or a torn tool catalog), background tasks are tracked and cancelled
  on teardown, request IDs carry a per-connection epoch so a stale `gateway.cancel`
  cannot hit a new request, and the lock is no longer held across reconnect backoff.
- Resource-server auth no longer derives the token audience from the client Host
  header, fetches JWKS via a blocking call on the event loop, or returns HTTP 500
  for JWKS/algorithm errors; algorithms are restricted to an operator allowlist and
  `jwks_url` must be https on a public host.
- Capability matcher scoring no longer drops common queries (`database sql`,
  `headless browser`, `postgres database`) below the match threshold against the
  shipped manifest.
- Registry client now models remote servers, deduplicates to the latest version,
  paginates, bounds the response size, fetches asynchronously, and uses a stable
  cache path; project-scope credential writes and downstream header reads resolve
  the same project root.

## [1.13.1] - 2026-05-06

### Fixed
- Stdio downstream MCP servers no longer surface a misleading "disconnected
  unexpectedly" warning when a tool response exceeds asyncio's default 64 KiB
  per-line read limit. PMCP now spawns child processes with a 10 MiB stdout
  read limit (overridable via `PMCP_STDIO_READ_LIMIT`) so realistic responses
  from `brightdata::scrape_batch`, large `playwright` screenshots/DOM dumps,
  `fetch` on long pages, and similar tools are returned to the caller intact
  instead of triggering a phantom reconnect cycle.
- The stdout reader now distinguishes `LimitOverrunError` and other read
  failures from normal process exit, logs the cause at WARNING, and propagates
  it into `ServerStatus.last_error` so `gateway.health` and `pmcp status`
  report the actual failure mode instead of "Server process exited".

## [1.13.0] - 2026-04-23

### Added
- PMCP discovery now exposes compact native CLI guidance for installed CLIs
  through `gateway.request_capability` (`status="use_cli"`) and
  `gateway.catalog_search` (`cli_hints`) so the model can switch to
  Bash/direct CLI without a second PMCP discovery step.

### Changed
- Clarified the CLI-first discovery contract in docs and tests: PMCP provides
  help commands and curated examples, does not execute the recommended shell
  command, and does not add a general `pmcp invoke` transport for native CLIs.

## [1.12.0] - 2026-04-23

### Added
- Added an offline AUTHSOAK release-gate matrix for local API-key auth,
  remote bearer-header placeholders, remote auth challenges, insufficient
  scopes, URL-mode elicitation, malicious auth URLs, and non-secret
  status/doctor/feedback evidence.

### Changed
- Tightened operator auth documentation for env-store scope selection, remote
  header placeholders, URL-mode non-goals, redaction limits, and HTTP endpoint
  exposure expectations.

### Fixed
- Redacted `bearer=` query parameter values anywhere auth URLs are sanitized or
  rendered in diagnostics.

## [1.11.0] - 2026-04-22

### Added
- Downstream MCP initialization now prefers protocol version `2025-11-25`,
  records negotiated protocol versions and server capabilities, and preserves
  compatibility with older supported protocol versions.
- Tool, resource, and prompt indexing now preserves modern MCP metadata
  additively, including titles, icons, output schemas, annotations,
  execution/task support hints, unknown raw metadata, and JSON Schema dialects.
- `gateway.invoke` can request downstream MCP task-augmented execution for
  task-capable tools, and required-task tools are routed through task metadata
  automatically.
- Added `gateway.tasks_list`, `gateway.tasks_get`, `gateway.tasks_result`, and
  `gateway.tasks_cancel` for gateway-safe downstream MCP task brokering.
- Added structured downstream auth state reporting for missing auth,
  insufficient scope, policy denial, and URL-mode elicitation, with safe
  authorization metadata discovery hints.
- Added additive gateway observability models for trace context, bounded
  structured audit events, and gateway transport diagnostics.
- `gateway.health` can now include safe `gateway_diagnostics` and recent
  redacted `audit_events`; `pmcp status --verbose` renders those diagnostics
  when a live gateway reports them.
- Streamable HTTP now reports safe `/health` transport diagnostics and tolerates
  `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`, and trace context headers.
- Added CONFIG administration: `gateway.config_status`,
  `gateway.get_startup_policy`, and `gateway.set_startup_policy` expose
  source-attributed startup policy/status, preview-only default `autoStart`
  edits, explicit atomic apply, and non-secret stale/conflict diagnostics.
- `pmcp setup` now supports named profiles: `local-stdio`,
  `shared-local-http`, `authenticated-shared-http`, and `ci`.
- Registry and manifest discovery metadata can carry read-only package,
  server-card, capability, and diagnostic hints without changing provisioning
  semantics.

### Changed
- `gateway.catalog_search`, `gateway.describe`, `gateway.health`, and
  `pmcp status` can surface negotiated protocol and richer metadata without
  requiring older servers or clients to provide the new optional fields.
- Refresh, disconnect, and restart now account for active MCP tasks separately
  from PMCP pending requests and refuse active work by default.
- `gateway.auth_connect`, `pmcp status`, `pmcp doctor`, and HTTP 401 responses
  now share stricter redaction for bearer tokens, API keys, auth codes, URL
  userinfo, and sensitive query parameters.
- Tool/resource/prompt/server snapshots, pending requests, task lists, MCP
  server-facing lists, and catalog tie-breakers now use stable public ordering.

### Release Verification
- CONFORM release-gate coverage now exercises old-protocol fake payloads and
  current-protocol fake payloads across `2024-11-05`, `2025-03-26`,
  `2025-06-18`, and `2025-11-25` protocol responses.
- Local conformance tests cover modern tool/resource/prompt metadata
  preservation, task brokering, required-task capability refusal, structured
  auth and URL-mode elicitation states, trace context, audit events,
  startup-policy preview/apply behavior, and deterministic gateway/server
  ordering.
- Streamable HTTP smoke verifies `/mcp`, unauthenticated `/health` and
  `/metrics`, bearer auth, draft header tolerance, trace headers, rate-limit
  diagnostics, and existing rmcp/Codex compatibility paths with local
  Starlette/TestClient utilities only.
- Full release evidence for this gate passed locally: targeted conformance
  tests, whole phase regression, broader shared-service regression, full
  `pytest`, `ruff check`, `ruff format --check`, `mypy`, `uv build`, and local
  `pmcp status`, `pmcp doctor`, and `pmcp setup --profile ...` smoke commands.

## [1.10.0] - 2026-04-21

### Added
- `gateway.connect_server`, `gateway.disconnect_server`, and
  `gateway.restart_server` provide runtime-only lifecycle controls for known
  downstream servers with structured status output.
- `gateway.health` now includes optional startup policy fields for eager, lazy,
  skipped, policy-denied, missing-auth, and unknown `autoStart` decisions.
- `pmcp status --verbose` displays live startup policy details when available,
  including missing-auth environment variable names without exposing secret
  values.
- Startup and refresh logs now include concise policy summary counts and
  actionable messages for unknown `autoStart` and missing-auth skips.
- `pmcp doctor` now includes a named `http` check that probes gateway `/health`
  reachability without requiring bearer auth.
- Bounded multi-client soak coverage now exercises concurrent lazy invokes,
  same-server single-flight startup, refresh and lifecycle refusal/cancellation,
  health/list-pending/status visibility, and local HTTP shared-service smoke
  paths.

### Changed
- `gateway.refresh` now refuses by default while downstream requests are pending
  and reports pending-request counters. Passing `force=true` cancels those
  requests before refresh proceeds.
- `gateway.disconnect_server` and `gateway.restart_server` use the same
  target-server pending-request policy: refuse by default and cancel only that
  server's pending requests when `force=true`.
- Packaged manifest entries no longer mark Playwright or Context7 for automatic
  eager startup. Downstream servers remain lazy by default and can be eagerly
  started by adding their names to top-level `.mcp.json` `autoStart`.
- README and `pmcp setup` guidance now describe the user-owned startup model:
  `mcpServers` provides lazy availability, while `autoStart` opts selected
  servers into eager startup.
- README and SECURITY now document shared-service HTTP mode, per-source-IP
  `/mcp` rate-limit buckets, lifecycle disruption behavior, and unauthenticated
  `/health` and `/metrics` expectations.

### Migration
- To restore the previous eager startup behavior for the common browser/docs
  stack, add:
  ```json
  {
    "autoStart": ["playwright", "context7"],
    "mcpServers": {}
  }
  ```

## [1.9.2] - 2026-04-14

### Fixed
- **`gateway.request_capability` false-positive category matches** (closes #56):
  - Bug 1 — Generic keywords (e.g. "api") inflated category scores when multiple
    servers in one category each carried the same generic term. Replaced per-server
    frequency counting with category-span IDF weighting: a keyword appearing across
    N distinct categories gets weight 1.0 / 0.7 / 0.3 / 0.1 for N = 1 / 2 / 3 / 4+.
  - Bug 2 — Any non-zero score returned a category match. Added a minimum score
    threshold of 0.5 so pure generic-keyword overlap (e.g. three "api" hits × 0.1 = 0.3)
    falls through to `not_available` + `search_registry` guidance.
  - Bug 3 — Queries naming a specific unknown service (e.g. "Hostinger") still
    returned an unrelated category. Added a pre-check in `request_capability`:
    PascalCase words (non-first position) not matching any manifest server name
    cause Tier 2 to be skipped entirely, surfacing `not_available` immediately.

## [1.9.1] - 2026-04-05

The `v1.9.1` tag still has package version 1.9.0, and PyPI has no 1.9.1. `py.typed`, the classifiers and the
mypy/ruff fixes came after the tag, in 1.9.2.

### Added
- **`py.typed` marker** (`src/pmcp/py.typed`) — PEP 561 compliance; downstream
  projects using mypy/pyright now resolve PMCP types without `ignore_missing_imports`.
- **PyPI classifiers**: added `Operating System :: POSIX :: Linux`,
  `Operating System :: MacOS`, `Operating System :: Microsoft :: Windows`,
  and `Typing :: Typed`.
- **SECURITY.md**: documents threat model, known limitations, responsible disclosure
  process, and production hardening checklist.

### Fixed
- **Timing-safe auth token comparison**: replaced `!=` string equality with
  `hmac.compare_digest` to prevent timing oracle attacks on Bearer tokens.
- **Prometheus counter registration**: counters now registered at module import;
  fallback dict renderer kept in sync via `_inc()` helper so metrics are always
  visible in `generate_latest()` output.
- **Reconnect storm guard**: added `reconnecting: bool` flag to `ManagedClient`;
  prevents multiple concurrent `_reconnect_loop` tasks from spawning when a server
  exits rapidly.
- **HTTP request timeout**: tool invocations now wrapped in `asyncio.wait_for`
  (default 60 s, configurable via `--request-timeout` / `PMCP_REQUEST_TIMEOUT`);
  returns HTTP 504 on timeout.
- **Payload size limit**: `Content-Length > 10 MB` rejected with HTTP 413 before
  the body is read.
- **Windows signal handling**: `loop.add_signal_handler()` (POSIX-only) now
  guarded by `sys.platform != "win32"`; falls back to `signal.signal()`.
- CI mypy/ruff failures introduced by hardening changes.

## [1.9.0] - 2026-03-12

The `v1.9.0` tag holds only the `index-it-mcp` manifest entry and a provisioning test suite. Of the changes
below, the production hardening and the rmcp/Codex fix are in the `v1.9.1` tag; the Backstage catalog and the
maintenance trigger are in 1.9.2. PyPI has 1.9.0 since 2026-04-05, the day of the `v1.9.1` tag.

### Added
- **Production hardening**: authentication middleware, structured audit logging,
  sliding-window rate limiter (per-IP, configurable via env vars), and memory-leak
  fix for `_rl_store` cleanup.
- **Backstage catalog**: `catalog-info.yaml` and standard repo layout for
  Backstage/portal registration.
- **Consiliency maintenance trigger**: GitHub Actions workflow for scheduled
  maintenance worker.

### Fixed
- **rmcp/Codex HTTP transport compatibility** (closes #51): keep-alive SSE for
  session-less GETs; HTTP 202 for `notifications/initialized` without session ID;
  `_NullResponse` ASGI double-send guard.

## [1.8.1] - 2026-03-12

### Fixed
- README: corrected `pmcp setup` example to use `--mode http` (was `--mode sse`)
  and updated `pmcp doctor` comment to reflect HTTP transport.
- Test suite: resolved pre-existing failures (health isolation mock, subprocess
  PYTHONPATH, browser-invoke skip markers, ruff lint/format drift).
- Removed stale `TestBAMLSummarization` integration test (`generate_capability_summary`
  no longer makes outbound LLM calls since v1.8.0).

## [1.8.0] - 2026-03-11

### Changed
- **Transport**: Replaced deprecated SSE transport (`/sse`, `type: "sse"`) with MCP
  streamable-HTTP transport (`/mcp`, `type: "http"`). Eliminates the race condition
  where tool calls arrived before SSE session initialization completed.
  Update `~/.mcp.json`: `{"type":"http","url":"http://127.0.0.1:3344/mcp"}`
- **Capability routing**: Removed all outbound BAML/Groq LLM calls from
  `gateway.request_capability`. Replaced with three-tier pure-Python router:
  (1) sliding-window name match → single candidate, (2) category keyword match →
  all servers sorted by API-key availability, (3) not_available + search guidance.
  No API key required. New `pick_from_category` status added.
- `pmcp setup --mode sse` now generates `type: "http"` config (transport migration).

### Added
- **Background stale-version indexer**: pre-populates version check cache hourly so
  `catalog_search stale_updates` and `update_warning` fields are zero-latency.
- `stale_updates` field in `catalog_search` output listing servers with available updates.

### Fixed
- `fetch` manifest entry corrected: `@modelcontextprotocol/server-fetch` (404 on npm)
  → `uvx mcp-server-fetch` (PyPI).
- `pmcp doctor` and `pmcp setup` updated to probe/generate `/mcp` endpoint.

## [1.7.0] - 2026-03-11

### Added
- Background stale-version indexer task (see 1.8.0 above for details; released together).
- `stale_updates` field in `CatalogSearchOutput`.

### Changed
- Removed BAML outbound LLM calls from `request_capability` (see 1.8.0 above).

## [1.3.0] - 2026-01-23

### Added

- **Advanced LLM Features Documentation**: Comprehensive README section explaining optional Groq-powered capabilities
  - Semantic capability matching (vs keyword fallback)
  - LLM-generated tool summaries (vs static templates)
  - Dynamic code snippet generation
  - Step-by-step setup guide with Groq API key

- **Progressive Disclosure Integration Tests**: New test suite (`test_progressive_disclosure.py`)
  - Tests for all 8 workflow scenarios (Context7 + Playwright)
  - Coverage for search → describe → invoke workflow
  - Verification of naive prompt tool discovery

### Changed

- **Installation instructions**: Updated to prioritize `uv` as recommended package manager
- **baml-py dependency**: Updated to 0.215.2 for BAML compatibility

### Fixed

- BAML client version mismatch that prevented LLM features from working

## [1.1.0] - 2025-12-30

### Added

- **Code Execution Guidance System**: Multi-layered progressive disclosure to encourage models to use code patterns
  - **L0 (MCP Instructions)**: Brief philosophy about code execution (~30 tokens)
  - **L1 (Capability Cards)**: Ultra-terse code pattern hints during search (~8-12 tokens/card)
  - **L2 (Schema Cards)**: Optional code examples in tool details (~40-80 tokens/schema, opt-in)
  - **L3 (Methodology Resource)**: Full code execution guide (lazy-loaded via resource)

- **Guidance Configuration**: `~/.claude/gateway-guidance.yaml` for customization
  - Three levels: `off`, `minimal` (default), `standard`
  - Token budget estimation (~200 tokens in minimal mode)
  - Per-layer control for fine-grained configuration

- **Code Pattern Hints**: Keyword-based matching for common patterns
  - `loop` - For batch operations (navigate, create, update, list)
  - `filter` - For search/query operations that return many results
  - `if/else` - For conditional logic based on tool results
  - `try/catch` - For error-prone operations (invoke, execute, provision)
  - `poll` - For status checking and waiting operations

- **Code Snippet Templates**: 25+ static examples for common tools
  - Playwright browser automation
  - File system operations
  - GitHub API calls
  - Database queries
  - Optional LLM-generated examples via BAML for dynamic tools

- **CLI Commands**: New `pmcp guidance` command
  - `pmcp guidance` - Show current configuration and status
  - `pmcp guidance --show-budget` - Display token cost estimates

- **Comprehensive Tests**: 48 new test cases for guidance system
  - Configuration loading and validation
  - Token budget estimation
  - Pattern hint matching
  - Code snippet template loading
  - 86% test coverage for guidance modules

### Changed

- **MCP Server Instructions**: Updated to include code execution philosophy
- **Summary Templates**: Enhanced with progressive disclosure messaging
- **BAML Prompts**: Updated to emphasize code execution patterns

### Technical Details

- Token budget optimized: ~200 tokens in minimal mode (80% reduction vs naive approach)
- Hybrid static/LLM approach: Static templates for manifest tools, LLM generation for dynamic tools
- Graceful degradation: System works without BAML or missing template files
- No breaking changes: All existing functionality preserved

## [1.0.0] - 2025-12-29

### Added

- **MCP Gateway Server**: Meta-server that aggregates multiple MCP servers behind a single connection
- **Progressive Tool Discovery**: 9 gateway tools instead of exposing all downstream tools directly
  - `gateway.catalog_search` - Search available tools with filters
  - `gateway.describe` - Get detailed tool schemas
  - `gateway.invoke` - Call tools on downstream servers
  - `gateway.health` - Check server status
  - `gateway.refresh` - Reload server configurations
  - `gateway.request_capability` - Natural language capability matching
  - `gateway.sync_environment` - Detect available CLIs
  - `gateway.provision` - Install MCP servers on demand
  - `gateway.provision_status` - Track installation progress

- **BAML-Powered Capability Matching**: Intelligent matching of user requests to available CLIs or MCP servers
- **CLI Preference**: Prefers installed CLIs (git, docker, etc.) over MCP servers when appropriate
- **Dynamic Server Provisioning**: Install and connect to MCP servers at runtime via npx/uvx
- **Process Handoff**: Seamless adoption of npx-started servers into the gateway
- **Auto-Start Servers**: Playwright and Context7 servers start automatically
- **Server Manifest**: Curated list of 25+ MCP servers with install instructions
- **Policy Management**: Server/tool allowlists, denylists, and output processing

### Technical Details

- Pure Python implementation using `asyncio`
- JSON-RPC over stdio for MCP communication
- Supports both npm (npx) and Python (uvx) MCP servers
- Environment variable support for API keys via `.env` files

[Unreleased]: https://github.com/Consiliency/pmcp/compare/v9.0.0...HEAD
[9.0.0]: https://github.com/Consiliency/pmcp/compare/v8.2.0...v9.0.0
[8.2.0]: https://github.com/Consiliency/pmcp/compare/v8.1.0...v8.2.0
[8.1.0]: https://github.com/Consiliency/pmcp/compare/v8.0.0...v8.1.0
[8.0.0]: https://github.com/Consiliency/pmcp/compare/v7.1.0...v8.0.0
[7.1.0]: https://github.com/Consiliency/pmcp/compare/v7.0.0...v7.1.0
[7.0.0]: https://github.com/Consiliency/pmcp/compare/v6.0.0...v7.0.0
[6.0.0]: https://github.com/Consiliency/pmcp/compare/v5.0.0...v6.0.0
[5.0.0]: https://github.com/Consiliency/pmcp/compare/v4.0.1...v5.0.0
[4.0.1]: https://github.com/Consiliency/pmcp/compare/v4.0.0...v4.0.1
[4.0.0]: https://github.com/Consiliency/pmcp/compare/v3.1.0...v4.0.0
[3.1.0]: https://github.com/Consiliency/pmcp/compare/v3.0.3...v3.1.0
[3.0.3]: https://github.com/Consiliency/pmcp/compare/v3.0.2...v3.0.3
[3.0.2]: https://github.com/Consiliency/pmcp/compare/v3.0.1...v3.0.2
[3.0.1]: https://github.com/Consiliency/pmcp/compare/v3.0.0...v3.0.1
[3.0.0]: https://github.com/Consiliency/pmcp/compare/v2.7.3...v3.0.0
[2.7.3]: https://github.com/Consiliency/pmcp/compare/v2.7.2...v2.7.3
[2.7.2]: https://github.com/Consiliency/pmcp/compare/v2.7.1...v2.7.2
[2.7.1]: https://github.com/Consiliency/pmcp/compare/v2.7.0...v2.7.1
[2.7.0]: https://github.com/Consiliency/pmcp/compare/v2.6.0...v2.7.0
[2.6.0]: https://github.com/Consiliency/pmcp/compare/v2.5.2...v2.6.0
[2.5.2]: https://github.com/Consiliency/pmcp/compare/v2.5.1...v2.5.2
[2.5.1]: https://github.com/Consiliency/pmcp/compare/v2.5.0...v2.5.1
[2.5.0]: https://github.com/Consiliency/pmcp/compare/v2.4.1...v2.5.0
[2.4.1]: https://github.com/Consiliency/pmcp/compare/v2.4.0...v2.4.1
[2.4.0]: https://github.com/Consiliency/pmcp/compare/v2.3.0...v2.4.0
[2.3.0]: https://github.com/Consiliency/pmcp/compare/v2.2.1...v2.3.0
[2.2.1]: https://github.com/Consiliency/pmcp/compare/v2.2.0...v2.2.1
[2.2.0]: https://github.com/Consiliency/pmcp/compare/v2.1.1...v2.2.0
[2.1.1]: https://github.com/Consiliency/pmcp/compare/v2.1.0...v2.1.1
[2.1.0]: https://github.com/Consiliency/pmcp/compare/v2.0.1...v2.1.0
[2.0.1]: https://github.com/Consiliency/pmcp/compare/v2.0.0...v2.0.1
[2.0.0]: https://github.com/Consiliency/pmcp/compare/v1.22.0...v2.0.0
[1.22.0]: https://github.com/Consiliency/pmcp/compare/v1.21.1...v1.22.0
[1.21.1]: https://github.com/Consiliency/pmcp/compare/v1.21.0...v1.21.1
[1.21.0]: https://github.com/Consiliency/pmcp/compare/v1.20.0...v1.21.0
[1.20.0]: https://github.com/Consiliency/pmcp/compare/v1.19.4...v1.20.0
[1.19.4]: https://github.com/Consiliency/pmcp/compare/v1.19.3...v1.19.4
[1.19.3]: https://github.com/Consiliency/pmcp/compare/v1.19.2...v1.19.3
[1.19.2]: https://github.com/Consiliency/pmcp/compare/v1.19.1...v1.19.2
[1.19.1]: https://github.com/Consiliency/pmcp/compare/v1.19.0...v1.19.1
[1.19.0]: https://github.com/Consiliency/pmcp/compare/v1.18.0...v1.19.0
[1.18.0]: https://github.com/Consiliency/pmcp/compare/v1.17.1...v1.18.0
[1.17.1]: https://github.com/Consiliency/pmcp/compare/v1.17.0...v1.17.1
[1.17.0]: https://github.com/Consiliency/pmcp/compare/v1.16.0...v1.17.0
[1.16.0]: https://github.com/Consiliency/pmcp/compare/v1.15.0...v1.16.0
[1.15.0]: https://github.com/Consiliency/pmcp/compare/v1.14.2...v1.15.0
[1.14.2]: https://github.com/Consiliency/pmcp/compare/v1.14.1...v1.14.2
[1.14.1]: https://github.com/Consiliency/pmcp/compare/v1.14.0...v1.14.1
[1.14.0]: https://github.com/Consiliency/pmcp/compare/v1.13.1...v1.14.0
[1.13.1]: https://github.com/Consiliency/pmcp/compare/v1.12.0...v1.13.1
[1.13.0]: https://github.com/Consiliency/pmcp/commit/3912a6d5941e8f70970aa548d62fbc1e74c53dc4
[1.12.0]: https://github.com/Consiliency/pmcp/compare/v1.11.0...v1.12.0
[1.11.0]: https://github.com/Consiliency/pmcp/compare/v1.10.0...v1.11.0
[1.10.0]: https://github.com/Consiliency/pmcp/compare/v1.9.4...v1.10.0
[1.9.2]: https://github.com/Consiliency/pmcp/compare/v1.9.1...v1.9.2
[1.9.1]: https://github.com/Consiliency/pmcp/compare/v1.9.0...v1.9.1
[1.9.0]: https://github.com/Consiliency/pmcp/compare/v1.8.1...v1.9.0
[1.8.1]: https://github.com/Consiliency/pmcp/compare/v1.8.0...v1.8.1
[1.8.0]: https://github.com/Consiliency/pmcp/compare/v1.5.1...v1.8.0
[1.7.0]: https://github.com/Consiliency/pmcp/commit/7624219cbae13dbe36af1db359ff3a041e31193c
[1.3.0]: https://github.com/Consiliency/pmcp/commit/bf64e56519bac5f8966279b74754d96f73c88ccb
[1.1.0]: https://github.com/Consiliency/pmcp/compare/v0.1.1...v1.1.0
[1.0.0]: https://github.com/Consiliency/pmcp/releases/tag/v1.0.0
