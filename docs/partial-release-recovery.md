# Partial release recovery

What to do when a `v*` tag run stops after some, but not all, of a release is
public. See Consiliency/pmcp#439.

**This page approves nothing.** Publishing, creating or editing a GitHub release,
uploading an asset, pushing, moving or deleting a tag, and deleting or yanking a
version are owner decisions, and so is re-running any job of a release run. Each
one needs the owner's explicit approval for that release, given after the
read-only checks below. No automatic recovery exists.

## Never do these

- Rebuild to fill a gap. The rebuilt files are not the files that were tested.
- Edit `manifest.json`, or set run identity by hand, to make a refusal pass.
- Replace a published file with different bytes, or use `--clobber`.
- Move or recreate the tag.
- Skip or patch `scripts/verify_release_bundle.py` in a release run, or treat a
  local pass as approval. For an approved repair by hand, the hash comparisons
  below take its place, because its run identity exists only in the run.

## How a release runs

`.github/workflows/release.yml` has three jobs. It is the only workflow that a tag
starts (`TAG_TRIGGERED_WORKFLOWS` in `scripts/check_workflows.py`), and it
publishes no container image.

| Job | What becomes public | What it checks first |
|---|---|---|
| `build` | nothing | `main` in `scripts/release_artifacts.py` builds the wheel and the sdist, tests each one and writes `manifest.json` |
| `publish` | both files on PyPI | `verify_release_bundle.py` on the bundle |
| `github-release` | the GitHub release and its assets | the same check, then the existing release, if there is one |

`publish` and `github-release` download the bundle by the artifact ID that `build`
reported. The manifest records the commit, tag, version, run ID, run attempt, and
the size and SHA-256 of each file. It does not record the artifact ID.

A failure in `build` publishes nothing. This page is not needed for it.

## First: read-only checks

Change nothing until this record is complete.

1. **The run.** Record the run ID, each attempt, which job and step failed, the
   exact message, and the commit the run used.
2. **The original bundle.** Find the artifact named `release-<run>-<attempt>` for
   the attempt that published. Record its artifact ID, download it and keep a
   copy: the upload step sets no retention period, so the repository default
   applies and the artifact expires.
   ```bash
   gh api "repos/Consiliency/pmcp/actions/runs/<run>/artifacts"
   gh run download <run> -R Consiliency/pmcp -n "release-<run>-<attempt>" -D <new-dir>
   ```
3. **The bundle's own files.** Compare `sha256sum <new-dir>/dist/*` with
   `archives` in `<new-dir>/manifest.json`. Compare the manifest's `sha`, `tag`,
   `run_id` and `attempt` with step 1.
4. **The tag.** It must still name the manifest's `sha`. For an annotated tag, the
   `^{}` line holds the commit.
   ```bash
   git ls-remote --exit-code origin "refs/tags/v<version>" "refs/tags/v<version>^{}"
   ```
5. **PyPI.** List the files and their SHA-256. The release workflow never reads
   PyPI, so nothing else makes this comparison.
   ```bash
   curl -fsS "https://pypi.org/pypi/pmcp/<version>/json" |
     jq '.urls[] | {filename, size, sha256: .digests.sha256, yanked}'
   ```
   HTTP status 404 means that PyPI has nothing for this version. Any other
   failure is unknown.
6. **GitHub.** List the assets, then download them to a new directory and hash them.
   ```bash
   gh release view "v<version>" -R Consiliency/pmcp --json isDraft,assets
   gh release download "v<version>" -R Consiliency/pmcp -D <another-new-dir>
   ```
   `isDraft: true` means that the release and its files are **not public**.
   `gh release create` uploads to a draft and publishes it last, so a job stopped
   in between can leave a draft that holds both correct files. `release not
   found` means that no published release exists. Only someone with write access
   can see a draft, so ask one of them to rule a draft out. Any other failure is
   unknown.

For each file on PyPI and on GitHub, write down one of: **same** (name, size and
SHA-256 equal the manifest), **missing**, or **different**. A file on a draft is
missing from GitHub, whatever its hash. An unknown lookup is not "missing": repeat
it before you go on. Then find the case below. If more than one applies, use the
first in this order: mismatched, old attempt, partial, complete. If nothing is
public, use the first option under old attempt, even when no job was re-run.

## Mismatched: a file or an identity differs

**Recognise it.** A published file is *different*, the tag names another commit,
or the original bundle does not match its own manifest.

**What is refused.** `verify` and `main` in `scripts/verify_release_bundle.py`
stop with one of these, among others:

| Message | Cause |
|---|---|
| `archive hash mismatch` | same name and size, different bytes |
| `archive size/type mismatch` | different size, a symlink, or not a file |
| `unexpected archive set` | a file is missing, extra or renamed |
| `release identity mismatch` | the bundle's commit, run, attempt or tag is not this run's |
| `remote release tag moved or disappeared` | the tag now names another commit |
| `CalledProcessError` from `git ls-remote`, exit status 2 | the tag no longer exists |
| `invalid manifest`, `not a verified release bundle` | the bundle itself is damaged or is not from `build` |

