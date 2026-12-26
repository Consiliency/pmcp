# Two separate compatibility observations

Weekly Test checks current main source, including the fresh-dependency wheel
probe and the independent locked advisory audit. Published wheel compatibility
instead selects the current public PyPI release, binds its exact wheel filename
and SHA-256 to the PyPI JSON metadata, installs those bytes with fresh admitted dependencies,
and exercises installed startup, CLI, helper resolution, rejection/no-echo,
downstream behavior and cleanup. Neither result stands in for the other.

The new lane runs weekly at 08:30 UTC Monday and on manual dispatch. It is bounded
to ten minutes, uses contents:read, and retains only the report described below,
for fourteen days. No report is uploaded while the repository variable
`PMCP_CI_DISABLE_REPORTS` is nonempty. It has no package/registry write permission
and does not publish a release. No token or private configuration is needed. The
repository owner owns triage: during the weekly repository review, check this
workflow's enabled state and latest scheduled run, including a missing run. GitHub
sends scheduled-workflow notifications to the last cron editor, subject to that
user's notification settings; this is not a maintainer-wide notification
guarantee. In public repositories, sixty days without repository activity
automatically disables schedules. Re-enable through the reviewed repository
workflow procedure and read back the state. No external messages or new service is
introduced. See [GitHub's schedule
reference](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).
A failure remains visible even when current main passes; triage it as dependency
drift, a published-product defect, or evolution of the current-main probe. The
report's source SHA distinguishes those cases.

This scheduled context is not required on unrelated PR heads and creates no merge
or asset-exemption authorization. The nonpublishing ai rehearsal of PyPI 3.0.0
failed the HTTP rejected-value no-echo oracle. Its exact wheel SHA-256 is
c95c898e3b26bec0e4edd618b8c23389bab8ba8e85d1ccf4582649aafec471cc; the failed
report preserves all 44 installed dependencies. 3.0.1 (2026-11-03) stopped echoing
rejected values (Consiliency/pmcp#297). Each run checks the version that is then
current on PyPI, so judge the current release by the latest scheduled run. No
production release is authorized by this lane. Scheduled runs started on
2026-11-02; that first run failed and still uploaded its report (Actions run
41414149094).

## Download origins

The metadata must come from `https://pypi.org` and the wheel from
`https://files.pythonhosted.org`. The checker requires https, that exact host, the
default port and no userinfo for the first URL, for every redirect before it is
followed, and for the final URL. A redirect that leaves the origin fails the run.
The SHA-256 binds the wheel to the metadata that was fetched; it is not
independent proof that the metadata is authentic.

## Isolation

Everything that runs the installed package gets a scratch HOME and scratch XDG
directories. `PMCP_*`, `CONTEXT7_*` and `PLAYWRIGHT_*` variables, and the variables
that redirect Python, pytest, npm or pnpm, are removed from every child process.
The uv steps that create the environment and install into it keep the runner's
HOME, because dependency resolution deliberately follows the runner's uv
configuration. A dependency without a wheel would run its build code there.

## Report schema 2

`report.json` in the `published-wheel-<run>-<attempt>` artifact is one JSON object.
It is first written, with status `failed`, once the wheel is identified; a run
that fails before that leaves no report.

| Key | Meaning |
| --- | --- |
| `schema` | Integer report version, `2`. Check it before reading other keys. |
| `status` | `success` only after every check passed, otherwise `failed`. |
| `version` | Published pmcp version that was selected. |
| `filename` | Exact wheel filename. |
| `sha256` | Wheel digest stated by the metadata. The checker installs only bytes that match it, but a `failed` report may precede that comparison. |
| `wheel_metadata_url` | Fixed public PyPI JSON endpoint that named the wheel. |
| `source_sha` | Commit of this repository whose checker and probe ran. |
| `run_id` | GitHub Actions run ID, as a string. |
| `attempt` | GitHub Actions run attempt, as a string. |
| `dependencies` | Installed distributions as listed by `uv pip list --format json`, pmcp included. Absent when the run failed before they were listed. |

`wheel_metadata_url` does not claim a dependency resolver index: uv may use runner
configuration and index environment variables. The report retains the resolved
versions, never an index URL, a credential or an environment dump. A future
resolver-configuration key must be a boolean or a similarly bounded value.

Schema 1 reports have the same keys. A draft made before the checker landed named
the metadata endpoint differently under the same version number, so schema 1 does
not identify one key set; schema 2 does. Raise the version with any key change.
