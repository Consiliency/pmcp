# Upgrading from 8.x to 9.0

**Most people need to do nothing.** From pmcp 9.0 on, a server that runs a package of pmcp's catalog
inherits only the exported keys that are meant for it, not every key that you export. **You are affected
only if** one of these is true:

- you export keys where pmcp starts, and such a server uses one that the catalog does not list for it:
  [pass it on](#catalog-servers-inherit-only-their-own-exported-keys),
- you use `google-drive` with `GDRIVE_CREDENTIALS`:
  [its variable has another name](#google-drive-uses-gdrive_credentials_path),
- an entry in your `~/.mcp.json` or your own manifest overlay runs `npx my-server` or
  `npm exec my-server`, without `-y` and without a version:
  [npx may need one](#npx-needs--y-or-a-version-if-the-directory-has-that-program), or
- you use first-party Skills: [step 4](#what-to-do-for-90).

Everyone else can upgrade without any step. The [CHANGELOG](CHANGELOG.md) has every change. If you run
8.1 or older, start with the table in [the guide for 8.0](#which-guides-you-need-for-80): it names the
guides that you need before this one. You install once.

## What to do for 9.0

1. **See what concerns you.** Run the new version once, without installing it, in the directory in which
   you start pmcp and in each project that configures servers. The same variables have to be exported
   there as for the gateway:

   ```bash
   uvx --python 3.12 pmcp@9.0.0 doctor
   ```

   If your gateway gets a `-c` file, put `PMCP_CONFIG=/path/to/file` with its path before the command.

   Lines with `exported-keys` name the servers that you use and the exported variables that they do not
   get. Whether a server needs one of them, only you know; in most cases it does not. If 8.2.0 is
   installed, its own `pmcp doctor` says this in advance, in a line `coming in 9.0`. It leaves out a
   variable that another of your servers still gets, and does not know some forms of `npx`: one after
   `env`, or with `-yq`, `--yes=true`, `--no-audit` or `--no-fund`.

   Do not rely on `pmcp doctor` for the other two cases. It can name `GDRIVE_CREDENTIALS` if you export it,
   but not if it is stored or in a file. Look for it if you use `google-drive`, and for entries that start
   `npx` or `npm exec` without `-y` and without a version.

2. **Correct them** as the three sections below say. All of it works in 8.2.0 too, so you can do it before
   the upgrade. Keep `GDRIVE_CREDENTIALS` until you have upgraded, also in your files: 8.2.0 asks for it.

3. **Install the new version** as [the guide for 8.0](#install-800) says, and restart the gateway. To
   stay on 8.x for now, pin `pmcp<9`. Check that `pmcp --version` prints `pmcp 9.0.0` or later.

4. **With first-party Skills** (`PMCP_SKILLS_FIRST_PARTY=1`), the pin is another one, as with every
   release. The text of the packaged `gateway-health` skill is the same as in 8.2.0. Review the files,
   then [print the pin and export it](#first-party-skills-need-the-800-manifest-pin). For 9.0.0 it is
   `64f3c8d2bb967daf564ac7573d3ff3eaf35d9a3b34f5ebb4fa8c24d956d80954`.

If anything blocks you, [roll back to 8.2.0](#rolling-back-to-820).

## Catalog servers inherit only their own exported keys

**Am I affected?** Only if you export keys where pmcp starts. A key that you stored with `pmcp secrets set`,
or wrote in an entry, works as before. An exported one still goes to the server for which the catalog lists
it: `github` gets `GITHUB_PERSONAL_ACCESS_TOKEN`, and `postgres` gets `PGPASSWORD`. Variables that do not look
like a key, paths, proxies and the settings of the package managers, such as `NPM_TOKEN`, stay too.

It needs a step from you if a server uses a key that pmcp cannot know about. That is most likely where the
server runs other programs or code with your settings:

- `dbt`, if a profile reads a password from a variable of your own name,
- `kubernetes`, if your cluster's login runs a program that reads keys, such as `AWS_ACCESS_KEY_ID` and
  `AWS_SECRET_ACCESS_KEY`,
- `serena` and `browser-use`, if commands or code that they run need a key.

Servers that are not in the catalog, and programs that you installed and start by their own name, inherit what
they did before.

**How to see it.** `pmcp doctor` has the names, as [step 1](#what-to-do-for-90) says. The gateway's log has
them too: once when such a server starts, and again beside the error if it does not start.

**What to do.** If a server needs such a variable, name it in the `env` of its entry in `~/.mcp.json`, and
run `gateway.refresh`. You can do so in 8.2.0 already:

```json
{"mcpServers": {"kubernetes": {"env": {
  "AWS_ACCESS_KEY_ID": "${AWS_ACCESS_KEY_ID}",
  "AWS_SECRET_ACCESS_KEY": "${AWS_SECRET_ACCESS_KEY}",
  "AWS_SESSION_TOKEN": "${AWS_SESSION_TOKEN}"
}}}}
```

A login needs each of its variables, and `pmcp doctor` names them. Leave out a line for one that you do not
export.

- If a project's `.mcp.json` configures the server, write the line there and approve the file again. A file
  that you approved with such a line stays approved: the server gets what it got in 8.2.
- Beside an address from a project's `.env` files the line still passes on no key. The
  [guide for 8.1](#exported-keys-beside-an-address-from-a-projects-env-files) says what to do there.
- You need no line for a key that only a login line of your `~/.npmrc` needs: `npx` itself gets it, as
  [in 8.2](#npx-gets-the-login-that-your-npmrc-names), now for each catalog server that `npx` starts. Where that
  does not work, such as on Windows, with `uvx` or for `npx` after `env`, export the login as
  `NPM_TOKEN` or in a setting of the package manager, such as `UV_INDEX_..._PASSWORD`, or write it into
  that program's own file.

**How to verify.** Connect the server and use one of its tools. The line of `pmcp doctor` no longer names the
variable for this server. The [README](README.md#exported-keys-and-the-servers-of-the-catalog) has the exact
rules.

## `google-drive` uses `GDRIVE_CREDENTIALS_PATH`

**Am I affected?** You are if you stored or exported `GDRIVE_CREDENTIALS`, or wrote it in an entry or an
overlay. The server's program never read this name, only `GDRIVE_CREDENTIALS_PATH`, and otherwise looks for a
file in its own folder. pmcp now asks for the name that the program reads, and no longer for the other.

**What to do.** Give it the full path of the file that the program's sign-in saved:

```bash
pmcp secrets set GDRIVE_CREDENTIALS_PATH --scope user
```

If an entry, a project's `.mcp.json` or an overlay (as its `env_var`) has the old name, that is not enough.
After the upgrade, write the new name there in place of the old one, and approve a project's file again.

Otherwise, if you export `GDRIVE_CREDENTIALS_PATH` already, there is nothing to do. 9.0.0 itself does not
look for `GDRIVE_CREDENTIALS`, so you can remove it after the upgrade.

**How to verify.** A search in the server works. Without the path, pmcp does not start the server, and its
answer names `GDRIVE_CREDENTIALS_PATH`.

## npx needs `-y` or a version if the directory has that program

**Am I affected?** You are if you have such an entry, without a `cwd`, for example
`"command": "npx", "args": ["tsx", "/path/to/server.ts"]`, and one of these is true:

- you start pmcp in a directory that has a program or package of that name, or below one. That is
  common for a tool such as `tsx` in your own projects, and for a server that you develop there, with
  `npm link` or in a workspace,
- the server needs the directory's `.npmrc`, `node_modules/.bin` or Node version.

The servers of the catalog have `-y`, and so do most guides of vendors. Nothing changes for an entry in
a project's own `.mcp.json` or `.pmcp/manifest.yaml`, one with a `cwd`, `-y`, a version or
`--no-install`, or one that names a folder, such as `npx ./my-server`.

**What changed.** Up to 8.2, `npx my-server` ran whatever the directory had of that name, also if you
meant the package from the registry. Now pmcp does not start the server there, and the error says that
the folder has a program or package of its own. Elsewhere it starts as with `-y`, and
[takes nothing from the directory](#npx-takes-nothing-from-the-directory-pmcp-runs-in). What is
installed in your home directory itself still runs.

**What to do.** Write in the entry which one you mean. Both forms work in 8.x too.

| You mean | Write |
|---|---|
| the package from the registry, or what you installed with `npm install -g` or `npm link` | `-y` before the name: `"args": ["-y", "tsx", "/path/to/server.ts"]` |
| the one that a folder has | `"cwd"` with the full path of that folder. The server then starts there, with its `.npmrc` |

With `-y`, npm fetches a package of that name if you did not install it. So use `cwd` or `npm link` for a
server of your own that is not in your registry.

**How to verify.** Stop the gateway and run `pmcp status --probe` in the directory in which you start
it. It starts your servers, and shows this error for one that needs the change. While a gateway runs,
`pmcp status` and `gateway.health` show it after the first call of such a server.

## Rolling back to 8.2.0

Install 8.2.0 by its exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force --python 3.12 'pmcp==8.2.0'
# or, in the environment that has pmcp:
pip install 'pmcp==8.2.0'
uv pip install 'pmcp==8.2.0'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx` with a later version, write `uvx --python 3.12 pmcp@8.2.0` and
restart it. With `uv tool`, that version then stays pinned. To upgrade again, run
`uv tool install --force --python 3.12 pmcp`.

Lines such as `"AWS_SECRET_ACCESS_KEY": "${AWS_SECRET_ACCESS_KEY}"` can stay, and so can a `-y` or `cwd` that
you wrote in an entry: all of them work there too. These things are as before again:

- A server of the catalog inherits every key that you export, within the limits of 8.2.0.
- `google-drive` does not start without `GDRIVE_CREDENTIALS`, which can have any value, and a stored
  `GDRIVE_CREDENTIALS_PATH` does not reach its program. Write both in its entry in `~/.mcp.json`, or in the
  project's file if that has the entry, and approve that file again. This works in 9.0.0 too:

  ```json
  {"mcpServers": {"google-drive": {"env": {
    "GDRIVE_CREDENTIALS_PATH": "/full/path/to/credentials.json",
    "GDRIVE_CREDENTIALS": "unused"
  }}}}
  ```
- `npx my-server` runs what the directory has of that name.
- 8.2.0 has its own Skills pin,
  `0686571e75586c3f17702f216ffee37da50911ff90c51f67168133659e3e477e`.


# Upgrading from 8.1 to 8.2

With pmcp 8.2.0, an entry can pass on a variable that you exported, more names of variables count as
those of a key, and `npx` gets the login that your `.npmrc` names. **You are affected only if** one of
these is true:

- the `env` of a local server, or `server_env` or `extra_env` in a manifest overlay, has a line such as
  `"PGPASSWORD": "${PGPASSWORD}"`, with the same name on both sides:
  [the line passes on an exported variable](#name-in-env-passes-on-an-exported-variable),
- you export a variable whose name ends in `_HEADERS`, `_PW` or `_CREDS`, and a server that needs it is
  limited already, because pmcp takes its address from a project's `.env` or `.env.pmcp`, or an agent
  registered it: [more variables count as a key](#more-exported-variables-count-as-a-key),
- a server that `npx` starts is limited in that way by an address from a project's files, and a login
  line of your `~/.npmrc` names an exported variable, such as `_authToken=${CI_JOB_TOKEN}`:
  [`npx` can sign in again](#npx-gets-the-login-that-your-npmrc-names), and you need not do anything, or
- you use first-party Skills: [step 4](#what-to-do-for-82).

Everyone else can upgrade without any step. The [CHANGELOG](CHANGELOG.md) has every change. If you run an
older version, start with the table in [the guide for 8.0](#which-guides-you-need-for-80).

**The commands in this guide now use 9.0.0 or later.** So do steps 1 and 2 here, and then follow the
[guide for 9.0](#what-to-do-for-90), which has one more limit for the keys that you export. You install once.

## What to do for 8.2

1. **See which servers are affected.** Look for lines and variables with the commands in the first
   two sections below. Then run the new version once, without installing it, in the directory of each
   project that has a `.env` or `.env.pmcp`, or configures servers:

   ```bash
   uvx --python 3.12 pmcp@9.0.0 doctor
   uvx --python 3.12 pmcp@9.0.0 secrets check
   ```

   If your gateway gets a `-c` file, put `PMCP_CONFIG=/path/to/file` with its path before each command.

   A line of the first with `from the environment, because a project's .env files set` names a server
   and the exported variables that it does not get. Since 8.2.0 these can be more. Lines with
   `exported-keys` are about [the change in 9.0](#catalog-servers-inherit-only-their-own-exported-keys).
   The second says under `env_notes` which `${NAME}` in an `env` pmcp does not fill in, and why.
   Both look at the variables of your shell, not at those of the gateway's service. If only the service
   exports a variable, put it before each command too, such as `DB_PW=x`.

2. **Correct them** as the sections below say. Another place for an address, an entry of your own for
   a server that an agent registered, and a line such as `"PGPASSWORD": ""` work on 8.1.0 too, so you
   can do that before the upgrade. Write a new line such as `"PGPASSWORD": "${PGPASSWORD}"` only after
   it. Approve a project's `.mcp.json` again after you changed it.

3. **Install the new version** as [the guide for 8.0](#install-800) says, and restart the gateway. To
   stay on 8.1 for now, pin `pmcp==8.1.0`. Check that `pmcp --version` prints `pmcp 8.2.0` or later.

4. **With first-party Skills** (`PMCP_SKILLS_FIRST_PARTY=1`), the pin is another one, as with every
   release. The text of the packaged `gateway-health` skill is the same as in 8.1.0. Review the files,
   then [print the pin and export it](#first-party-skills-need-the-800-manifest-pin). For 8.2.0 it is
   `0686571e75586c3f17702f216ffee37da50911ff90c51f67168133659e3e477e`. 9.0.0 has
   [another one](#what-to-do-for-90).

If anything blocks you, [roll back to 8.1.0](#rolling-back-to-810).

## `${NAME}` in `env` passes on an exported variable

**Am I affected?** You are if the `env` of a local server, or `server_env` or `extra_env` in a
manifest overlay, has a line such as `"PGPASSWORD": "${PGPASSWORD}"`, with the same name on both
sides. Up to 8.1 the server got this text. Now it gets the variable that you exported where pmcp
starts, and nothing if you did not export it. This command finds such lines in your own files:

```bash
grep -nw '\([A-Za-z_][A-Za-z0-9_]*\)[^A-Za-z0-9_$]*:[^A-Za-z0-9_$]*[$]{\1}' \
  ~/.mcp.json ~/.claude/.mcp.json ~/.pmcp/manifest.yaml
```

It says so if you do not have one of these files, which is no problem. Give it the other files that
pmcp reads too: the one that you name with `-c` or `PMCP_CONFIG`, the one in `PMCP_MANIFEST_PATH`, and
a project's `.mcp.json` and `.pmcp/manifest.yaml`.

Lines under `headers`, and for the key of a catalog server, work as before.

If a script reads `ok` from `pmcp secrets check`: with such a line, and the variable only in your store,
it was `true` in 8.1.0 and is `false` now, because the server does not get the variable. `env_notes` in
the same answer says what to do.

**What to do.** Nothing, if the server is to have the variable. If it is not, write
`"PGPASSWORD": ""`: without a line, a server of 8.2 inherits what you export. A project's file that you
approved needs no new approval, because in 8.2 the line gives the server only what it would inherit
without it. In 9.0, a server of the catalog [needs the line](#catalog-servers-inherit-only-their-own-exported-keys)
for a key that the catalog does not list for it.

**How to verify.** Connect the server and read pmcp's log. It names a variable that is not exported.
The [README](README.md#passing-on-an-exported-variable) has the exact rules.

**If you go back to 8.1,** the server gets the text again. Write the value in its place, or take out
the line.

## More exported variables count as a key

**Am I affected?** You are if one of these servers reads such a variable, and you export it where
pmcp starts:

- a local server whose address is in a project's `.env` or `.env.pmcp`, such as `grafana` with
  `GRAFANA_URL` there and `GRAFANA_EXTRA_HEADERS` exported, or
- a server that an agent registered.

Examples for any server are `OTEL_EXPORTER_OTLP_HEADERS`, `ANTHROPIC_CUSTOM_HEADERS` and `DB_PW`. To
list the names that you export, without their values:

```bash
env | cut -d= -f1 | grep -iE '_(HEADERS|PW|CREDS)$'
```

**What changed.** These names count as those of a key, as `..._TOKEN` and `..._KEY` do. The two kinds
of servers above start without them. For every other server nothing changes in 8.2: it still inherits what
you export.

**What to do.**

- For an address in a project's files, and only if you trust it: put the address in another place, as
  [the guide for 8.1](#exported-keys-beside-an-address-from-a-projects-env-files) says.
- For a server that an agent registered: add it to your own `~/.mcp.json`. Your own entry inherits
  what you export. This is the only way: pmcp does not store a variable with such a name for the
  package, and `pmcp secrets set ACME_HEADERS --package @acme/example-server` refuses it.

Beside a project's address, a line such as `"GRAFANA_EXTRA_HEADERS": "${GRAFANA_EXTRA_HEADERS}"` in the
`env` does not help: it passes on only what the server would inherit without it.

**How to verify.** In the project's directory, `pmcp doctor` has no line with
`from the environment, because a project's .env files set` for the server. Nothing lists the variables
for a server that an agent registered: check that it does its work.

## `npx` gets the login that your `.npmrc` names

**Am I affected?** You are if your `~/.npmrc` takes the login for a registry from an exported
variable other than `NPM_TOKEN` or `NODE_AUTH_TOKEN`, in a line that starts with `//`, such as
`//registry.example.com/:_authToken=${CI_JOB_TOKEN}`, and a server that `npx` starts has its address
from a project's `.env` or `.env.pmcp`. In 8.1, `npx` did not see that variable, and could not get a
package that needs the login. Now `npx` gets it. The server does not, nor does an install script of
its package.

**What to do.** Nothing. If you exported the token as `NPM_TOKEN` for 8.1, or wrote it into `~/.npmrc`,
that still works. Keep it so if you use Windows or an `npx` of a version manager that starts another
one, such as that of asdf or volta, or if a project's `.mcp.json` or `.pmcp/manifest.yaml` configures
the server: `npx` does not get the variable there. Nor does it get one that another line of `~/.npmrc`
or an exported `npm_config_*` variable also names, such as in the address of `registry` or
`https-proxy`: npm would give that setting to the server. Name the variable only in the login line.
From 9.0 on, `npx` also gets it for a plain entry of a project: the
[README](README.md#exported-keys-beside-a-projects-address) says for which.

**How to verify.** In the project's directory, the line of `pmcp doctor` for the server contains
`npx itself gets CI_JOB_TOKEN`. pmcp's log has the same line.

**If you go back to 8.1,** use one of these two ways again.

## Prepare for 9.0

**If you install 9.0.0 or later now, follow the [guide for 9.0](#upgrading-from-8x-to-90) instead.** This
section is for those who stay on 8.2 for a while. There, each server of the catalog still inherits every key
that you export, within the limits above. In 9.0 it inherits only those that are meant for it.

**How to see it.** `pmcp doctor` of 8.2.0 has a line `coming in 9.0` if a server that you use will lose a
variable, with the names of both. [Step 1](#what-to-do-for-90) says what it leaves out. The gateway's log has
the number of variables at each start.

**What to do.** Most people need to do nothing. If a server needs such a variable, name it in the `env` of its
entry, as [the guide for 9.0](#catalog-servers-inherit-only-their-own-exported-keys) shows. This works in 8.2
too, and the variable then leaves the line of `pmcp doctor`, unless `dbt`, `kubernetes`, `serena` or `browser-use`
will lose it too: add it there as well, if that one needs it.

## Rolling back to 8.1.0

Install 8.1.0 by its exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force --python 3.12 'pmcp==8.1.0'
# or, in the environment that has pmcp:
pip install 'pmcp==8.1.0'
uv pip install 'pmcp==8.1.0'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx` with a later version, write `uvx --python 3.12 pmcp@8.1.0` and
restart it. With `uv tool`, that version then stays pinned. To upgrade again, run
`uv tool install --force --python 3.12 pmcp`. An address that you moved, and an entry that you wrote for
a server that an agent registered, can stay. These things are as before again:

- A server gets a line such as `"PGPASSWORD": "${PGPASSWORD}"` as this text, not the variable. Write the
  value in its place, or take out the line: without it, the server inherits what you export, within the
  limits of 8.1.0.
- A variable whose name ends in `_HEADERS`, `_PW` or `_CREDS` does not count as a key for that reason.
- `npx` does not get the login for a server beside a project's address, apart from `NPM_TOKEN` and
  `NODE_AUTH_TOKEN`. Use one of [the two ways of 8.1](#exported-keys-beside-an-address-from-a-projects-env-files).
- `pmcp doctor` and the log say nothing about 9.0.
- `gateway.config_status` fails if `autoStart` names a server that pmcp does not know. Take out the name.
- 8.1.0 has its own Skills pin,
  `36143386a0d73db3cbc687f8a851ab6b78761bdb67b99803b432bfc6b128b93b`.


# Upgrading from 8.0 to 8.1

pmcp 8.1.0 limits what a local server takes from the directory in which pmcp runs, and which of your
exported keys it inherits. **You are affected only if** one of these is true:

- a project's `.env` or `.env.pmcp` has the address of a server, and that server signs in with a key
  or password that you export, or your `~/.npmrc` takes the login for a registry from an exported
  variable such as `${GITHUB_TOKEN}` (`${NPM_TOKEN}` works as before):
  [exported keys](#exported-keys-beside-an-address-from-a-projects-env-files),
- a project has settings, packages or programs of npm that a server used, or a Node version of its
  own: [npx](#npx-takes-nothing-from-the-directory-pmcp-runs-in),
- you run an agent, a terminal or a script as a server, and it signs in to this gateway:
  [pmcp's own tokens](#pmcps-own-tokens-are-not-passed-on), or
- you use first-party Skills: [step 4](#what-to-do-for-81).

Everyone else can upgrade without any step. The [CHANGELOG](CHANGELOG.md) has every change. If you
run an older version, start with the table in [the guide for 8.0](#which-guides-you-need-for-80).

**The commands in this guide now use 9.0.0 or later.** So do steps 1 and 2 here, then steps 1 and 2 of the
[guide for 8.2](#what-to-do-for-82), and then follow the [guide for 9.0](#what-to-do-for-90). You install once.
Since 8.2.0, `npx`
[gets the login that your `.npmrc` names](#npx-gets-the-login-that-your-npmrc-names) again in most
cases, so the steps for `~/.npmrc` in this guide are only for the cases that are left.

## What to do for 8.1

1. **See which servers are affected.** In the directory of each project that has a `.env` or
   `.env.pmcp`, run the new version once, without installing it:

   ```bash
   uvx --python 3.12 pmcp@9.0.0 doctor
   ```

   If your gateway gets a `-c` file, put `PMCP_CONFIG=/path/to/file` with its path before the command.

   A line with `from the environment, because a project's .env files set` names a server and the
   exported variables that it no longer gets. Whether the server needs one of them, only you know. The
   command looks at the variables of your shell, not at those of the gateway's service. If only
   the service exports a key, put the key before the command too, such as `PGPASSWORD=x`.

   No command finds the other two cases. Read [npx](#npx-takes-nothing-from-the-directory-pmcp-runs-in)
   if you start pmcp in a directory with a `.npmrc`, a `package.json`, a `node_modules` or a file that
   sets a Node version, or below one, and [pmcp's own tokens](#pmcps-own-tokens-are-not-passed-on) if an agent,
   a terminal or a script is one of your servers.

2. **Correct them** as the three sections below say. All their steps work on 8.0.0 too, so you can do
   them before the upgrade. Approve a project's `.mcp.json` again after you changed it.

3. **Install the new version** as [the guide for 8.0](#install-800) says, and restart the gateway. To
   stay on 8.0 for now, pin `pmcp==8.0.0`. Check that `pmcp --version` prints `pmcp 8.1.0` or later.

4. **With first-party Skills** (`PMCP_SKILLS_FIRST_PARTY=1`), the pin is another one, as with every
   release: the packaged `gateway-health` skill explains a new note in `next_step`. Review the files,
   then [print the pin and export it](#first-party-skills-need-the-800-manifest-pin). For 8.1.0 it is
   `36143386a0d73db3cbc687f8a851ab6b78761bdb67b99803b432bfc6b128b93b`. 9.0.0 has
   [another one](#what-to-do-for-90).

If anything blocks you, [roll back to 8.0.0](#rolling-back-to-800).

## Exported keys beside an address from a project's `.env` files

**Am I affected?** You are if pmcp takes the address of a local server from a project's `.env` or
`.env.pmcp`, and one of these is true. That file is also where `pmcp secrets set NAME --scope project`
and `gateway.auth_connect` with `scope="project"` store the address.

- The server signs in with a key or password that you export where pmcp starts, and that is neither
  in the address nor named in the server's catalog entry. The table has examples.
- `npx` starts the server, and your `~/.npmrc` takes the login for a registry from an exported
  variable such as `${GITHUB_TOKEN}`. The server itself need not use an exported key. `${NPM_TOKEN}`
  and `${NODE_AUTH_TOKEN}` work as before.

| Server | Address in the project's files | Exported, and no longer inherited beside it |
|---|---|---|
| `postgres` | `POSTGRES_URL` without a password | `PGPASSWORD` |
| `mysql` | `MYSQL_HOST` | `MYSQL_PWD`, `MYSQL_PASSWORD` |
| `redis` | `REDIS_URL` without a password | `REDIS_PASSWORD`, `REDIS_PWD` |
| `grafana` | `GRAFANA_URL` | `GRAFANA_PASSWORD`, `GRAFANA_API_KEY` |
| `mongodb` | `MDB_MCP_CONNECTION_STRING` with an AWS sign-in | `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` |
| `aws-kb-retrieval` | `AWS_REGION` | `AWS_SESSION_TOKEN` |
| `dbt` | `DBT_HOST` | passwords that your dbt profiles read from the environment |
| `sentry` | `SENTRY_HOST` | `OPENAI_API_KEY` and keys of other model providers |
| `argocd`, `clickhouse`, `confluence`, `dynatrace`, `elasticsearch`, `home-assistant`, `jira`, `meilisearch`, `neo4j`, `qdrant`, `snowflake` | their address, site or account | every key that the entry does not name |
| a server from your own or a project's `.pmcp/manifest.yaml` | the value of its `env_var`, if that is no key's name | every key, such as `GITHUB_TOKEN` |

This is often so in CI, where the job exports the keys and the address is in a file of the
repository. You are not affected if the address is exported, in your user store or in the server's
entry, or if the project's files give the server only a key or an ID, such as
`AZURE_SUBSCRIPTION_ID`, `BIGQUERY_PROJECT` or `XERO_CLIENT_ID`.

**What changed.** Such a server starts without the exported variables that look like a key by their
name, or that are a URL with a login in it. It may then fail to sign in. It still gets the variables
that its catalog entry names, `GOOGLE_APPLICATION_CREDENTIALS`, `SSH_AUTH_SOCK`, proxy settings and
those of the package managers, such as `NPM_TOKEN`. For every other server nothing changes in 8.1 and 8.2:
it still inherits what you export, unless an agent registered it. From 9.0 on, a server of the catalog gets
[only the keys that are meant for it](#catalog-servers-inherit-only-their-own-exported-keys).

**What to do.** Only if you trust the address, choose one:

- For this project: write the address in the `env` of the server's entry in the project's
  `.mcp.json`, and run `pmcp trust approve` for that file. Or put the password in the address in
  `.env`, if it can hold one, as `POSTGRES_URL` and `REDIS_URL` can. A server with its address in
  the project's entry gets the keys that you export, not those in your user store. From 9.0 on, a
  server of the catalog also [needs a line](#catalog-servers-inherit-only-their-own-exported-keys) for
  a key that it needs and that the catalog does not list for it.
- For every project: export the address where pmcp starts, or store it:

  ```bash
  pmcp secrets set POSTGRES_URL --scope user
  ```

  It is then used in all your projects, also where a project's `.env` has another one. If the
  server's main key is from the project's files, as `SENTRY_AUTH_TOKEN` can be, only the export counts
  for `SENTRY_HOST`.

If your `~/.npmrc` takes the login for a registry from another exported variable, such as
`${GITHUB_TOKEN}`, `npx` of 8.1.0 does not see it for such a server either.
[From 8.2.0 on it does](#npx-gets-the-login-that-your-npmrc-names), with a few exceptions. For 8.1.0, and
for these, write the token itself into
`~/.npmrc`, or export it as `NPM_TOKEN` and name that one there.

Then run `gateway.refresh`. After you exported something, restart pmcp instead.

**How to verify.** In the project's directory, `pmcp doctor` has no line with
`from the environment, because a project's .env files set` for the server. It looks at the variables
of your shell, not at those of the gateway's service, whose log has the same line. The line stays if
you put the password in the address, or changed only your `~/.npmrc`. Then check that the server
starts and can sign in.

## npx takes nothing from the directory pmcp runs in

**What changed.** A server that `npx` or `npm exec` fetches takes nothing from the directory in
which pmcp runs, or from those above it: no `.npmrc`, no `package.json`, no `node_modules`. This is
so for the servers of the catalog, those an agent registered, and each entry without a `cwd` whose
`command` is `npx` or `npm`, also behind `cmd /c`, and whose `args` have `-y` or name a version. The
server itself still starts in that directory. npm 7 or newer is needed.

**What to do.** Look at the directories in which you start pmcp, and at the entries with `npx` in the
`.mcp.json` there and in your `~/.mcp.json`.

| You have | What to do |
|---|---|
| a project `.npmrc` with the registry or the login for a server's package | Move those lines to your `~/.npmrc`, for example `@my-company:registry=https://npm.example.com/` and the login that belongs to it ([if it is in a variable](#exported-keys-beside-an-address-from-a-projects-env-files)). Or give the server's entry a `cwd`. |
| an entry such as `npx -y my-server` that is meant to run the copy in the project's `node_modules` | Give the entry a `cwd`; in a project's `.mcp.json`, `"cwd": "."` is the project. Otherwise npm fetches the package from your registry, maybe in another version. |
| a server that calls programs such as `eslint` or `tsc` from the project's `node_modules/.bin` | Give the entry a `cwd`. That folder is not on the server's `PATH` otherwise. |
| a Node version set only for the project (asdf, mise, volta, nodenv) | Set a default version too, or give the entry a `cwd`. |
| `NODE_OPTIONS` exported with a package that only the project has installed, such as `--import tsx` | Write the full path of its file there, or give the entry a `cwd`. pmcp does not start such a server otherwise, and says so. |

Up to 8.2 ([9.0 changes it](#npx-needs--y-or-a-version-if-the-directory-has-that-program)), an entry
without `-y` and without a version, such as `npx my-server`, needs no change, also with
`yes=true` in your `~/.npmrc`, nor does one that names a folder, such as `npx ./my-server`.

npm keeps packages that it fetched earlier in `~/.npm/_npx`, and may use them again. To have all of
them fetched again, delete that folder.

**How to verify.** The server starts, for example at a call of one of its tools. If it does not, run
pmcp with `--log-level debug`: its log then has npm's own message, such as `E404` with the address of
the registry that npm asked.

## pmcp's own tokens are not passed on

**Am I affected?** You are if you run an agent, a terminal or a script as a server, and it signs in
to this gateway with the `PMCP_AUTH_TOKEN` it inherited. A client that `pmcp setup` configured reads
the token from that variable, so one that runs inside such a server gets HTTP 401.

**What changed.** No program that pmcp starts inherits `PMCP_AUTH_TOKEN` or `PMCP_FEEDBACK_TOKEN`.

**What to do.** Write the token in the `env` of that server's entry, in your own `~/.mcp.json`. pmcp
does not fill in `${PMCP_AUTH_TOKEN}` there.

**How to verify.** The program inside that server connects to the gateway again.

## Rolling back to 8.0.0

Install 8.0.0 by its exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force --python 3.12 'pmcp==8.0.0'
# or, in the environment that has pmcp:
pip install 'pmcp==8.0.0'
uv pip install 'pmcp==8.0.0'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx` with a later version, write `uvx --python 3.12 pmcp@8.0.0` and
restart it. With `uv tool`, that version then stays pinned. To upgrade again, run
`uv tool install --force --python 3.12 pmcp`. What you did in step 2 can stay. Three things are as
before again:

- A server inherits the keys that you export also beside an address from a project's `.env` files, and
  `PMCP_AUTH_TOKEN` and `PMCP_FEEDBACK_TOKEN`, unless an agent registered it.
- `npx` reads the `.npmrc`, `package.json` and `node_modules` of the directory that pmcp runs in.
- 8.0.0 has its own Skills pin,
  `05d7cf9e412b832843c88fc268762d91d4c523a811754401040e58a6931e22fa`.


# Upgrading from 7.x to 8.0

pmcp 8.0.0 is a major release because it needs Python 3.12 or newer. It also changes what a
project's `.env` files give to a server for which you have settings or a key of your own. You are
affected if:

- pmcp runs on Python 3.10 or 3.11,
- a project's `.env` or `.env.pmcp` has an address, an ID or an account for a server, and you have
  arguments, variables or an exported key of your own for that server,
- you run pmcp in a container or from a checkout with `uv.lock`, which get a newer MCP SDK, or
- you use first-party Skills.

Everyone else can upgrade without any other step. **7.x gets no more fixes,** so the upgrade is
recommended for everyone.

**The commands in this guide now use 9.0.0 or later.** So read the
[guide for 8.1](#upgrading-from-80-to-81), the [guide for 8.2](#upgrading-from-81-to-82) and the
[guide for 9.0](#upgrading-from-8x-to-90) too. They are short, and most people are not affected. You
install once.

This guide has a section for every item in the CHANGELOG's *Upgrade notes* for 8.0.0, in the same
order. Each one answers four questions: **Am I affected?**, **What changed**, **What to do**, and
**How to verify**. The [CHANGELOG](CHANGELOG.md) has the full detail. Above this guide are
[the one for 9.0](#upgrading-from-8x-to-90), [the one for 8.2](#upgrading-from-81-to-82) and [the one for 8.1](#upgrading-from-80-to-81). Below it are [the one for 7.1](#upgrading-from-70-to-71), the
[6.x to 7.0 guide](#upgrading-from-6x-to-70), the [5.x to 6.0 guide](#upgrading-from-5x-to-60) and the
[4.x to 5.0 guide](#upgrading-from-4x-to-50).

## Which guides you need for 8.0

| You run now | Read and do, in this order |
|---|---|
| 8.2.0 | Not this guide: read [the one for 9.0](#upgrading-from-8x-to-90) |
| 8.1.0 | Not this guide: steps 1 and 2 of [the one for 8.2](#what-to-do-for-82), then [the one for 9.0](#what-to-do-for-90). You install once |
| 8.0.0 | Not this guide: steps 1 and 2 of [the one for 8.1](#what-to-do-for-81), then the row for 8.1.0 |
| 7.1.0 | Steps 1 and 2 of the guides [for 8.1](#what-to-do-for-81), [for 8.2](#what-to-do-for-82) and [for 9.0](#what-to-do-for-90), then the [checklist for 8.0](#upgrade-checklist-for-80) |
| a build from `main` after 7.1.0 | The same. You may have done some of the steps already |
| 7.0.0 | Steps 1 and 2 of [the guide for 7.1](#what-to-do-for-71), then the row for 7.1.0 |
| 4.x, 5.x or 6.0.0 | The guides in between, see [From 4.x or 5.x to 7.0](#from-4x-or-5x-to-70), then the row for 7.1.0. You install once |
| 3.x or 2.x | First the archived guides that [the table for 7.0](#which-guides-you-need-for-70) names |

## Upgrade checklist for 8.0

### Before you upgrade to 8.0

1. **See which Python runs pmcp.** [The section below](#pmcp-needs-python-312-or-newer) has a command
   for each kind of installation. On an older one, the usual upgrade commands report no error and
   leave you on 7.x.

2. **See which servers lose a value from a project's files.** In the directory of each project that
   has a `.env` or `.env.pmcp`, run the new version once, without installing it:

   ```bash
   uvx --python 3.12 pmcp@9.0.0 doctor
   ```

   Look for lines with `in a project's .env files, not used`, and for failed ones with
   `project_configured`. Each names a server and a variable. Look also for `from user store` at a
   variable that the project's files have too: if you stored another value, yours may count now where
   the project's did. The command does not say so. Compare the two values.
   If your gateway gets a `-c` file, put `PMCP_CONFIG=/path/to/file` with its path before the command.
   It looks at the variables of your shell, not at those of the gateway's service. If only the
   service exports a key, put the key before the command too, such as `MYSQL_PASS=x`: the name
   counts here, not the value.

3. **Give those servers the value you want in another way,** as
   [the section below](#a-projects-env-files-count-less-beside-your-own-settings-and-keys) says.
   7.1.0 accepts all of it, so you can do it before the upgrade.

### Install 8.0.0

4. **Install the new version,** in the way you installed pmcp:

   | You installed with | Command |
   |---|---|
   | `uv tool install pmcp` | `uv tool install --force --python 3.12 pmcp`. uv downloads that Python if you have none. Name a newer one if you prefer it |
   | `pip install pmcp` | `pip install --upgrade pmcp`, in the same environment if it has Python 3.12 or newer, else [in a new one](#pmcp-needs-python-312-or-newer) |
   | `uv pip install pmcp` | `uv pip install --upgrade pmcp`, in the same environment if it has Python 3.12 or newer, else [in a new one](#pmcp-needs-python-312-or-newer) |
   | nothing: a client or service runs `uvx pmcp`, with or without a version | write `uvx --python 3.12 pmcp@9.0.0` there, and for `pmcp` in the commands of this guide |
   | a container | build the image again, see [Python](#pmcp-needs-python-312-or-newer) |

   To stay on 7.x for now, use `uv tool install --force 'pmcp<8'`, `pip install 'pmcp<8'`,
   `uv pip install 'pmcp<8'` or `uvx pmcp@7.1.0`, and pin `pmcp<8` in any requirements file or
   lockfile that installs pmcp.

5. **Restart the gateway,** with `systemctl --user restart pmcp`. If a client starts pmcp itself,
   restart the client. **Check that `pmcp --version` prints `pmcp 8.0.0` or later.** If it prints an
   older version, pmcp still runs on an older Python.

### After the upgrade to 8.0

6. **Check the servers,** in each project's directory:

   ```bash
   pmcp secrets check
   pmcp doctor
   ```

7. **With first-party Skills,** review them and export the
   [new pin](#first-party-skills-need-the-800-manifest-pin).

If anything blocks you, [roll back to 7.1.0](#rolling-back-to-710).

<a id="unreleased-after-710"></a>

## Breaking changes in 8.0

### pmcp needs Python 3.12 or newer

**Am I affected?** You are if pmcp runs on Python 3.10 or 3.11, for example the system Python of
Debian 12 or Ubuntu 22.04. To see which one it is, run the line for your installation:

```bash
"$(uv tool dir)/pmcp/bin/python" --version    # a uv tool install
python3 --version                              # a pip install, in its environment
uvx --from pmcp python --version               # a client or service that runs uvx pmcp
```

`uvx pmcp` takes the first Python that uv finds, also if a newer one is on the computer, and the last
pmcp that runs on it. The container image that you build from this repository already has Python 3.12.

**What changed.** pmcp 7.x also runs on 3.10 and 3.11; 8.0.0 does not. Nothing tells you: on an older
Python, `pip install --upgrade pmcp`, `uv tool upgrade pmcp`, `pmcp upgrade` and `uvx pmcp` report no
error and stay on the last 7.x, which gets no more fixes. Only a command that names the version, such
as `uvx pmcp@9.0.0` or `uvx pmcp@latest`, fails there.

**What to do.** It depends on how you installed pmcp:

- **uv tool:** install it again with a newer Python. uv downloads one if you have none:

  ```bash
  uv tool install --python 3.12 pmcp
  ```

- **uvx:** where a client or service runs `uvx pmcp`, name the Python there. uv downloads this one too:

  ```bash
  uvx --python 3.12 pmcp
  ```

- **pip:** make a new environment with Python 3.12 or newer and install pmcp there. If a service or a
  client starts pmcp by its path, give it the new path:

  ```bash
  python3.12 -m venv ~/pmcp-venv
  ~/pmcp-venv/bin/pip install pmcp
  ```

  Without a Python 3.12, uv can fetch one:

  ```bash
  uv venv --python 3.12 ~/pmcp-venv
  uv pip install --python ~/pmcp-venv pmcp
  ```

- **container:** build the image again from a clone of the new version. If you have a `Dockerfile` of
  your own that installs pmcp, let it start from an image with Python 3.12 or newer, such as
  `python:3.12-slim`.

Your configuration, approvals and stored keys stay as they are. You can do all this before the
upgrade: 7.x runs on 3.12 too.

**How to verify.** Restart the gateway. `pmcp --version`, or `uvx --python 3.12 pmcp --version`,
prints the new version, and the command at the top prints Python 3.12 or newer.

### A project's `.env` files count less beside your own settings and keys

**Am I affected?** You are if a project's `.env` or `.env.pmcp` has an address, an ID or an account
for a local server, such as `GRAFANA_URL`, `MYSQL_HOST` or `SENTRY_HOST`, you have not set that value
yourself, and one of these is so. If an approved file of the project configures the server, a value that
you only stored is as good as not set.

- Your `~/.mcp.json`, `-c` file or `~/.pmcp/manifest.yaml` (or the overlay that `PMCP_MANIFEST_PATH`
  names) has variables for that server, or arguments other than the catalog's. A version alone does
  not count.
- You export a key that goes to that address, such as `GRAFANA_SERVICE_ACCOUNT_TOKEN` or `MYSQL_PASS`.
  This concerns `argocd`, `clickhouse`, `dbt`, `grafana`, `meilisearch`, `mysql`, `neo4j`, `qdrant` and
  `snowflake`, also if an approved file of the project configures the server.

You are also affected if one of these is so, and you **stored another value yourself** than the one in
the project's files, for a variable such as `SENTRY_HOST`, `SNOWFLAKE_ACCOUNT` or `SLACK_TEAM_ID`. Up to
7.1.0 the project's counted if the server's key came from the project's files too. Now yours counts.

You are not affected if the project is your home directory, or by a key that you only stored.

**What changed.** In both cases the project's `.env` files give the server its key and nothing else.
For the rest it starts as in a directory without these files. So it may use the address or account that
you stored, use a default address of its own, or not start if it needs the value.

**What to do.** [Step 2 of the checklist](#before-you-upgrade-to-80) lists the servers and the
variables. For each one, do one of these:

| The value is for | What to do |
|---|---|
| all your projects | Export it where the gateway starts, or run `pmcp secrets set GRAFANA_URL --scope user`, or write it in the `env` of your own entry for the server. |
| a server that an approved file of the project configures | Write it in the `env` of the server's entry in the project's `.mcp.json`, and approve the file again. Or export it. Your store does not count for such a server. |
| one project, and you exported the key | Give the project a key of its own, with `pmcp secrets set GRAFANA_SERVICE_ACCOUNT_TOKEN --scope project`, and do not export yours. Then the address in the project's `.env` counts. |
| one project, and you have an entry or a stored value of your own for the server | Write it in the `env` of the server's entry in the project's `.mcp.json`, and approve that file. This entry takes the place of yours in `~/.mcp.json` or the `-c` file, so repeat your arguments in it, such as `--read-only`. Export your key and your other values: your store does not count for it. If your arguments are in your own manifest overlay, write the full `command` and `args`. |

Do not write an address with a password in it in the project's `.mcp.json`. Then run
`gateway.refresh`, or restart pmcp.
[The README](README.md#your-own-settings-and-a-projects-env-files) has the rules in full.

**How to verify.** `pmcp doctor`, run in the project's directory, has no line with
`in a project's .env files, not used` or `project_configured` for the server. Where it says
`from user store`, the value you stored is the one you want. If you wrote an entry in the project's
`.mcp.json`, it has all the arguments and variables that the server needs: `pmcp doctor` does not name
one that is only in your own entry.

### The container image and checkouts get MCP Python SDK 2.4.1

**Am I affected?** You are if you run pmcp in a container or from a checkout with `uv.lock`, and a
program of yours reads the answers to malformed requests, or you connect to streamable HTTP servers
that send very large events. A new installation on Python 3.11 or newer had this SDK already. One that
was only upgraded may have an older one.

**What changed.**

- `PMCP_MAX_SSE_EVENT_SIZE_BYTES` counts for every streamable HTTP server. An event over it closes
  the connection to that server.
- Over HTTP, a request on an `initialize` connection that is JSON but no JSON-RPC message gets the error
  code `-32600`. It was `-32602`. Over stdio, a malformed request with a `method` and an `id` gets
  `-32600` too. It got no answer.
- The answer to `initialize` has no empty `experimental` in its `capabilities`.

**What to do.** In a program that reads these answers, accept `-32600` as well as `-32602`. If a server
sends larger events that you need, set `PMCP_MAX_SSE_EVENT_SIZE_BYTES` to a larger number where the
gateway starts. If you pinned `mcp` or `httpx2` beside pmcp, allow `mcp>=2.4.1` and `httpx2>=2.10.0`.

**How to verify.** The first call to a streamable HTTP server logs a line with `mcp_sdk=2.4.1` or later
and `enforcement=supported`.

### First-party Skills need the 8.0.0 manifest pin

**Am I affected?** Only if you set `PMCP_SKILLS_FIRST_PARTY=1`. First-party Skills are off by
default.

**What changed.** The packaged `gateway-health` skill now says where an address goes if a project
configures the server. So the SHA-256 of `pmcp/skills/builtin/manifest.json` is another one, as with
every release. With the pin of 7.1.0, `skills/list` is empty.

**What to do.** Review the files in `pmcp/skills/builtin` of the installed package. Then print the pin
with the Python environment pmcp is installed in, and export it in the gateway's own environment:

```bash
"$(uv tool dir)/pmcp/bin/python" -m pmcp.skills.upstream    # a uv tool install
python3 -m pmcp.skills.upstream                              # a pip install
systemctl --user edit pmcp    # Environment=PMCP_SKILLS_FIRST_PARTY_SHA256=<printed value>
systemctl --user restart pmcp
```

For 8.0.0 it prints `05d7cf9e412b832843c88fc268762d91d4c523a811754401040e58a6931e22fa`. 9.0.0 has
[another one](#what-to-do-for-90).

**How to verify.** On the modern streamable HTTP route, `skills/list` lists the packaged
`gateway-health` skill. An empty list usually means that the pin does not match the installed
version.

## Rolling back to 7.1.0

Install 7.1.0 by its exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force 'pmcp==7.1.0'
# or, in the environment that has pmcp:
pip install 'pmcp==7.1.0'
uv pip install 'pmcp==7.1.0'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx pmcp` with a later version, write `uvx pmcp@7.1.0` and restart it.
With `uv tool`, that version then stays pinned. To upgrade again, run
`uv tool install --force --python 3.12 pmcp`.

### Undo what you changed for 8.0

What you configured, approved or stored works in 7.1.0 as it is, except the Skills pin. "Reverse:"
means there is something to do before you restart on 7.1.0.

<!-- rollback-table -->
| Section | On 7.1.0 |
|---|---|
| [pmcp needs Python 3.12 or newer](#pmcp-needs-python-312-or-newer) | Safe on 7.1.0: it runs on Python 3.12 and newer too. |
| [A project's `.env` files count less beside your own settings and keys](#a-projects-env-files-count-less-beside-your-own-settings-and-keys) | Safe on 7.1.0: what you exported, stored or wrote in an entry can stay. An address in a project's `.env` files counts again for every server, for some before the one you stored. |
| [The container image and checkouts get MCP Python SDK 2.4.1](#the-container-image-and-checkouts-get-mcp-python-sdk-241) | Safe on 7.1.0: it runs with this SDK too. An image or checkout of 7.1.0 has the older one again. |
| [First-party Skills need the 8.0.0 manifest pin](#first-party-skills-need-the-800-manifest-pin) | Reverse: 7.1.0 has its own pin, `04a4d4e980bf43e0ea815eafa6f48552bcd0af716b6b67f4fc184f24ed8d16bf`. Export that value. `python -m pmcp.skills.upstream` prints it there. |


# Upgrading from 7.0 to 7.1

pmcp 7.1.0 sets clearer limits between your own files and those of a project. **You are affected
only if both say something about the same server,** or if you use first-party Skills:

- `pmcp trust list` shows a project's `.mcp.json` or `.pmcp/manifest.yaml`, and
- your own `~/.pmcp/manifest.yaml`, `~/.mcp.json` or `-c` file has an entry or a variable for one of
  the servers in it.

Everyone else can upgrade without any of the steps below, unless you use a `registry-cache.json`
([see the end of the steps](#what-to-do-for-71)). If you work with project files, the upgrade is
recommended. The [CHANGELOG](CHANGELOG.md) has every change. If you run an older version, start with
the table in [the guide for 7.0](#which-guides-you-need-for-70).

**The commands in this guide now use 9.0.0 or later,** and 7.x gets no more fixes. So do steps 1 and 2
here, then steps 1 and 2 of the guides [for 8.1](#what-to-do-for-81), [for 8.2](#what-to-do-for-82) and
[for 9.0](#what-to-do-for-90), and the [checklist for 8.0](#upgrade-checklist-for-80). You
install once.

## What to do for 7.1

1. **See which servers are affected.** In the directory of each project whose file you approved,
   run the new version once, without installing it:

   ```bash
   uvx --python 3.12 pmcp@9.0.0 secrets check
   uvx --python 3.12 pmcp@9.0.0 trust approve --dry-run .pmcp/manifest.yaml
   ```

   If your gateway gets a `-c` file, put `PMCP_CONFIG=/path/to/file` with its path before each command.

   The first lists, under `unavailable_servers`, each server that this version does not start, and
   what to do. It names one missing value per server at a time, so run it again after step 2. The second,
   for a project that has this file, approves nothing. It says `your own config has one` for each
   server that pmcp starts as your own file has it, without what the project's file adds. Both
   look at the variables of your shell, not at those of the gateway's service.

2. **Correct them:**

   | You see | What to do |
   |---|---|
   | a variable that is `stored, not used` | Your own `~/.pmcp/manifest.yaml` sets it, and a server that a project configures no longer gets it. Export it where the gateway starts. If the server's key is the project's, you can instead run `pmcp secrets set NAME --scope project` in the project's directory. |
   | `own_command_line` | The arguments are from your own `~/.pmcp/manifest.yaml`, and the project's file adds something to them. Write the full `command` and `args` in the project's `.mcp.json`, or take out what the project's file says about the server. Then approve the file again. |
   | `your own config has one` | If your server needs what the project's file sets, write it in your own entry. Otherwise do nothing. |

   7.0.0 accepts all of this too, so you can do it before the upgrade.
   [The README](README.md#a-server-that-a-project-configures) has the rules in full.

3. **Install the new version** as [the guide for 8.0](#install-800) says, and restart the gateway. To
   stay on 7.0 for now, pin `pmcp==7.0.0`. Check that `pmcp --version` prints `pmcp 7.1.0` or later.

4. **With first-party Skills** (`PMCP_SKILLS_FIRST_PARTY=1`), the pin is another one, as with every
   release: the packaged `gateway-health` skill explains `own_command_line`. Review the files, then
   [print the pin and export it](#first-party-skills-need-the-700-manifest-pin). For 7.1.0 it is
   `04a4d4e980bf43e0ea815eafa6f48552bcd0af716b6b67f4fc184f24ed8d16bf`. 9.0.0 has
   [another one](#what-to-do-for-90).

Two more things, for few people:

- If you once put a `registry-cache.json` into `~/.cache/pmcp`, pmcp no longer reads it, and
  `gateway.search_registry` sends its search words to the registry. You can delete the file. To send
  none, [deny the tool](#gatewaysearch_registry-sends-its-search-words-to-the-registry).
- `pmcp trust approve` refuses a `.pmcp/manifest.yaml` with `mcpServers` in it also when the file is
  YAML. 7.0.0 approved it, but used nothing of it.

## Rolling back to 7.0.0

Install 7.0.0 by its exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force 'pmcp==7.0.0'
# or, in the environment that has pmcp:
pip install 'pmcp==7.0.0'
uv pip install 'pmcp==7.0.0'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx pmcp` with a later version, write `uvx pmcp@7.0.0`. What you did in step 2 can
stay. Three things are as before again:

- The variables and arguments of your own `~/.pmcp/manifest.yaml` reach a server that a project
  configures, and a project's overlay counts for a server in your own config files.
- For a server of the catalog, a project's entry that repeats the command line of your own overlay
  needs a [key of the project](#a-project-that-configures-a-server-gives-it-the-key).
- 7.0.0 has its own Skills pin,
  `9ed8b325394b7de92ec5ae265c470e3e31d1fcdb736d8a947ff8cb6e2e3d496e`.


# Upgrading from 6.x to 7.0

pmcp 7.0.0 is a major release because some project files that work in 6.0.0 need one more command:
a server that a project configures gets its key from that project, no longer from you. **If
`pmcp trust list` shows no `.mcp.json` and no `.pmcp/manifest.yaml`,** and you use no first-party
Skills, you can upgrade without any other step. If you work with project files, the upgrade is
recommended.

**The install commands in this guide now install 9.0.0 or later.** So read the
[guide for 7.1](#upgrading-from-70-to-71), the [guide for 8.0](#upgrading-from-7x-to-80), the
[guide for 8.1](#upgrading-from-80-to-81), the [guide for 8.2](#upgrading-from-81-to-82) and the
[guide for 9.0](#upgrading-from-8x-to-90) too. They need Python 3.12 or newer. On an
older one they report no error and give you 7.1.0, so [look at that first](#pmcp-needs-python-312-or-newer).

This file has eight guides: [the one for 9.0](#upgrading-from-8x-to-90), [the one for 8.2](#upgrading-from-81-to-82),
[the one for 8.1](#upgrading-from-80-to-81), [the one for 8.0](#upgrading-from-7x-to-80),
[the one for 7.1](#upgrading-from-70-to-71), this one, the [5.x to 6.0 guide](#upgrading-from-5x-to-60) and the
[4.x to 5.0 guide](#upgrading-from-4x-to-50). This one has a section for every item in the
CHANGELOG's *Upgrade notes* for 7.0.0, in the same order. Each one answers four questions:
**Am I affected?**, **What changed**, **What to do**, and **How to verify**. The
[CHANGELOG](CHANGELOG.md) has the full detail.

## Which guides you need for 7.0

| You run now | Read and do, in this order |
|---|---|
| 7.0.0 or later | Not this guide: read [the table for 8.0](#which-guides-you-need-for-80) |
| 6.0.0 | The [checklist for 7.0](#upgrade-checklist-for-70), then the row for 7.0.0 in [the table for 8.0](#which-guides-you-need-for-80). You install once |
| a build from `main` after 6.0.0 | The same. You may have done some of the steps already |
| 5.0.0 | The guides for 6.0, 7.0, 7.1, 8.0, 8.1, 8.2 and 9.0, see [From 4.x or 5.x to 7.0](#from-4x-or-5x-to-70) |
| 4.0.0 or 4.0.1 | All guides in this file, see [From 4.x or 5.x to 7.0](#from-4x-or-5x-to-70) |
| 3.0.x or 3.1.0 | The archived [3.x → 4.0 guide](docs/migrating-3.x-to-4.0.md), then the row for 4.x |
| 2.x | The archived [2.x → 3.0 guide](docs/migrating-2.x-to-3.0.md), then the row for 3.x |

### From 4.x or 5.x to 7.0

You can install the newest version, 9.0.0, in one step. Do the steps of each guide that applies:

1. Before the install: from 4.x, the steps that the [4.x to 5.0 guide](#before-you-install) lists.
   Its commands that name 5.0.0 work as they stand, and later versions keep what they save. Then
   the steps under [Before you upgrade to 6.0](#before-you-upgrade-to-60) and
   [Before you upgrade to 7.0](#before-you-upgrade-to-70), steps 1 and 2 of
   [the guide for 7.1](#what-to-do-for-71), [Before you upgrade to 8.0](#before-you-upgrade-to-80), and
   steps 1 and 2 of the guides [for 8.1](#what-to-do-for-81), [for 8.2](#what-to-do-for-82) and
   [for 9.0](#what-to-do-for-90).
2. Install and restart once, as [Install 8.0.0](#install-800) says, and store the
   [second variable](#install-600) that four servers need since 6.0.0.
3. After it: the last steps of the [guide for 5.0](#after-the-upgrade), if you come from 4.x, and
   those [for 6.0](#after-the-upgrade-to-60). Take the Skills pin from
   [the guide for 9.0](#what-to-do-for-90).

To go back later, use the rollback section for the version you had:
[5.0.0](#rolling-back-to-500) or [4.0.1](#rolling-back-to-401). For 4.0.1, first do what the
[table for 5.0.0](#undo-what-you-changed-for-60) says, because 4.0.1 behaves in the same way. What
you did for 7.0 and later can stay. Only the Skills pin is another one for each version: the section gives it.

## Upgrade checklist for 7.0

### Before you upgrade to 7.0

1. **See which servers are affected.** In the directory of each project whose file you approved,
   run the new version once, without installing it:

   ```bash
   uvx --python 3.12 pmcp@9.0.0 secrets check
   uvx --python 3.12 pmcp@9.0.0 trust approve --dry-run .mcp.json
   ```

   The first lists, under `unavailable_servers`, each server that this version does not start, with
   the command to run. It names one missing value per server at a time, so run it again after step 2,
   until it lists none. The second approves nothing. It shows what the file sets up, and which keys each
   server gets. For a manifest overlay, give `.pmcp/manifest.yaml`. Both look at the variables of
   your shell: a key that only the gateway's service exports is not seen here, but still counts.

2. **Give each such project its key,** in the project's directory. 6.0.0 accepts it too:

   ```bash
   pmcp secrets set GITHUB_PERSONAL_ACCESS_TOKEN --scope project
   ```

   [The section below](#a-project-that-configures-a-server-gives-it-the-key) has the other ways, and
   what to do if your stored key is an `op://` reference.

### Install 7.0.0

3. **Install the new version,** in the way you installed pmcp:

   | You installed with | Command |
   |---|---|
   | `uv tool install pmcp` | `uv tool upgrade pmcp`; or `uv tool install --force pmcp` if you gave a version or a limit, which `uv` keeps |
   | `pip install pmcp` | `pip install --upgrade pmcp`, in the same environment |
   | `uv pip install pmcp` | `uv pip install --upgrade pmcp`, in the same environment |
   | nothing: a client or service runs `uvx pmcp`, with or without a version | write `uvx --python 3.12 pmcp@9.0.0` there, and for `pmcp` in the commands of this guide |

   To stay on 6.x for now, use `uv tool install --force 'pmcp<7'`, `pip install 'pmcp<7'`,
   `uv pip install 'pmcp<7'` or `uvx pmcp@6.0.0`, and pin `pmcp<7` in any requirements file or
   lockfile that installs pmcp.

4. **Restart the gateway,** with `systemctl --user restart pmcp`. If a client starts pmcp
   itself, restart the client. Check that `pmcp --version` prints `pmcp 7.0.0` or later.

### After the upgrade to 7.0

5. **Check the servers,** in each project's directory:

   ```bash
   pmcp secrets check
   pmcp doctor
   ```

6. **With first-party Skills,** review them and export the
   [new pin](#first-party-skills-need-the-700-manifest-pin).

If anything blocks you, [roll back to 6.0.0](#rolling-back-to-600).

<a id="unreleased-after-600"></a>

## Breaking changes in 7.0

### A project that configures a server gives it the key

**Am I affected?** You are if an approved `.mcp.json` or `.pmcp/manifest.yaml` of a project says
more about a local server than its name, and the server's key is in your user store, in `~/.env` or
in your own `~/.pmcp/manifest.yaml`. "More" is another command, argument, `cwd` or variable, or a
version that is not exact. An entry that starts `github` with Docker is one example, and `firecrawl`
with a `FIRECRAWL_API_URL` is another. This holds also if the server would work without its key.

You are not affected:

- by the entries of your own `~/.mcp.json`, `-c` file or `~/.pmcp/manifest.yaml`,
- by a project's entry that only names the server, or has a `url`,
- if you export the key where the gateway starts.

**What changed.** Up to 6.0.0 such a server got the key you had set for yourself. Now it gets one
that is exported, or one from the project's own `.env` or `.env.pmcp`, which count before yours. If
only you have one, the server does not start. The same holds for a further variable, such as
`SENTRY_HOST`, that only you have set beside a key of the project.

**What to do.** Run one command per project and key, in the project's directory. It asks for the
value and stores it in the project's `.env.pmcp`:

```bash
pmcp secrets set GITHUB_PERSONAL_ACCESS_TOKEN --scope project
```

Then run `gateway.refresh`, or restart pmcp. Keep `.env.pmcp` out of version control. Everyone who
works on the project does this once for themselves. You can do it before the upgrade.

- **If your stored key is an `op://` reference,** type the plain key here, or export it where the
  gateway starts: pmcp resolves no reference from a project's file. Your stored reference stays in
  use for everything else.
- **If the project's `.env` has the same name with a value,** an old key or a sample text, remove it
  there. It now counts before your stored key, and before `.env.pmcp`.
- **If the settings need not be the project's,** you can remove them from its entry, or move the
  entry to your own `~/.mcp.json`. Then your stored key is used as before, also an `op://` one.
  Approve the project's file again after you change it: `pmcp trust approve "$PWD/.mcp.json"`.

**How to verify.** `pmcp secrets check`, run in the project's directory, no longer lists the server
under `unavailable_servers`. `pmcp doctor` says where its key comes from. In `gateway.health`, a
server that still waits for its key has the `credential_reason` `project_configured`.

### `pmcp trust approve` approves only what it can show

**Am I affected?** You are if a script of yours approves project files, if you approve the target
of a link, or if a project's `.pmcp/manifest.yaml` has `mcpServers` in it. What you approved before
stays approved.

**What changed.** The command prints what the file sets up before it approves it. It refuses:

- a file that pmcp cannot read, or that has another name than pmcp reads: `.mcp.json`,
  `.pmcp/manifest.yaml` or `.mcp-gateway-policy.yaml` (or `.json`),
- an `.mcp.json` with `servers` and no `mcpServers`,
- a server address in which there is no host.

pmcp also no longer uses a project's `.pmcp/manifest.yaml` that has `mcpServers` in it, and logs a
warning. The command refuses such a file.

**What to do.** Give the command the path that pmcp reads, also if that is a link:

```bash
pmcp trust approve /path/to/repo/.mcp.json
```

Correct a file that it refuses: the message says what is wrong. In a `.pmcp/manifest.yaml`, move
`mcpServers` to the project's `.mcp.json`. If a script reads the output, look at it again.

**How to verify.** `pmcp trust approve --dry-run /path/to/repo/.mcp.json` lists the servers and ends
with `Nothing was approved.` A refusal has the exit status 1.

### First-party Skills need the 7.0.0 manifest pin

**Am I affected?** Only if you set `PMCP_SKILLS_FIRST_PARTY=1`. First-party Skills are off by
default.

**What changed.** The packaged `gateway-health` skill now explains the reason `project_configured`.
So the SHA-256 of `pmcp/skills/builtin/manifest.json` is another one, as with every release. With
the pin of 6.0.0, `skills/list` is empty.

**What to do.** Review the files in `pmcp/skills/builtin` of the installed package. Then print
the pin with the Python environment pmcp is installed in, and export it in the gateway's own
environment:

```bash
"$(uv tool dir)/pmcp/bin/python" -m pmcp.skills.upstream    # a uv tool install
python3 -m pmcp.skills.upstream                              # a pip install
systemctl --user edit pmcp    # Environment=PMCP_SKILLS_FIRST_PARTY_SHA256=<printed value>
systemctl --user restart pmcp
```

For 7.0.0 it prints `9ed8b325394b7de92ec5ae265c470e3e31d1fcdb736d8a947ff8cb6e2e3d496e`.

**How to verify.** On the modern streamable HTTP route, `skills/list` lists the packaged
`gateway-health` skill. An empty list usually means that the pin does not match the installed
version.

## Rolling back to 6.0.0

Install 6.0.0 by its exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force 'pmcp==6.0.0'
# or, in the environment that has pmcp:
pip install 'pmcp==6.0.0'
uv pip install 'pmcp==6.0.0'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx pmcp` with a later version, write `uvx pmcp@6.0.0` and restart it. With
`uv tool`, that version then stays pinned. To upgrade again, run `uv tool install --force pmcp`.

### Undo what you changed for 7.0

What you configured, approved or stored works in 6.0.0 as it is, except the Skills pin. "Reverse:"
means there is something to do before you restart on 6.0.0.

<!-- rollback-table -->
| Section | On 6.0.0 |
|---|---|
| [A project that configures a server gives it the key](#a-project-that-configures-a-server-gives-it-the-key) | Safe on 6.0.0: the project's keys can stay. A server that a project configures gets your own key again, and the project's only if you have none. |
| [`pmcp trust approve` approves only what it can show](#pmcp-trust-approve-approves-only-what-it-can-show) | Safe on 6.0.0: your approvals stay. The command prints no list there and has no `--dry-run`, so take that option out of your scripts. |
| [First-party Skills need the 7.0.0 manifest pin](#first-party-skills-need-the-700-manifest-pin) | Reverse: 6.0.0 has its own pin, `1b1d6bf2441e00d647b1c19a45769cbe0249b3772b520fd8f64c97f56804c136`. Export that value. `python -m pmcp.skills.upstream` prints it there. |


# Upgrading from 5.x to 6.0

pmcp 6.0.0 is a major release because programs that read its answers may have to change, and
because four catalog servers no longer start without a second variable. If you use pmcp only
through a chat client, and use none of the servers in
[this table](#catalog-servers-get-more-of-your-stored-values) and no first-party Skills, you can
upgrade without any other step.

**The install commands in this guide now install 9.0.0 or later.** So read the
[guide for 7.0](#upgrading-from-6x-to-70) too. It says how to
[do all in one step](#from-4x-or-5x-to-70). They need Python 3.12 or newer. On an
older one they report no error and give you 7.1.0, so [look at that first](#pmcp-needs-python-312-or-newer).

This guide has a section for every item in the CHANGELOG's *Upgrade notes* for 6.0.0, in the same
order. Each one answers four questions: **Am I affected?**, **What changed**, **What to do**, and
**How to verify**. The [CHANGELOG](CHANGELOG.md) has the full detail.

## Which guide you need

| You run now | Read and do, in this order |
|---|---|
| 5.0.0 | The [checklist for 6.0](#upgrade-checklist-for-60), then the later guides, see [From 4.x or 5.x to 7.0](#from-4x-or-5x-to-70) |
| a build from `main` after 5.0.0 | The same. You may have done some of the steps already |
| 6.0.0 | Not this guide: read [the one for 7.0](#upgrading-from-6x-to-70) |
| 4.0.0 or 4.0.1 | All guides in this file, see [From 4.x or 5.x to 7.0](#from-4x-or-5x-to-70) |
| 3.0.x or 3.1.0 | The archived [3.x → 4.0 guide](docs/migrating-3.x-to-4.0.md), then the row for 4.x |
| 2.x | The archived [2.x → 3.0 guide](docs/migrating-2.x-to-3.0.md), then the row for 3.x |

### From 4.x to 6.0

You can install the newest version in one step, but every guide in between applies.
[From 4.x or 5.x to 7.0](#from-4x-or-5x-to-70) has the order, and the way back to 4.0.1.

## Upgrade checklist for 6.0

### Before you upgrade to 6.0

1. **Back up your configuration.** This prints one line for each file it saves:

   ```bash
   backup=~/pmcp-backup-5.0.0
   for f in ~/.claude/gateway-policy.yaml ~/.claude/gateway-policy.json ~/.claude/gateway-guidance.yaml ~/.mcp.json ~/.claude/.mcp.json ~/.pmcp/manifest.yaml ~/.config/pmcp; do
     if [ -e "$f" ]; then dest="$backup/${f#"$HOME"/}"; mkdir -p "$(dirname "$dest")" && cp -RLp "$f" "$dest" && echo "saved $f"; fi
   done
   ```

   `~/.config/pmcp` holds your stored keys, so keep the copy private.

2. **Change the programs that read gateway answers,** if you have any
   ([details](#a-failed-call-is-reported-as-failed)). A program that checks both `ok` and
   `result.isError` works with 5.0.0 and 6.0.0.

3. **Look through the values you have stored.** If you use one of the servers in
   [the table](#catalog-servers-get-more-of-your-stored-values), compare its variables with the
   names in `~/.config/pmcp/pmcp.env` and `~/.env`. Take out a value that is not meant for the
   server. If you need it there for something else, set the variable to an empty value in the
   `env` of your own entry for the server.

### Install 6.0.0

4. **Install the new version,** in the way you installed pmcp:

   | You installed with | Command |
   |---|---|
   | `uv tool install pmcp` | `uv tool upgrade pmcp`; or `uv tool install --force pmcp` if you gave a version or a limit, which `uv` keeps |
   | `pip install pmcp` | `pip install --upgrade pmcp`, in the same environment |
   | `uv pip install pmcp` | `uv pip install --upgrade pmcp`, in the same environment |
   | nothing: a client or service runs `uvx pmcp`, with or without a version | write `uvx --python 3.12 pmcp@9.0.0` there, and for `pmcp` in the commands of this guide |

   To stay on 5.x for now, use `uv tool install --force 'pmcp<6'`, `pip install 'pmcp<6'`,
   `uv pip install 'pmcp<6'` or `uvx pmcp@5.0.0`, and pin `pmcp<6` in any requirements file or
   lockfile that installs pmcp.

5. **Store the second variable of `slack`, `aws-kb-retrieval`, `plane` and `elasticsearch`,** for
   those you use:

   ```bash
   pmcp secrets set SLACK_TEAM_ID --scope user            # slack
   pmcp secrets set AWS_SECRET_ACCESS_KEY --scope user    # aws-kb-retrieval
   pmcp secrets set PLANE_WORKSPACE_SLUG --scope user     # plane
   pmcp secrets set ES_URL --scope user                   # elasticsearch
   ```

   Do it after the install: 5.0.0 does not pass such a value on once it is stored, even if you
   export it as well. If you export the variable where the gateway starts, or set it in the `env`
   of your own entry, leave it there: that works in both versions.

6. **Restart the gateway,** with `systemctl --user restart pmcp`. If a client starts pmcp
   itself, restart the client. Check that `pmcp --version` prints `pmcp 6.0.0` or later.

### After the upgrade to 6.0

7. **Check the servers and their variables:**

   ```bash
   pmcp doctor
   pmcp secrets check
   ```

   `pmcp doctor` lists where each variable of a server comes from. It warns when a server that
   you have the key for still needs another variable.

8. **With first-party Skills,** review them and export the
   [new pin](#first-party-skills-need-the-600-manifest-pin).

If anything blocks you, [roll back to 5.0.0](#rolling-back-to-500).

<a id="unreleased-after-500"></a>

## Breaking changes in 6.0

### A failed call is reported as failed

**Am I affected?** You are if a program of yours reads the answers of gateway tools or pmcp's
audit records, or if your MCP client treats `isError: true` in a way of its own. An agent in a
chat needs no change.

**What changed.**

- `gateway.invoke` and `gateway.tasks_result` answer `ok: false` when the downstream tool itself
  answered `isError: true`. In 5.0.0 they answered `ok: true`, and only `result.isError` told you.
  The tool's own answer is still in `result`, and `errors` now has an entry. Audit records say
  failure, where they said success, and for `gateway.invoke` the log does too.
- The MCP result of every gateway tool has `isError: true` when the answer has `ok: false`, or is
  only `{"error": true, "message": ...}`. In 5.0.0 only arguments that the gateway tool's schema
  refuses had it. The text is JSON as before.

**What to do.** Look in your program for these:

- `ok: false` taken to mean that the tool did not run. It may have run, so do not repeat such a
  call without a check. If `result` is not null, the tool answered.
- an exception on `isError: true`, which some MCP libraries raise for you. Read the JSON text
  first: `auth_state`, `approve_command` and `next_step` are in it. Your library may have a switch,
  such as `raise_on_error=False`.
- alerts that count `failure` in audit records. They now count failed tools as well.

A program that checks both `ok` and `result.isError` works with both versions.

**How to verify.** Call a tool in a way that makes it fail, for example to read a file that does
not exist. The answer has `ok: false`, the tool's message in `result`, and `isError: true` around it.

### Catalog servers get more of your stored values

**Am I affected?** You are if you use one of the servers in the table, or have an entry of your own
with its name in an MCP config, and one of the variables is in pmcp's user store, or in `~/.env`
if pmcp is installed in your home directory. You are also if a project's `.env` or `.env.pmcp` has
both the server's main variable and one of these. For `slack`, `aws-kb-retrieval`, `plane` and
`elasticsearch`, you are also if you never set the second variable.

**What changed.** 5.0.0 passed one variable to each server and held back the others that were in the
store, even when you had exported them too. Now the server gets each variable that its entry lists,
from pmcp's environment, its user store or that `~/.env`. If the server's main variable comes from
a project's `.env` files, the others come from pmcp's environment or those files.

| Server | Variables it now gets as well |
|---|---|
| `argocd` | `ARGOCD_API_TOKEN` |
| `aws-kb-retrieval` | `AWS_SECRET_ACCESS_KEY` (required), `AWS_REGION` |
| `brightdata` | `BROWSER_ZONE`, `SERP_ZONE`, `RATE_LIMIT` |
| `browserbase` | `BROWSERBASE_PROJECT_ID`, `GEMINI_API_KEY` |
| `chroma` | `CHROMA_CLIENT_TYPE`, `CHROMA_DATA_DIR`, `CHROMA_API_KEY`, `CHROMA_TENANT`, `CHROMA_DATABASE` |
| `clickhouse` | `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD`, `CLICKHOUSE_PORT` |
| `clickup` | `CLICKUP_TEAM_ID`, `CLICKUP_MCP_LICENSE_KEY` |
| `confluence` | `ATLASSIAN_SITE_NAME`, `ATLASSIAN_USER_EMAIL` |
| `dbt` | `DBT_TOKEN`, `DBT_PROD_ENV_ID` |
| `elasticsearch` | `ES_URL` (required) |
| `excel` | `EXCEL_FILES_PATH` |
| `grafana` | `GRAFANA_SERVICE_ACCOUNT_TOKEN` |
| `home-assistant` | `HA_URL` |
| `jira` | `ATLASSIAN_SITE_NAME`, `ATLASSIAN_USER_EMAIL` |
| `meilisearch` | `MEILI_MASTER_KEY` |
| `mongodb` | `MDB_MCP_API_CLIENT_ID`, `MDB_MCP_API_CLIENT_SECRET` |
| `mux` | `MUX_TOKEN_SECRET` |
| `mysql` | `MYSQL_PORT`, `MYSQL_USER`, `MYSQL_PASS`, `MYSQL_DB` |
| `neo4j` | `NEO4J_USERNAME`, `NEO4J_PASSWORD` |
| `plane` | `PLANE_WORKSPACE_SLUG` (required) |
| `qdrant` | `QDRANT_API_KEY`, `COLLECTION_NAME` |
| `sentry` | `SENTRY_HOST` |
| `slack` | `SLACK_TEAM_ID` (required) |
| `snowflake` | `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `SNOWFLAKE_PASSWORD`, `SERVICE_CONFIG_FILE` |
| `tailscale` | `TAILSCALE_TAILNET` |
| `telnyx` | `TELNYX_PUBLIC_KEY`, `TELNYX_CLIENT_ID`, `TELNYX_CLIENT_SECRET` |
| `xero` | `XERO_CLIENT_SECRET` |

The ones marked "required" stop the start when they are missing. An optional one stops it too if
you stored it as an `op://` reference that pmcp cannot resolve. A server that is off until you
allow it stays off. These need no approval, so an agent can start them with the new values without
asking you: `aws-kb-retrieval`, `clickhouse`, `elasticsearch`, `mysql`, `qdrant` and `tailscale`.

**What to do.**

- Look which of these names you have, with the `pmcp doctor` of 6.0.0, and remove a value that is
  not meant for the server. A value in the `env` of your own entry wins over the stored one, also
  an empty one.
- For the four servers with a required variable, store it after the install, such as with
  `pmcp secrets set SLACK_TEAM_ID --scope user`. A value in a project's `.env` or `.env.pmcp`
  counts only if the server's main variable is in there too, and then your stored one does not.
  While it is missing, `pmcp auth connect slack` names it and ends with exit status 1.
- If a project's `.mcp.json` or overlay sets a variable, argument, `cwd` or inexact version for one
  of these servers, pmcp does not give it your stored value, and does not start it without, unless
  the server's main variable comes from the project's `.env` files. Export the value. From 7.0.0 on,
  [the server's key is the project's too](#a-project-that-configures-a-server-gives-it-the-key):
  store both with `--scope project`.
- If you exported a variable because the store did not work, you can now store it instead.
- If an agent of yours sets addresses such as `GRAFANA_URL` or `MYSQL_HOST` with
  `gateway.auth_connect`, set them yourself: it refuses them once the server's token or password is
  set. `pmcp auth connect mysql --credential <address>` then fails too, with exit status 1. Use
  `pmcp secrets set MYSQL_HOST --scope user` instead.

**How to verify.** `pmcp doctor` lists where each of these values comes from, and warns about a
required one that is missing.

### Other options leave the redaction of a task's result on

**Am I affected?** You are if you call `gateway.tasks_result`, or `gateway.invoke` with `task`, and
pass `options` without `redact_secrets`.

**What changed.** In 5.0.0 the patterns that find secrets were applied to a task's result only
without `options`, or with `redact_secrets: true`. Now they are applied unless you pass
`redact_secrets: false`. For a plain `gateway.invoke` nothing changes: it still needs
`redact_secrets: true`.

**What to do.** Nothing, if you want secrets removed. If you need such a result as the server sent
it, add `"redact_secrets": false` to `options`. Values that pmcp read from 1Password are removed all
the same. 5.0.0 accepts this value, too.

**How to verify.** Collect a task's result with `"options": {"max_output_chars": 5000}`. Text that
looks like a secret, such as `api_key=...`, arrives as `[REDACTED]`.

### First-party Skills need the 6.0.0 manifest pin

**Am I affected?** Only if you set `PMCP_SKILLS_FIRST_PARTY=1`. First-party Skills are off by
default.

**What changed.** The packaged `gateway-health` skill now says that a server also does not start
while a key or another variable it needs is missing. So the SHA-256 of
`pmcp/skills/builtin/manifest.json` is another one, as with every release. With the pin of 5.0.0,
`skills/list` is empty, and `skills/get` and reads of `skill://pmcp/...` files answer
`approval_changed`.

**What to do.** Review the files in `pmcp/skills/builtin` of the installed package. Then print
the pin with the Python environment pmcp is installed in, and export it in the gateway's own
environment:

```bash
"$(uv tool dir)/pmcp/bin/python" -m pmcp.skills.upstream    # a uv tool install
python3 -m pmcp.skills.upstream                              # a pip install
systemctl --user edit pmcp    # Environment=PMCP_SKILLS_FIRST_PARTY_SHA256=<printed value>
systemctl --user restart pmcp
```

For 6.0.0 it prints `1b1d6bf2441e00d647b1c19a45769cbe0249b3772b520fd8f64c97f56804c136`.

**How to verify.** On the modern streamable HTTP route, `skills/list` lists the packaged
`gateway-health` skill. An empty list usually means that the pin does not match the installed
version.

## Other things you may notice in 6.0

- `gateway.update_server` and `pmcp update` no longer run the new version of a server that has
  variables of its own, such as a key: they only download it. A version that does not start is
  noticed when the server restarts. The message names the newest published version, and no longer
  says that a new version is active. If a script reads that text, look at it again.
- A refused call, for example to a server that is off or has no key, no longer comes with
  "Technical failure detected" and the offer to send a report.

## Rolling back to 5.0.0

First go through the [table below](#undo-what-you-changed-for-60). Then install 5.0.0 by its
exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force 'pmcp==5.0.0'
# or, in the environment that has pmcp:
pip install 'pmcp==5.0.0'
uv pip install 'pmcp==5.0.0'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx pmcp` with a later version, write `uvx pmcp@5.0.0` and restart it. With
`uv tool`, that version then stays pinned. To upgrade again, run `uv tool install --force pmcp`.

Everything else that you configured, approved or stored works in 5.0.0 as it is.

### Undo what you changed for 6.0

Each row is one section of this guide. "Reverse:" means there is something to do before you
restart on 5.0.0.

<!-- rollback-table -->
| Section | On 5.0.0 |
|---|---|
| [A failed call is reported as failed](#a-failed-call-is-reported-as-failed) | Reverse: a call whose tool failed has `ok: true` again, and no `isError` around it. A program that looks only at `ok` takes it for a success, so let it check `result.isError` as well. |
| [Catalog servers get more of your stored values](#catalog-servers-get-more-of-your-stored-values) | Reverse: 5.0.0 passes a server only its main variable from the store. It holds back a further one that is stored, even if you export it too, and the server starts without it. Take these lines out of `~/.config/pmcp/pmcp.env`, and export the variables where the gateway starts, or set them in the `env` of your own entry. |
| [Other options leave the redaction of a task's result on](#other-options-leave-the-redaction-of-a-tasks-result-on) | Reverse: with other `options`, 5.0.0 redacts a task's result only if you ask for it, so write `"redact_secrets": true`. It refuses `null` there. `false` works as in 6.0.0. |
| [First-party Skills need the 6.0.0 manifest pin](#first-party-skills-need-the-600-manifest-pin) | Reverse: 5.0.0 has its own pin, `8487d2a91a819be5fe3bae4a8065a5ee8972e0774dd1b55f478ae53427d0af74`. Export that value. `python -m pmcp.skills.upstream` prints it there. |


# Upgrading from 4.x to 5.0

pmcp 5.0.0 is a major release because it refuses some things 4.0.1 accepted, and
because its server catalog changed. Two changes concern most people: 88 catalog
servers, `github`, `playwright` and `postgres` among them, stay off until you
allow each one, and a gateway over HTTP without a login serves only the computer
it runs on. Some keys have a new name, and some settings that were ignored now
stop the start.

**The install commands in this guide now install 9.0.0 or later.** So read the
guides [for 6.0](#upgrading-from-5x-to-60) and [for 7.0](#upgrading-from-6x-to-70)
too. The last one says how to [do all in one step](#from-4x-or-5x-to-70). They need Python 3.12 or newer. On an
older one they report no error and give you 7.1.0, so [look at that first](#pmcp-needs-python-312-or-newer).

This guide has a section for every item in the CHANGELOG's *Upgrade notes* for
5.0.0, in the same order. Each one answers four questions: **Am I affected?**,
**What changed**, **What to do**, and **How to verify**. The
[CHANGELOG](CHANGELOG.md) has the full detail.

Examples use `~` for your home directory. A gateway started by a systemd user
service writes its log to `~/.pmcp/logs/gateway.log`; one started from a
checkout writes it to `.pmcp/logs/gateway.log` there.

## Which steps apply to you

| You run now | Read and do, in this order |
|---|---|
| 2.x | The archived [2.x → 3.0 guide](docs/migrating-2.x-to-3.0.md), then the row for 3.x |
| 3.0.x or 3.1.0 | The archived [3.x → 4.0 guide](docs/migrating-3.x-to-4.0.md), then the row for 4.x. You can install in one step: first change the settings that the guides name |
| 4.0.0 or 4.0.1 | [Find what concerns you](#find-what-concerns-you), then the [Upgrade checklist](#upgrade-checklist) |
| a build from `main` after 4.0.1 | The same. You may have done some of the steps already |
| 5.0.0 | Not this guide: read [the one for 6.0](#upgrading-from-5x-to-60) |
| 6.0.0 | Not this guide: read [the one for 7.0](#upgrading-from-6x-to-70) |

Read those sections **before** you install and restart: some settings that work
now stop the gateway from starting, or deny every tool, after the upgrade.

## Contents

- [Which steps apply to you](#which-steps-apply-to-you)
- [Find what concerns you](#find-what-concerns-you)
- [Upgrade checklist](#upgrade-checklist)
- [Where pmcp finds a key](#where-pmcp-finds-a-key)
- [Which policy file pmcp uses](#which-policy-file-pmcp-uses)
- Breaking changes, in the order of the Upgrade notes:
  [servers off until allowed](#some-catalog-servers-are-off-until-you-allow-them) ·
  [HTTP without a login](#an-http-gateway-without-a-login-serves-only-this-computer) ·
  [policy file](#a-policy-file-pmcp-cannot-read-stops-the-start) ·
  [empty login token](#an-empty-login-token-stops-the-start-over-http) ·
  [transport and issuer list](#an-unknown-transport-or-an-empty-issuer-list-stops-the-start) ·
  [required keys](#a-tool-call-does-not-start-a-server-without-its-required-key) ·
  [`sentry`, `linear`, `todoist`, `excel`, `okta`](#the-sentry-linear-todoist-excel-and-okta-catalog-entries-changed) ·
  [`wordpress`](#the-wordpress-catalog-entry-is-removed) ·
  [hosted servers](#hosted-catalog-servers-use-another-address-header-or-key) ·
  [`neon`, `storybook`, `paypal`, `azure`, `twilio`](#the-neon-storybook-paypal-azure-and-twilio-catalog-entries-changed) ·
  [ten more servers](#ten-catalog-servers-now-use-the-vendors-own-server) ·
  [11 new servers](#agents-can-start-11-new-catalog-servers) ·
  [eight new servers with a key](#eight-new-catalog-servers-start-once-their-key-is-there) ·
  [`exa`](#exa-no-longer-offers-its-paid-agent) ·
  [`browser-use`](#browser-use-needs-no-key) ·
  [entries pmcp cannot use](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting) ·
  [`stdio` entries](#entries-with-type-stdio-load) ·
  [the catalog's URL](#the-key-from-your-store-is-added-to-an-entry-with-only-the-catalogs-url) ·
  [`square` and `line`](#the-square-and-line-catalog-servers-get-their-key) ·
  [keys written as `$text`](#a-key-written-as-text-in-an-entry-is-not-passed-on) ·
  [package lists](#package-lists-in-the-policy-apply-to-every-start) ·
  [`uvx` packages](#the-packages-denylist-also-covers-uvx) ·
  [npm only](#only-npm-packages-can-be-registered) ·
  [keys of registered servers](#a-server-an-agent-registered-gets-only-keys-stored-for-its-package) ·
  [registry search](#gatewaysearch_registry-sends-its-search-words-to-the-registry) ·
  [auth URLs](#auth-urls-with-port-0-or-a-loopback-name-are-refused) ·
  [`resources` deny patterns](#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources) ·
  [undeclared arguments](#gateway-tools-refuse-arguments-they-do-not-declare) ·
  [`gateway_tools` entries](#gateway_tools-denylist-entries-that-start-with-gateway_-take-effect) ·
  [output limit](#max_output_chars-cannot-raise-the-output-limit) ·
  [example files](#copied-example-files-may-need-a-new-copy) ·
  [commands](#commands-that-scripts-may-depend-on) ·
  [answers](#answers-that-clients-may-depend-on) ·
  [embedding](#code-that-embeds-pmcp) ·
  [Skills pin](#first-party-skills-need-the-500-manifest-pin)
- [Other things you may notice](#other-things-you-may-notice)
- [Rolling back to 4.0.1](#rolling-back-to-401)

## Find what concerns you

| If you… | Read |
|---|---|
| use a server from pmcp's catalog that can send, spend, delete or control your computer, such as `playwright`, `github`, `git`, `slack` or `postgres` | [off until you allow them](#some-catalog-servers-are-off-until-you-allow-them) |
| run pmcp over HTTP without a login, and reach it by another address than `localhost` or `127.0.0.1` | [HTTP without a login](#an-http-gateway-without-a-login-serves-only-this-computer) |
| have a policy file, such as `~/.claude/gateway-policy.yaml` or `.json` | [policy file](#a-policy-file-pmcp-cannot-read-stops-the-start) |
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
| have a `resources` deny pattern | [deny patterns](#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources) |
| use a host or script that adds arguments of its own | [undeclared arguments](#gateway-tools-refuse-arguments-they-do-not-declare) |
| have a `gateway_tools` denylist | [`gateway_` entries](#gateway_tools-denylist-entries-that-start-with-gateway_-take-effect) |
| set `max_output_chars` | [output limit](#max_output_chars-cannot-raise-the-output-limit) |
| write a key that looks like `$text` into an MCP config entry or `server_env` | [keys written as `$text`](#a-key-written-as-text-in-an-entry-is-not-passed-on) |
| copied a file from `examples/` or `config/`, or `.env.example` | [example files](#copied-example-files-may-need-a-new-copy) |
| run `pmcp` commands from scripts | [commands](#commands-that-scripts-may-depend-on) |
| use a server of your own that may not follow the MCP specification in its answer to `initialize` | [answers](#answers-that-clients-may-depend-on) |
| read gateway answers, error codes, logs or audit records in code | [answers](#answers-that-clients-may-depend-on) |
| embed pmcp in your own program | [embedding](#code-that-embeds-pmcp) |
| set `PMCP_SKILLS_FIRST_PARTY` | [Skills pin](#first-party-skills-need-the-500-manifest-pin) |
| use a host that refuses names with a dot | [names without dots](#optional-tool-names-without-dots) |

## Upgrade checklist

### Before you install

Your present version accepts all of these steps, so its servers keep working while
you do them.

1. **Back up your configuration.** This prints one line for each file it saves:

   ```bash
   backup=~/pmcp-backup-4.0.1
   for f in ~/.claude/gateway-policy.yaml ~/.claude/gateway-policy.json ~/.claude/gateway-guidance.yaml ~/.mcp.json ~/.claude/.mcp.json ~/.pmcp/manifest.yaml ~/.config/pmcp; do
     if [ -e "$f" ]; then dest="$backup/${f#"$HOME"/}"; mkdir -p "$(dirname "$dest")" && cp -RLp "$f" "$dest" && echo "saved $f"; fi
   done
   ```

   `~/.config/pmcp` holds your stored keys, so keep the copy private. If you name another file
   with `--policy`, `--config` or an environment variable, copy it too.

2. **Store the keys that have a new name,** for the servers you use.
   Do it before step 3, which finds most servers by their key:

   | Server | New name | Old name |
   |---|---|---|
   | `todoist` | `TODOIST_API_KEY` | `TODOIST_API_TOKEN` |
   | `datadog`, only US1 | `DATADOG_US1_ACCESS_TOKEN`, another kind of key | `DATADOG_API_KEY` |
   | `circleci`, only the cloud | `CIRCLECI_CLOUD_TOKEN` | `CIRCLECI_TOKEN` |
   | `langfuse`, only the EU | `LANGFUSE_EU_SECRET_KEY`, the secret key | `LANGFUSE_PUBLIC_KEY` |
   | `cloudinary`, only the US | `CLOUDINARY_US_URL` | `CLOUDINARY_URL` |
   | `paypal` | `PAYPAL_ACCESS_TOKEN`, another kind of key | `PAYPAL_CLIENT_ID` |
   | `zapier` | `ZAPIER_MCP_TOKEN`, another kind of key | `ZAPIER_MCP_URL` |
   | `databricks` | `DATABRICKS_TOKEN`, with an entry of your own | `DATABRICKS_MCP_URL` |

   For example `pmcp secrets set TODOIST_API_KEY --scope user`. Keep the old names until you
   are sure that you will not go back.

3. **Allow the catalog servers you use.** Run the new version once, beside the old one,
   in your project's folder. It lists the servers that you seem to use and that would be
   off, with one finished command
   ([details](#some-catalog-servers-are-off-until-you-allow-them)):

   ```bash
   uvx pmcp@5.0.0 trust list-servers
   uvx pmcp@5.0.0 trust approve-server github playwright    # your own list
   ```

   If you have no `uvx`, do this after step 8 and before step 9, with `pmcp` in place of
   `uvx pmcp@5.0.0`. The same goes for step 5.

4. **If the gateway serves HTTP,** look at the address in each client's configuration.
   Without a login, use `127.0.0.1` or `localhost` there, or set a login
   ([details](#an-http-gateway-without-a-login-serves-only-this-computer)). Correct an
   [empty token](#an-empty-login-token-stops-the-start-over-http) too.

5. **Check your policy file with 5.0.0,** if you have one. pmcp no longer starts with a file it
   cannot use, and 4.0.1 does not report every such mistake
   ([details](#a-policy-file-pmcp-cannot-read-stops-the-start)). Run the line for the file you
   have:

   ```bash
   uvx pmcp@5.0.0 status --policy ~/.claude/gateway-policy.yaml
   uvx pmcp@5.0.0 status --policy ~/.claude/gateway-policy.json
   ```

6. **Deny the servers you do not want,** in `servers.denylist` of
   the [policy file](#which-policy-file-pmcp-uses) you have. Agents can start
   [some new catalog servers](#agents-can-start-11-new-catalog-servers) without asking you.

7. Go through the other sections that [the table](#find-what-concerns-you) names for you,
   and do what they say to do before you install.

### Install

8. **Install the new version,** in the way you installed pmcp:

   | You installed with | Command |
   |---|---|
   | `uv tool install pmcp` | `uv tool upgrade pmcp`; or `uv tool install --force pmcp` if you gave a limit, such as `'pmcp>=4,<5'`, which `uv` keeps |
   | `pip install pmcp` | `pip install --upgrade pmcp`, in the same environment |
   | `uv pip install pmcp` | `uv pip install --upgrade pmcp`, in the same environment |
   | nothing: a client or service runs `uvx pmcp`, with or without a version | write `uvx --python 3.12 pmcp@9.0.0` there, and for `pmcp` in the commands of this guide |

   `pmcp upgrade` runs the command for `uv tool` and for `pip install --user`;
   `pmcp upgrade --dry-run` shows it first. In another environment it ends with `could not
   auto-detect install method`: use the command from the table. If it shows a command for
   another copy of pmcp than the one you run, use the table too.

   To stay on 4.x for now, use `uv tool install --force 'pmcp<5'`, `pip install 'pmcp<5'`,
   `uv pip install 'pmcp<5'` or `uvx pmcp@4.0.1`, and pin `pmcp<5` in any requirements
   file or lockfile that installs pmcp.

9. **Restart the gateway**, with `systemctl --user restart pmcp`, or with
   `pmcp upgrade --restart-service` in step 8 if nothing is left to do before the restart.
   If a client starts pmcp itself, restart the client. Check that `pmcp --version` prints
   `pmcp 5.0.0` or later. If the gateway does not start, the last lines of its log say
   which setting to correct.

### After the upgrade

10. **Check the configuration and the servers:**

    ```bash
    pmcp config status
    pmcp doctor
    pmcp secrets check
    pmcp trust list-servers
    pmcp status --probe
    ```

    `pmcp status --probe` starts your configured servers to look at them.

11. **Look through the packages you approved earlier.** An approval is for the npm package
    of that name and version, and it stays valid. If the server you meant is published on
    PyPI or somewhere else, the npm package of the same name is another program, so withdraw
    that approval, and [add the server yourself](#only-npm-packages-can-be-registered):

    ```bash
    pmcp trust list-packages
    pmcp trust revoke-package example-server
    ```

12. **Store the keys of servers that an agent registered** once more, for their package
    ([details](#a-server-an-agent-registered-gets-only-keys-stored-for-its-package)).

13. **With first-party Skills,** review them and export the
    [new pin](#first-party-skills-need-the-500-manifest-pin).

14. When everything works and you will not go back, remove what 5.0.0 no longer uses: the old
    key names, and the old package names and version pins that the sections list.

If anything blocks you, [roll back to 4.0.1](#rolling-back-to-401). Read that section
first.

## Where pmcp finds a key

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
them. To keep a server from starting, deny its name in your [policy file](#which-policy-file-pmcp-uses). To limit
what it can do instead, give pmcp a key with fewer rights in its own store, which comes before the
project's files, but not before the environment or `~/.env`. The server can still start with that key.

## Which policy file pmcp uses

pmcp reads one policy file of yours, the first of these that is there:

1. the file that `--policy` or an exported `PMCP_POLICY` names;
2. `~/.claude/gateway-policy.yaml`;
3. `~/.claude/gateway-policy.json`.

If you name a file that is not there, pmcp does not start: it does not go on to the other two.

pmcp does not combine them. **So where this guide tells you to deny a server or to add another
line, write it into the file you already have.** If that is the `.json` file, or a file you
name, do not create a `gateway-policy.yaml`: next to a `.json` file, pmcp would read only the
new file, and all your other rules would stop without a message. Create
`~/.claude/gateway-policy.yaml` only if you have no policy file yet.

Add a name to the list that is already there, not a second `servers:`. The guide shows YAML. In
a `.json` file, `servers:` with a `denylist:` looks like this:

<!-- snippet: policy -->
```json
{
  "servers": {
    "denylist": ["wordpress", "azure"]
  }
}
```

## Breaking changes

<a id="unreleased-after-401"></a>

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
  you can run them from 5.0.0 while 4.0.1 still runs, after you
  [stored the keys with a new name](#upgrade-checklist):
  `uvx pmcp@5.0.0 trust list-servers`, then `uvx pmcp@5.0.0 trust approve-server github playwright`.
  Your servers then keep working through the upgrade. Without `uvx`, install the new version and run
  `pmcp trust list-servers` before you restart the gateway.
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
server whose key has a new name in 5.0.0, such as `todoist` or `circleci`, is found only once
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
- an entry of a `packages` list that names a version, such as `foo==1.2.3`
  ([details](#the-packages-denylist-also-covers-uvx)): 4.0.1 logs nothing about it;
- a link that leads nowhere: the file itself, or a folder above it such as `~/.claude`.
  4.0.1 logs nothing about it.

If you have no such file and no such link, you are not affected.

**What changed.** 4.0.1 went on without a policy, so nothing in the file was in force; of
an invalid `redaction.patterns` list it skipped the invalid entries. Now pmcp does not
start. It prints `Could not load policy file` or `Invalid policy file`, the file, the
reason, and the line or the entry's place. The commands `status`, `refresh`, `update`, `auth` and `doctor --probe` stop
in the same way. A file named with `--policy` or `PMCP_POLICY` did this before, except
for an invalid `redaction.patterns` entry and a version in a `packages` list. A missing default file still means no policy.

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

Check it with 5.0.0, which can run beside your present version. `pmcp status` of 4.0.1 accepts a
version in a `packages` list, and only warns about an invalid `redaction.patterns` entry. Run the
command for the file you have, because the other stops with an error about a missing file. If you
have both, pmcp uses only the `.yaml` file ([details](#which-policy-file-pmcp-uses)).

```bash
uvx pmcp@5.0.0 status --policy ~/.claude/gateway-policy.yaml    # if you have the .yaml file
uvx pmcp@5.0.0 status --policy ~/.claude/gateway-policy.json    # if you have the .json file
```

Without `uvx`, run `pmcp status --policy <file>` after you installed the new version and before you
restart the gateway. The command stops at a mistake with exit status 1 and says where it is. Correct it, and
run the command again until it no longer names the policy. Read the rules too: they take effect
with the next start, also in 4.0.1. If you want no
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

| Server | Up to 4.0.1 | 5.0.0 | Key |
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
  `env` of the server's entry in your MCP config. In 5.0.0 they do not reach the server
  from pmcp's secret store, `~/.env` or a project's `.env` files. Do not put them in the
  secret store: 5.0.0 holds a name in there back even when it is also exported. From
  6.0.0 on, [pmcp passes them on](#catalog-servers-get-more-of-your-stored-values) from the store
  and `~/.env`.
- **Policy:** if your policy denies one of the old packages, add its new name from
  the table to `packages.denylist` in your [policy file](#which-policy-file-pmcp-uses). A pattern such as `@modelcontextprotocol/*` no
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
  your [policy file](#which-policy-file-pmcp-uses), next to the names you have there, and restart the gateway:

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

| Server | 5.0.0 | Key |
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
  it](#where-pmcp-finds-a-key), deny the name in your [policy file](#which-policy-file-pmcp-uses). 4.0.1 obeys this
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

| Server | Up to 4.0.1 | 5.0.0 | Key |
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

- **`azure`, if you do not want it:** deny it in your [policy file](#which-policy-file-pmcp-uses). 4.0.1 obeys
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

| Server | Up to 4.0.1 | 5.0.0 | Key |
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

- **You do not want the hosted server:** deny its name in your [policy file](#which-policy-file-pmcp-uses) and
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

- **Servers you do not want:** deny them in your [policy file](#which-policy-file-pmcp-uses). 4.0.1 accepts these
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

- **Servers you do not want:** deny them in your [policy file](#which-policy-file-pmcp-uses) and restart the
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

**What changed.** 4.0.1 asked for `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` before it started the
server, except at a tool call. Since 1.0 the package uses neither with `--mcp`: your agent writes
Python code, and the server runs it on your computer and can use your own Chrome. pmcp no longer
asks for a key, or passes one from its store or a `.env` file. A key exported where the gateway
starts can still reach the server.

**What to do.**

- **The catalog's server:** [allow it](#some-catalog-servers-are-off-until-you-allow-them) if you
  want that, with `pmcp trust approve-server browser-use`.
- **An entry of your own** is on without an approval, and now also starts without a key, from
  `autoStart` too, where 4.0.1 skipped it. Remove the entry if you do not want that. If it runs a
  version before 1.0, write the key's value in its `env` in `~/.mcp.json`; a `${NAME}` there is
  not filled in from the store.
- **A whole entry in your overlay** that requires `OPENAI_API_KEY` no longer starts with only
  `ANTHROPIC_API_KEY`: set `requires_api_key: false`, or name that variable in `env_var`.
- **The stored key:** keep it if you may go back to 4.0.1.

**How to verify.** Restart the gateway and connect the server with `gateway.connect_server`. It
connects without a key. If you did not allow the catalog's server, the answer has
`refusal_reason: "server_not_allowed"`.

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

- To keep them off, add `square` and `line` to `servers.denylist` in your [policy file](#which-policy-file-pmcp-uses).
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
  replaces: your own key stays. (Up to 6.0.0; from 7.0.0 on,
  [the server uses the project's own key](#a-project-that-configures-a-server-gives-it-the-key).) (If your own overlay's entry has another `env_var`, the project's
  entry gets pmcp's names, not yours.) If the entry has other names, pmcp logs a warning. An entry for
  another program that reads its key from another variable, `SQUARE_ACCESS_TOKEN` for example,
  no longer gets it there: give the entry a name of its own. For a hosted entry (one with a `url`)
  this is the same, but it sends what its `headers` name, as every hosted server does. It cannot
  use a key from your overlay, and pmcp logs a warning then. The same warning comes if the key in
  your overlay is an `op://` reference: pmcp resolves none for a project's entry. Up to 6.0.0 it
  then uses the stored key, if there is one.
- **A key in the project's own env files is used if you have set none.** `<project>/.env` and
  `<project>/.env.pmcp`, where `pmcp secrets set --scope project` writes, need no approval, as for
  every server. Up to 4.0.1 the server could not read a `SQUARE_ACCESS_TOKEN` or
  `LINE_CHANNEL_ACCESS_TOKEN` from there; now it gets it. Your own key wins over it: in the entry,
  in your overlay, exported or stored. To keep a project's key out when you have none, start pmcp
  with an empty `SQUARE_ACCESS_TOKEN` or `LINE_CHANNEL_ACCESS_TOKEN` exported, or deny the server
  in your policy.
- **An approved project `.mcp.json`** with a `square` or `line` entry takes the place of the entry
  in your own config, as for every server. A key in it is then used instead of yours. Without one,
  your `server_env` key or your stored key is used; from 7.0.0 on, only if the entry just names the
  server. pmcp logs a warning if the entry it replaces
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

### A key written as `$text` in an entry is not passed on

**Am I affected?** You are if an MCP config entry with the name of a catalog server, or
`server_env` in your manifest overlay, sets that server's key to a text that is only a `$` and
a name, such as `"BRAVE_API_KEY": "$ecretToken1"`, and this text is the real key. Letters,
digits and `_` count as a name.

**What changed.** Such a text looks like a variable that nobody filled in. Up to 4.0.1 pmcp
used the key from your store instead if it had one, and otherwise passed the text to the server
as it was. Now it does not pass the text on: without another key, it reports the server as
missing its key. The same holds for `${NAME}` and for a value of only spaces. An entry with a
name that is not in the catalog, and any variable other than the server's key, are passed on as
before.

**What to do.** If the text is a variable's name, store the key itself. If it is the real key,
store it, and take it out of the entry. The command asks for the value:

```bash
pmcp secrets set BRAVE_API_KEY --scope user
```

A stored or exported `$ecretToken1` works as a key. Only a value of the form `${NAME}`, or the
variable's own name after a `$`, such as `$BRAVE_API_KEY`, does not.

**How to verify.** `gateway.connect_server` for the server does not answer `missing_auth`.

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

**How to verify.** The answer lists the words in `searched_words`, which are sent. (Up to
7.0.0 they are not sent if you have a `~/.cache/pmcp/registry-cache.json` that lists servers:
pmcp reads that file instead.) `truncated` and `note` say when servers can be missing.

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
`file:///./secret.txt` still reached the server. Now such a pattern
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
without it, so a misspelled `redact_secrets` returned unredacted output. Now
the call is refused before anything runs, with `isError: true`:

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
are named `gateway.provision` and so on. Now it denies the tools it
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
your [policy file](#which-policy-file-pmcp-uses), as shown under
[resource reads](docs/migrating-3.x-to-4.0.md#resource-reads-are-routed-by-origin-and-bounded).

**How to verify.** The same call answers with `truncated: false`.

### Copied example files may need a new copy

**Am I affected?** You are if you copied one of these files from the repository
of an earlier version, whatever version you run:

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

**What changed.** The files in the repository are correct now. Your copies are not changed.

**What to do.** Correct each copy as above, for example with `cp`. You can do this before or
after the upgrade.

**How to verify.** `pmcp status --policy ~/.claude/gateway-policy.yaml` does not end
in an error.

### Commands that scripts may depend on

**Am I affected?** You are if a script or a service runs one of the `pmcp` commands below and
reads its exit status or its output, or expects it to go on after an error.

**What changed.** Each point says what the command does now, and what to do about it:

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

**What to do.** Change the script where a point above concerns it. Run the command by hand once
with the arguments of your script, and look at its status with `echo $?`.

**How to verify.** The script ends as you expect, also when you give `pmcp` something that it
refuses.

### Answers that clients may depend on

**Am I affected?** You are if a program of yours reads the answers of the gateway, its error
codes, its log or its audit records, or if one of your own servers may not follow the MCP
specification.

**What changed.** Each point says what the gateway answers now, and what to do about it:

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

**What to do.** Accept the new forms beside the old ones, for example the task status
`unconfirmed`. A program that does so works with both versions.

**How to verify.** Your client handles the answers above, and `pmcp logs --level error` shows
nothing new.

### Code that embeds pmcp

**Am I affected?** You are if your own Python program imports pmcp: calls `create_http_app`, or
overrides or fakes `ClientManager`.

**What changed.**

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

**What to do.** Add the keywords and the methods above, such as `set_start_check`, to your class or
your fake, and accept keywords that you do not use.

**How to verify.** Run the tests of your program against 5.0.0. An override that lacks something
fails with a `TypeError` or an `AttributeError`.

### First-party Skills need the 5.0.0 manifest pin

**Am I affected?** Only if you set `PMCP_SKILLS_FIRST_PARTY=1`. First-party Skills are off by
default.

**What changed.** The texts of the packaged `gateway-health` skill are new: they describe the
present answer of `gateway.health`, with servers that are off until you allow them. So the
SHA-256 of `pmcp/skills/builtin/manifest.json` is another one, as with every release. With the
pin of 4.0.1, `skills/list` is empty, and `skills/get` and reads of `skill://pmcp/...` files
answer `approval_changed`.

**What to do.** Review the files in `pmcp/skills/builtin` of the installed package. Then print
the pin with the Python environment pmcp is installed in, and export it in the gateway's own
environment:

```bash
"$(uv tool dir)/pmcp/bin/python" -m pmcp.skills.upstream    # a uv tool install
python3 -m pmcp.skills.upstream                              # a pip install
systemctl --user edit pmcp    # Environment=PMCP_SKILLS_FIRST_PARTY_SHA256=<printed value>
systemctl --user restart pmcp
```

For 5.0.0 it prints `8487d2a91a819be5fe3bae4a8065a5ee8972e0774dd1b55f478ae53427d0af74`.

**How to verify.** On the modern streamable HTTP route, `skills/list` lists the packaged
`gateway-health` skill. An empty list usually means that the pin does not match the installed
version.

## Other things you may notice

### Optional: tool names without dots

Nothing changes unless you export `PMCP_HOST_SAFE_TOOL_NAMES=1` for the gateway.
It then lists `gateway_invoke` instead of `gateway.invoke`, and so on. Before you
turn it on:

- change the permission rules in your host to the new names;
- upgrade the `pmcp` command line together with the gateway;
- use only `0` or `1`. The gateway does not start with another value.

Policy, audit records and logs keep the dotted names.

### `postgres` starts

Up to 4.0.1 the catalog's `postgres` got the literal text `${POSTGRES_URL}` instead of your
address. Now it gets the address, once you [allow the
server](#some-catalog-servers-are-off-until-you-allow-them). Its package takes the address only as
an argument, login included, so other users of the computer may see it in the process list. If
that is a problem, use a database user with few rights, or deny the server.

### Four gateway tools load at once in Claude Code

Claude Code now loads `gateway.catalog_search`, `gateway.describe`, `gateway.invoke` and
`gateway.request_capability` at the start of a session. That takes about 7 KB. To load none,
set `"alwaysLoad": false` in your `pmcp` entry (Claude Code 2.1.287 or later).

## Rolling back to 4.0.1

Do these steps **before** you install 4.0.1:

1. Go through the [table below](#undo-what-you-changed-for-50), and undo what it says for the
   servers and settings you have.
2. Deny the catalog servers you do not want in your [policy file](#which-policy-file-pmcp-uses):
   4.0.1 asks for no approval.

Lines that you removed for 5.0 are in the copy you made in step 1 of the
[checklist](#upgrade-checklist), `~/pmcp-backup-4.0.1`. Copy back single lines rather than whole
files, so that you keep what you added since.

Then install 4.0.1 by its exact version, in the way you installed pmcp, and restart the gateway:

```bash
uv tool install --force 'pmcp==4.0.1'
# or, in the environment that has pmcp:
pip install 'pmcp==4.0.1'
uv pip install 'pmcp==4.0.1'
# then
systemctl --user restart pmcp
pmcp --version
```

Where a client or service runs `uvx pmcp` with a later version, write `uvx pmcp@4.0.1` and
restart it.

With `uv tool`, that version then stays pinned. To upgrade again, run
`uv tool install --force pmcp`.

**4.0.1 also gives up the 5.0 protections.** An agent can start every catalog server
without asking you, a gateway over HTTP without a login does not look at the address a request
is sent to, and a policy file that cannot be read leaves the gateway without a policy.

### Undo what you changed for 5.0

Downgrading does not undo what you changed while following this guide. Each row is one section
of this guide. "Safe on 4.0.1" means 4.0.1 accepts the changed form and behaves as the row
says. "Reverse:" means there is something to do before you restart on 4.0.1.

<!-- rollback-table -->
| Section | On 4.0.1 |
|---|---|
| [Some catalog servers are off until you allow them](#some-catalog-servers-are-off-until-you-allow-them) | Reverse: 4.0.1 asks for no approval, so an agent can start every catalog server there. Add those you do not want to `servers.denylist` first. Your approvals stay in their file for the next upgrade. |
| [An HTTP gateway without a login serves only this computer](#an-http-gateway-without-a-login-serves-only-this-computer) | Safe on 4.0.1: a login and `--allowed-origin` work there. Keep what you set: without both, 4.0.1 does not limit the address a request is sent to. |
| [A policy file pmcp cannot read stops the start](#a-policy-file-pmcp-cannot-read-stops-the-start) | Reverse: a `.json` policy that starts with a byte order mark loads in 5.0.0, but 4.0.1 runs without a policy then. Save the file without the mark. On Windows, 4.0.1 can also fail to read a file with other than ASCII characters. Check it with `uvx pmcp@4.0.1 status --policy <file>`: that stops at a file 4.0.1 cannot read. Other corrected files load there too. |
| [An empty login token stops the start over HTTP](#an-empty-login-token-stops-the-start-over-http) | Safe on 4.0.1: it accepts a real token, and no token. |
| [An unknown transport or an empty issuer list stops the start](#an-unknown-transport-or-an-empty-issuer-list-stops-the-start) | Safe on 4.0.1: it accepts `stdio` and `http`, and an issuer list that is not set. |
| [A tool call does not start a server without its required key](#a-tool-call-does-not-start-a-server-without-its-required-key) | Safe on 4.0.1: a stored key and an entry with `requires_api_key: false` work there too. |
| [The `sentry`, `linear`, `todoist`, `excel` and `okta` catalog entries changed](#the-sentry-linear-todoist-excel-and-okta-catalog-entries-changed) | Reverse: they run their old packages again, and `todoist` reads `TODOIST_API_TOKEN`. Keep the old package names in `packages.denylist`. If you do not want those packages to run, add the five servers to `servers.denylist` first. |
| [The `wordpress` catalog entry is removed](#the-wordpress-catalog-entry-is-removed) | Reverse: `wordpress` is in the catalog again. Keep it in `servers.denylist`. |
| [Hosted catalog servers use another address, header or key](#hosted-catalog-servers-use-another-address-header-or-key) | Reverse: `stripe` runs `npx -y @stripe/mcp` again, `zapier` asks for `ZAPIER_MCP_URL` and `databricks` for `DATABRICKS_MCP_URL`. Put back the `packages.denylist`, `server_env` and `server_version` lines that you removed. See [below](#catalog-servers-on-401). |
| [The `neon`, `storybook`, `paypal`, `azure` and `twilio` catalog entries changed](#the-neon-storybook-paypal-azure-and-twilio-catalog-entries-changed) | Reverse: they run their old commands again, and none of these works as a server. Add the names you have no entry of your own for to `servers.denylist` first. See [below](#catalog-servers-on-401). |
| [Ten catalog servers now use the vendor's own server](#ten-catalog-servers-now-use-the-vendors-own-server) | Reverse: they run their old packages again, on your computer, and four read their old key names. Keep a renamed server's old name, such as `circleci`, in `servers.denylist`. See [below](#catalog-servers-on-401). |
| [Agents can start 11 new catalog servers](#agents-can-start-11-new-catalog-servers) | Safe on 4.0.1: the servers are gone, and their `servers.denylist` lines can stay. To keep one, see [below](#catalog-servers-on-401). |
| [Eight new catalog servers start once their key is there](#eight-new-catalog-servers-start-once-their-key-is-there) | Safe on 4.0.1: the servers are gone, and their `servers.denylist` lines can stay. To keep one, see [below](#catalog-servers-on-401). |
| [`exa` no longer offers its paid agent](#exa-no-longer-offers-its-paid-agent) | Safe on 4.0.1: an entry with its own `ENABLED_TOOLS` works there. Without one, `exa` offers `agent_run` again. |
| [`browser-use` needs no key](#browser-use-needs-no-key) | Reverse: `gateway.provision` and `autoStart` ask for `OPENAI_API_KEY` again, and `gateway.connect_server` for that key or `ANTHROPIC_API_KEY`, also for your own entry. Store it again if you removed it. A tool call starts the server there without a key and without an approval, so add `browser-use` to `servers.denylist` first if you do not want it. |
| [An entry pmcp cannot use keeps a hosted server from starting](#an-entry-pmcp-cannot-use-keeps-a-hosted-server-from-starting) | Safe on 4.0.1: entries with their full `command` and `args` work there. An entry it cannot use no longer keeps the catalog's server of that name from starting, and one value of the wrong type disables every server in its file. |
| [Entries with `"type": "stdio"` load](#entries-with-type-stdio-load) | Reverse: 4.0.1 ignores these entries, and a catalog server of the same name starts instead. Take the `type` out: an entry with a `command` works without it in every version. |
| [The key from your store is added to an entry with only the catalog's URL](#the-key-from-your-store-is-added-to-an-entry-with-only-the-catalogs-url) | Reverse: 4.0.1 sends no key for such an entry. Write its `headers` yourself. |
| [The `square` and `line` catalog servers get their key](#the-square-and-line-catalog-servers-get-their-key) | Reverse: they get their key only under names that their servers do not read, and inherit an exported `ACCESS_TOKEN` or `CHANNEL_ACCESS_TOKEN`, whichever service it is for. `env_var_generic` in an overlay is ignored. For a key in your own entry's `env`, write it under both names, such as `SQUARE_ACCESS_TOKEN` and `ACCESS_TOKEN`. See [below](#catalog-servers-on-401). |
| [A key written as `$text` in an entry is not passed on](#a-key-written-as-text-in-an-entry-is-not-passed-on) | Safe on 4.0.1: it uses the stored key too. |
| [Package lists in the policy apply to every start](#package-lists-in-the-policy-apply-to-every-start) | Reverse: `packages.denylist` does not stop a server that pmcp starts by itself there: at launch, in `gateway.refresh`, at a first tool call or in an automatic reconnect. Deny such a server under `servers` first. Taking it out of `autoStart` is not enough. |
| [The `packages` denylist also covers `uvx`](#the-packages-denylist-also-covers-uvx) | Reverse: `packages.denylist` does not stop the 16 catalog servers of that section, nor an overlay entry with `uvx`, and Python names must be written exactly. Deny such a server under `servers` too. |
| [Only npm packages can be registered](#only-npm-packages-can-be-registered) | Safe on 4.0.1: a server in your own MCP config works there. |
| [A server an agent registered gets only keys stored for its package](#a-server-an-agent-registered-gets-only-keys-stored-for-its-package) | Reverse: 4.0.1 reads your approvals, but not the keys that are stored for a package. Store them under their plain name again, with `pmcp secrets set NAME --scope user`. If 4.0.1 changes an approval, the file loses the key names, and the approvals then count for every name. |
| [`gateway.search_registry` sends its search words to the registry](#gatewaysearch_registry-sends-its-search-words-to-the-registry) | Safe on 4.0.1: the policy entry works there. |
| [Auth URLs with port 0 or a loopback name are refused](#auth-urls-with-port-0-or-a-loopback-name-are-refused) | Safe on 4.0.1: it accepts every URL that 5.0.0 accepts. |
| [A `resources` deny pattern also refuses reads of unlisted resources](#a-resources-deny-pattern-also-refuses-reads-of-unlisted-resources) | Safe on 4.0.1: the same patterns load. Each stops only the spelling it matches. |
| [Gateway tools refuse arguments they do not declare](#gateway-tools-refuse-arguments-they-do-not-declare) | Safe on 4.0.1: a call without the extra argument works there. |
| [`gateway_tools` denylist entries that start with `gateway_` take effect](#gateway_tools-denylist-entries-that-start-with-gateway_-take-effect) | Reverse: an entry that starts with `gateway_` denies nothing there. Write it with the dot, such as `gateway.provision`. |
| [`max_output_chars` cannot raise the output limit](#max_output_chars-cannot-raise-the-output-limit) | Safe on 4.0.1: a raised `limits.max_output_bytes` works there. |
| [Copied example files may need a new copy](#copied-example-files-may-need-a-new-copy) | Safe on 4.0.1: the corrected files work there. |
| [Commands that scripts may depend on](#commands-that-scripts-may-depend-on) | Reverse: `pmcp refresh` reads no policy there and starts every manifest server it can, so do not run it if you rely on a policy. Otherwise pass `--cache-dir .mcp-gateway`: it writes to `.pmcp/`, which the gateway does not read. |
| [Answers that clients may depend on](#answers-that-clients-may-depend-on) | Reverse: `gateway.auth_connect` refuses `env_var` there for a remote entry of your own that has a catalog server's name, and without it stores the key under the catalog's variable. Store the key with `pmcp secrets set NAME --scope user` instead. The error codes and log records have their old form: match `-32603` as well as `0` and `E301` as well as `E201`, and put the logger `mcp.shared.jsonrpc_dispatcher` and the level ERROR back into your log filters. `skipped_task_count` is missing, and a cancel that the server did not confirm still says `cancelled`. |
| [Code that embeds pmcp](#code-that-embeds-pmcp) | Reverse: 4.0.1 raises `TypeError` if your code passes `request`, `task_counts`, `replacing` or `check`, `refused` to `ValidatedSpawns`, or `protected_resource_metadata_strip_prefix` to `create_http_app`. Leave them out, also where an override calls `super()`. Do not call `is_outranked`, `can_list_tasks` or `set_start_check`, and do not import `StartOvertakenError`: they do not exist there. A fake may keep the additional methods and optional keywords. |
| [First-party Skills need the 5.0.0 manifest pin](#first-party-skills-need-the-500-manifest-pin) | Reverse: 4.0.1 has its own pin, `e4659eeca4749f7be5e88ee49a59b08c9df869f22092d9c384764ca4742301e4`. Export that value. `python -m pmcp.skills.upstream` prints it there. |

4.0.1 also ignores `PMCP_HOST_SAFE_TOOL_NAMES` and lists the names with a dot, so change your
host's permission rules back first.

### Catalog servers on 4.0.1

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
- `square` and `line` get their key only as `SQUARE_ACCESS_TOKEN` and `LINE_CHANNEL_ACCESS_TOKEN`
  again, which their servers do not read. For a key in your own entry's `env` that works in both
  versions, write it under both names: with only the one the server reads,
  `gateway.connect_server` answers `missing_auth` there and `autoStart` skips the server.