Any other exit status from `git ls-remote` is a failed lookup, not a missing tag.

In the step `Verify artifact identity` the problem is the bundle, its identity or
the tag, and that job has published nothing. In `Create GitHub Release` an archive message normally
means the assets on the existing release are wrong.

A different file on **PyPI** is not detected by any of this code. Only step 5
finds it.

**Safe next step.** Stop, and re-run nothing. Keep both versions of each differing
file with their hashes, and treat this as a possible security incident until
someone can explain the difference.

**Who decides.** The owner, on everything after that, including whether to yank
the version or release a new one. Do not replace the file or move the tag back.

## Old attempt: the bundle belongs to an earlier attempt

**Recognise it.** Someone chose "Re-run failed jobs". `build` did not run again,
so the later attempt received the earlier attempt's bundle.

**What is refused.** `verify` compares the manifest's `attempt` with
`GITHUB_RUN_ATTEMPT` and stops with `release identity mismatch`. This happens in
`Verify artifact identity`, before any upload, even when every file is correct.
Re-running failed jobs again gives the same refusal.

**Safe next step.** The refusal says nothing about what is already public. Do the
read-only checks for the attempt that published, then:

- **PyPI and GitHub both have nothing for this version, and a person with write
  access has ruled out a draft:** "Re-run all jobs" builds, tests and publishes a
  new bundle under the new attempt. With a draft still there, that run publishes to
  PyPI first and then compares its new files with the draft's old ones. That is a full
  publication, so the owner must approve it. The tag must be unchanged.
- **Anything is public:** do not use "Re-run all jobs". It rebuilds, and nothing
  shows that the new bytes equal the published ones. `release.yml` does not set
  `skip-existing`, so expect PyPI to reject the file names it already holds, which
  also stops `github-release`. Continue with the partial or complete case.

**Who decides.** The owner, on any re-run.

## Partial: some files are missing, and the rest are the same

**Recognise it.** At least one file is *same*, at least one is *missing*, and none
is *different*.

**What is refused.** `verify` stops with `unexpected archive set` when an existing
GitHub release lacks an asset. The `Create GitHub Release` step in `release.yml`
does not add missing assets to an existing release. With no assets at all,
`gh release download` can fail before `verify` runs. A partial PyPI version is not
detected by this code.

**Safe next step and who decides.** Report what is missing. The owner chooses, and
each action below needs its own approval:

| State | Action the owner may approve |
|---|---|
| PyPI has both files; the GitHub release is absent or lacks files | Create the release for the existing tag, or add only the missing assets, from the **original** bundle. Just before the upload, repeat the tag check (step 4) and check each file's SHA-256 against the manifest. Overwrite nothing, and read the assets back afterwards. |
| PyPI has both files; the GitHub release is a draft | Publish that draft once its files equal the manifest, or add the missing assets to it first, as above. Adding assets does not publish it. Do not create a second release for the tag; removing the draft is also the owner's decision. |
| PyPI has one of the two files | This repository has no way to finish that version. Prepare a separately reviewed recovery that uses the original bundle, or leave it, or yank it, and release a new version from a new commit. |
| GitHub has files and PyPI has none | `release.yml` publishes to PyPI first, so it does not cause this. Find out what did, and treat it as mismatched until then. |

The failed run stays red after a manual repair: re-running its failed jobs meets
the old-attempt refusal. Record the repair instead of trying to turn the run green.

If the original bundle has expired, stop. PyPI's files can be compared with
recorded hashes, but a new build cannot stand in for the original bundle.

## Complete: everything is public and the same

**Recognise it.** PyPI and GitHub each have exactly the two files, all *same*, the
GitHub release is not a draft, and the tag still names the manifest's commit. The run can still be red, for example
when a step failed after its upload finished.

**What is refused.** Nothing about the files: `verify` accepts a complete, equal
asset set. In the same attempt, the `Create GitHub Release` step then rewrites the
release title and notes and uploads nothing. It never publishes a draft. A later
attempt with the same bundle is still refused as an old attempt.

**Safe next step.** None for the files. Record the read-only checks and leave the
run as it is.

**Who decides.** The owner, on any edit to the title or notes. Nobody needs to
publish anything.

## What to give the owner

State the case, the record from the read-only checks, one proposed action with its
exact files and hashes, what it cannot undo, and how the result will be read back.
Approval covers that action only.

## Rehearsal

The fixtures in `tests/test_release_artifacts.py` run the real verifier on local
files and local git repositories, without PyPI, GitHub or a real tag:

- `test_existing_release_assets_are_compared_and_never_changed`: complete, partial
  and mismatched GitHub assets
- `test_old_attempt_bundle_is_refused_whatever_is_already_public`: old attempt
- `test_current_remote_tag_must_still_name_the_released_commit`: unchanged, moved
  and deleted tags

They do not rehearse PyPI's answers, GitHub's re-run buttons, `gh`, a draft release
or any repair. The statements about those here come from reading `release.yml` and
the `gh` source, not from a trial.
