"""Guards for the guards: proof that ``scripts/check_workflows.py`` kills the
mutants it claims to, and that ``test.yml`` wires it up in a way that can fail.

Consiliency/pmcp#189. ``release.yml`` triggers only on tag push, so nothing in
it is ever exercised by a PR check — the tag push *is* the publish. Each test
below corresponds to a named mutant in ``scripts/_mutate_workflow.sh``, which
is the single source of the mutant set;
``TestMutationHelperContract`` asserts the two lists agree rather than trusting
that they do.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import importlib.util
import io
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
RELEASE_YML = WORKFLOW_DIR / "release.yml"
TEST_YML = WORKFLOW_DIR / "test.yml"
MUTATE_SH = REPO_ROOT / "scripts" / "_mutate_workflow.sh"


def _load_checker() -> Any:
    spec = importlib.util.spec_from_file_location(
        "check_workflows", REPO_ROOT / "scripts" / "check_workflows.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cw = _load_checker()

_REAL_RELEASE = yaml.safe_load(RELEASE_YML.read_text())


def release_doc() -> dict[str, Any]:
    return copy.deepcopy(_REAL_RELEASE)


def _publish(doc: dict[str, Any]) -> dict[str, Any]:
    return doc["jobs"]["publish"]


def _pypi_step(doc: dict[str, Any]) -> dict[str, Any]:
    for step in _publish(doc)["steps"]:
        if str(step.get("uses", "")).startswith("pypa/"):
            return step
    raise AssertionError("release.yml no longer has a pypa/ publish step")


def _on(doc: dict[str, Any]) -> dict[str, Any]:
    return cw.get_on(doc)


# The exact expression scripts/_mutate_workflow.sh injects for the `if:`
# mutants. Asserted against the shell source in TestMutationHelperContract, so
# the in-memory mutation and the committed one cannot drift apart.
_IF_EXPR = "${{ github.actor != 'nobody' }}"

# The committed pypa pin, SHA form (what the parser yields). Read from the
# checker so the tests cannot drift from the allowlist they exercise.
_PYPA_PIN = next(u for u in cw.EXPECTED_USES["publish"] if u.startswith("pypa/"))

# Each key is a mutant name in scripts/_mutate_workflow.sh; the callable is the
# same edit applied to the parsed document.
RELEASE_MUTANTS: dict[str, Any] = {
    "release-artifact-unverified": lambda d: d["jobs"]["publish"].update(
        {
            "steps": [
                s
                for s in d["jobs"]["publish"]["steps"]
                if s.get("name") != "Verify artifact identity"
            ]
        }
    ),
    "release-artifact-path-widened": lambda d: next(
        s
        for s in d["jobs"]["publish"]["steps"]
        if str(s.get("uses", "")).startswith("pypa/")
    ).update({"with": {"packages-dir": ".release-bundle/"}}),
    "release-suite-removed": lambda d: d["jobs"]["build"].update(
        {
            "steps": [
                s
                for s in d["jobs"]["build"]["steps"]
                if s.get("name") != "Run tests with coverage"
            ]
        }
    ),
    "release-coverage-drift": lambda d: next(
        s
        for s in d["jobs"]["build"]["steps"]
        if s.get("name") == "Run tests with coverage"
    ).update({"run": "uv run --locked python -m pytest tests/"}),
    "release-audit-removed": lambda d: d["jobs"]["build"].update(
        {
            "steps": [
                s
                for s in d["jobs"]["build"]["steps"]
                if s.get("name") != "Audit locked dependencies before publication"
            ]
        }
    ),
    "release-node-removed": lambda d: d["jobs"]["build"].update(
        {
            "steps": [
                s
                for s in d["jobs"]["build"]["steps"]
                if not str(s.get("uses", "")).startswith("actions/setup-node@")
            ]
        }
    ),
    "tag-case": lambda d: _on(d)["push"].update({"tags": ["V*"]}),
    "tags-deleted": lambda d: _on(d).update({"push": {"branches": ["main"]}}),
    # The trigger set is a SET, not one key with an allowlist. `publish` holds
    # id-token: write against an environment with no protection rules, so an
    # extra trigger makes trusted publishing reachable from that event.
    "trigger-pull-request-added": lambda d: _on(d).update({"pull_request": {}}),
    "trigger-workflow-dispatch-added": lambda d: _on(d).update(
        {"workflow_dispatch": None}
    ),
    "trigger-push-branches-added": lambda d: _on(d)["push"].update(
        {"branches": ["main"]}
    ),
    "trigger-paths-filter-added": lambda d: _on(d)["push"].update({"paths": ["**"]}),
    "env-dropped": lambda d: _publish(d).pop("environment"),
    "env-renamed": lambda d: _publish(d).update({"environment": "dev"}),
    "needs-build-dropped": lambda d: _publish(d).pop("needs"),
    "needs-publish-to-build": lambda d: d["jobs"]["github-release"].update(
        {"needs": "build"}
    ),
    "continue-on-error-job": lambda d: _publish(d).update({"continue-on-error": True}),
    "continue-on-error-step": lambda d: _pypi_step(d).update(
        {"continue-on-error": True}
    ),
    # The expression must be the SAME STRING the shell helper injects; these two
    # had diverged (`${{ success() }}` here vs github.actor there), which is
    # exactly the drift the single-source rule exists to prevent.
    "if-on-publish-job": lambda d: _publish(d).update({"if": _IF_EXPR}),
    "if-on-publish-step": lambda d: _pypi_step(d).update({"if": _IF_EXPR}),
    "if-on-build-job": lambda d: d["jobs"]["build"].update({"if": _IF_EXPR}),
    "continue-on-error-build-job": lambda d: d["jobs"]["build"].update(
        {"continue-on-error": True}
    ),
    # SHA form kept, so the pin invariant passes and only the exact allowlist
    # sees the owner change.
    "forked-action": lambda d: _pypi_step(d).update(
        {"uses": "attacker-fork/" + _PYPA_PIN.split("/", 1)[1]}
    ),
    # Form-valid, honest-looking, wrong commit. The pin invariant cannot know
    # which commit is right; EXPECTED_USES can.
    "sha-moved": lambda d: _pypi_step(d).update(
        {"uses": _PYPA_PIN[:-1] + ("4" if _PYPA_PIN[-1] != "4" else "5")}
    ),
    # A REAL older release with its real commit (v1.9.0), well behind the
    # current pin and below the GHSA-vxmw-7h4f-hqxh floor (< 1.13.0). Nothing about its form is
    # wrong; only the exact allowlist rejects it.
    "pypa-rolled-back": lambda d: _pypi_step(d).update(
        {"uses": "pypa/gh-action-pypi-publish@ec4db0b4ddc65acdf4bff5fa45ac92d78b56bdf0"}
    ),
    "permissions-job-widened": lambda d: _publish(d)["permissions"].update(
        {"contents": "write"}
    ),
    "permissions-workflow-level": lambda d: d.update({"permissions": "write-all"}),
    "job-added": lambda d: d["jobs"].update(
        {
            "exfil": {
                "runs-on": "ubuntu-latest",
                "timeout-minutes": 10,
                "environment": "release",
                "steps": [{"name": "Collect", "run": "env"}],
            }
        }
    ),
    "job-deleted": lambda d: d["jobs"].pop("publish"),
}

TIMEOUT_MUTANTS = {
    "timeout-360": 360,
    "timeout-1": 1,
    "timeout-string": "not a number",
    "timeout-bool": True,
}

DRIFT_MUTANTS = (
    "maintenance-deleted",
    "changelog-job-deleted",
    "workflows-job-deleted",
)

# Mutants of the FORM of a pin, caught by `all_uses_are_sha_pinned` on raw
# text. The helper locates each pin by regex, not by a literal: the SHA and
# comment change on every Dependabot bump, and a literal anchor made the first
# such bump (#219) fail this suite. "uses-quoted-key" is valid YAML GitHub
# runs that the line scan cannot see; only the parsed-inventory cross-check does.
PIN_MUTANTS = (
    "composite-tag-pinned",
    "sha-comment-dropped",
    "tag-pinned-action",
    "uses-quoted-key",
)

# The guarded image cutover's mutants (G T7). Each is applied by the shell
# helper itself to a scratch copy of the tree (see TestImagePublicationInvariants),
# so the edit is single-source, not re-implemented here.
IMAGE_MUTANTS = (
    "image-docker-main-push",
    "image-docker-tag-push",
    "image-docker-pull-request-target",
    "image-docker-push-expression",
    "image-docker-packages-write",
    "image-docker-login",
    "image-docker-cache-to",
    "image-docker-secrets",
    "image-docker-extra-job",
    "image-tag-allowlist-docker",
    "image-workflow-packages-write",
    "image-job-write-all",
    "image-promote-contents-dropped",
    "image-watch-packages-write",
    "image-job-no-permissions-image",
    "image-job-no-permissions-watch",
    "image-job-no-permissions-docker",
    "image-docker-push-step",
    "image-buildx-push",
    "image-type-registry",
    "image-curl-put",
    "image-skopeo-delete",
    "image-crane",
    "image-oras",
    "image-regctl",
    "image-podman-push",
    "image-buildah-push",
    "image-promote-outside",
    "image-stray-ghcr",
    "image-promote-if-vars",
    "image-needs-gate-dropped",
    "image-needs-verify-dropped",
    "image-gate-lower",
    "image-gate-literal-output",
    "image-gate-extra-step",
    "image-gate-literal-env",
    "image-gate-if",
    "image-candidate-ref-head-sha",
    "image-persist-credentials",
    "image-trusted-ref-main",
    "image-cone-mode",
    "image-watch-baselines-dropped",
    "image-gate-checkout",
    "image-git-clone",
    "image-curl-contents",
    "image-run-head-sha",
    "image-download-run-id",
    "image-cancel-in-progress",
    "image-trigger-push-tags",
    "image-trigger-workflow-call",
    "image-trigger-schedule",
    "image-trigger-repository-dispatch",
    "image-trigger-workflow-dispatch",
    "image-types-requested",
    "image-branches-removed",
    "image-tag-caller",
    "image-watch-push",
    "image-watch-pull-request",
    "image-ack-docker",
    "image-ack-image",
    "image-ack-dockerfile",
    "image-ack-baselines",
    "image-gate-workflow-env",
    "image-gate-workflow-defaults",
    "image-docker-image-push",
    "image-skopeo-smoke-glued",
)

# Round-1 mutants (PR Consiliency/pmcp#463, president R1, R3, R4) and the
# specific reason each must produce, not just any [image] reason.
SPECIFIC_REASONS = {
    "image-gate-workflow-env": "top-level keys must be a subset of",
    "image-gate-workflow-defaults": "top-level keys must be a subset of",
    "image-docker-image-push": "contains docker push",
    "image-skopeo-smoke-glued": "uses skopeo outside the pinned local load in build-smoke",
}

# Mutants that only the curl/wget clause of guard (d), or its whole-job
# exemption pin, can kill (president re-check 1, PA-1c).
HTTP_MUTANTS = (
    "image-http-notify-put",
    "image-http-notify-url-repointed",
    "image-http-notify-curlrc",
    "image-http-notify-copied",
    "image-http-upload-T",
    "image-http-data-d",
    "image-http-wget-post-file",
    "image-http-step-shell",
    "image-http-defaults-shell",
    "image-http-quoted-separator",
    "image-http-attached-value",
    "image-http-quoted-method",
)

# Every mutant these tests exercise. Asserted EQUAL to the helper's expected-1
# rows — in BOTH directions — by TestMutationHelperContract, because the
# evidence matrix is generated from that TSV: a phantom row there would
# otherwise appear in the matrix with nothing exercising it.
TESTED_MUTANTS = (
    {
        "bootstrap-suite-decoy",
        "bootstrap-selected-shell",
        "bootstrap-suite-second-copy",
        "bootstrap-step-name-duplicate",
    }
    | {
        "release-xml-root",
        "release-bundle-hidden",
        "release-verifier-env",
        "release-notes-mutated",
        "release-history-shallow",
        "release-suite-env-filter",
        "release-bundle-hidden",
        "release-verifier-env",
        "release-notes-mutated",
    }
    | set(RELEASE_MUTANTS)
    | set(TIMEOUT_MUTANTS)
    | set(DRIFT_MUTANTS)
    | set(PIN_MUTANTS)
    | {"file-deleted", "timeout-deleted", "new-tag-triggered-workflow"}
    | {
        "diagnostics-upload-raw",
        "diagnostics-upload-ungated",
        "diagnostics-sanitize-not-always",
        "diagnostics-retention",
    }
    | {
        "scope-manufactures-asset",
        "gate-no-always",
        "gate-missing-audit",
        "test-needs-before-protection",
        "gate-static-needs",
        "gate-step-false",
        "gate-shell-override",
        "scope-output-rebound",
        "scope-step-id",
        "scope-force-full-unbound",
        "gate-job-name",
        "gate-matrix",
        "workflow-shell-default",
        "audit-step-skipped",
        "audit-step-best-effort",
        "audit-command-omitted",
        "test-path-filtered",
        "gate-context-collision",
        "gate-context-cross-workflow",
        "guard-self-disabled",
        "guard-self-disabled-nonconstant",
    }
    | {"integration-cancelled", "integration-shared-group"}
    | set(IMAGE_MUTANTS)
    | set(HTTP_MUTANTS)
)

# Rows the helper lists with expected exit 0: equivalent forms, and the cases
# the checker is documented NOT to cover.
EXPECTED_GREEN = (
    "needs-as-list",
    "timeout-below-p100",
    "concurrency-added",
    "guard-step-gutted",
    "image-needs-reordered",
)

# Complete [ci-gate] reasons, spelled out on purpose: several controls in
# full_bootstrap_invariants can reject the same edit, so "some reason came
# back" does not show WHICH control is alive (Consiliency/pmcp#435).
STEP_NAMES_REASON = "[ci-gate] selected step names must be unique and literal"
SUITE_BINDING_REASON = (
    "[ci-gate] actual full suite command must bind its unconditional step, name "
    "and invocation"
)
STEP_SHELL_REASON = "[ci-gate] selected verification cannot override its shell"
STEP_SKIP_REASON = "[ci-gate] selected verification cannot be conditionally skipped"
JOB_SKIP_REASON = (
    "[ci-gate] selected jobs must execute except enumerated PR-only checks"
)
WIRING_REASON = (
    "[ci-gate] complete bootstrap job/wiring must match the reviewed contract"
)
CONTEXT_REASON = "[ci-gate] stable context collision or display-name override"

_SUITE_STEP = "[release] missing or changed validation step: Run tests with coverage"
_DOWNSTREAM = "[release] complete downstream execution mapping must remain exact: "
_TIMEOUT = "[timeout] .github/workflows/release.yml:build has "
_CONCURRENCY = (
    "[concurrency] isolate PR cancellation and retain each integration run: "
    ".github/workflows/test.yml"
)
_SAFE_UPLOAD = (
    "[diagnostics] upload only bounded safe reports with run/attempt identity"
)
_GRANT = " grants packages: write or write-all; only image.yml:promote-main may"
_CHECKOUT_FORM = " checkout is neither the trusted nor the candidate form"
_DOCKER_ON = "[image] docker.yml on: must be exactly pull_request to main"
_IMAGE_ON = "[image] image.yml on: must be exactly the workflow_run block"
_WATCH_ON = (
    "[image] image-watch.yml on: must be exactly schedule plus workflow_dispatch"
)
_GATE_FORM = "[image] image.yml:gate differs from its pinned form"
_PROMOTE_NEEDS = "[image] image.yml:promote-main needs must be "

# What the checker must say about each expected-1 row: text that appears in a
# reported reason, one entry per tag the row declares. No commit SHA here, so
# an action bump does not touch this table.
ROW_REASONS: dict[str, tuple[str, ...]] = {
    "tag-case": ("[release] on.push.tags is ['V*'], expected ['v*']",),
    "tags-deleted": ("[release] on.push.tags is None, expected ['v*']",),
    "trigger-pull-request-added": ("[release] extra trigger event(s): pull_request ",),
    "trigger-push-branches-added": (
        "[release] on.push carries branches alongside tags",
    ),
    "trigger-workflow-dispatch-added": (
        "[release] extra trigger event(s): workflow_dispatch ",
    ),
    "trigger-paths-filter-added": ("[release] on.push carries paths alongside tags",),
    "env-dropped": (
        "[release] job 'publish' has environment: None, expected 'release'",
    ),
    "env-renamed": (
        "[release] job 'publish' has environment: 'dev', expected 'release'",
    ),
    "needs-build-dropped": (
        "[release] job 'publish' has needs: None, expected 'build'",
    ),
    "needs-publish-to-build": (
        "[release] job 'github-release' has needs: 'build', expected 'publish'",
    ),
    "continue-on-error-job": (
        "[release] job 'publish' declares continue-on-error: True",
    ),
    "continue-on-error-step": (
        "[release] job 'publish' step 'Publish to PyPI' declares "
        "continue-on-error: True",
    ),
    "if-on-build-job": ("[release] job 'build' declares if: ",),
    "continue-on-error-build-job": (
        "[release] job 'build' declares continue-on-error: True",
    ),
    "new-tag-triggered-workflow": (
        "[release] .github/workflows/release-notes.yml declares on.push.tags: ['v*']",
    ),
    "if-on-publish-job": ("[release] job 'publish' declares if: ",),
    "if-on-publish-step": (
        "[release] job 'publish' step 'Publish to PyPI' declares if: ",
    ),
    "forked-action": ("'attacker-fork/gh-action-pypi-publish@",),
    "permissions-job-widened": (
        "[release] job 'publish' has permissions: "
        "{'id-token': 'write', 'contents': 'write'}",
    ),
    "permissions-workflow-level": (
        "[release] workflow-level permissions: 'write-all'",
    ),
    "job-added": ("(unexpected: exfil)",),
    "job-deleted": (
        "(missing: publish)",
        "[drift] .github/workflows/release.yml (modified): job(s) removed since ",
    ),
    "file-deleted": (
        "[release] .github/workflows/release.yml is missing",
        "[drift] .github/workflows/release.yml (deleted): job(s) removed since ",
    ),
    "timeout-360": (_TIMEOUT + "timeout-minutes: 360, expected",),
    "timeout-1": (_TIMEOUT + "timeout-minutes: 1, expected",),
    "timeout-string": (_TIMEOUT + "timeout-minutes: 'not a number', expected",),
    "timeout-bool": (_TIMEOUT + "timeout-minutes: True, expected",),
    "timeout-deleted": (_TIMEOUT + "no timeout-minutes",),
    "maintenance-deleted": (": notify-worker \u2014 a rename counts as a removal",),
    "changelog-job-deleted": (": changelog \u2014 a rename counts as a removal",),
    "workflows-job-deleted": (": workflows \u2014 a rename counts as a removal",),
    "tag-pinned-action": (
        " uses 'actions/setup-node@v7' \u2014 not pinned to a 40-hex commit SHA",
    ),
    "sha-comment-dropped": ("[pin] .github/workflows/release.yml:",),
    "sha-moved": ("[release] job 'publish' uses: ",),
    "pypa-rolled-back": ("[release] job 'publish' uses: ",),
    "composite-tag-pinned": (
        " uses 'actions/setup-node@v4' \u2014 not pinned to a 40-hex commit SHA",
    ),
    "uses-quoted-key": (
        "uses: inventory mismatch \u2014 seen by the parser but not the scan: "
        "['actions/setup-node@v4']",
    ),
    "guard-self-disabled": (JOB_SKIP_REASON,),
    "guard-self-disabled-nonconstant": (JOB_SKIP_REASON,),
    "bootstrap-suite-decoy": (STEP_NAMES_REASON,),
    "bootstrap-selected-shell": (STEP_SHELL_REASON,),
    "bootstrap-suite-second-copy": (SUITE_BINDING_REASON,),
    "bootstrap-step-name-duplicate": (STEP_NAMES_REASON,),
    "release-suite-removed": (_SUITE_STEP,),
    "release-coverage-drift": (_SUITE_STEP,),
    "release-xml-root": (_SUITE_STEP,),
    "release-suite-env-filter": (_SUITE_STEP,),
    "release-audit-removed": (
        "[release] missing or changed validation step: "
        "Audit locked dependencies before publication",
    ),
    "release-node-removed": ("[release] job 'build' uses: ",),
    "release-history-shallow": (
        "[release] build checkout must retain full history and tags",
    ),
    "release-bundle-hidden": (
        "[release] upload only the verified bundle with immutable ID",
    ),
    "release-verifier-env": (_DOWNSTREAM + "publish",),
    "release-notes-mutated": (_DOWNSTREAM + "github-release",),
    "release-artifact-unverified": (
        "[release] missing downstream archive identity verification: publish",
    ),
    "release-artifact-path-widened": (
        "[release] publish only verified distribution files",
    ),
    "diagnostics-upload-raw": (_SAFE_UPLOAD,),
    "diagnostics-upload-ungated": (
        "[diagnostics] upload must require successful sanitization and honor disable",
    ),
    "diagnostics-sanitize-not-always": (
        "[diagnostics] sanitizer must run after failures and fail closed",
    ),
    "diagnostics-retention": (_SAFE_UPLOAD,),
    "scope-manufactures-asset": (
        "[ci-gate] embedded FULL-only contract changed; deliberate review required",
    ),
    "gate-no-always": (WIRING_REASON,),
    "gate-missing-audit": (WIRING_REASON,),
    "test-needs-before-protection": (
        "[ci-gate] pre-S suite must remain independent and unconditional",
    ),
    "gate-static-needs": (WIRING_REASON,),
    "gate-step-false": (WIRING_REASON,),
    "gate-shell-override": (WIRING_REASON,),
    "scope-output-rebound": (WIRING_REASON,),
    "scope-step-id": (WIRING_REASON,),
    "scope-force-full-unbound": (WIRING_REASON,),
    "gate-job-name": (WIRING_REASON,),
    "gate-matrix": (WIRING_REASON,),
    "workflow-shell-default": (
        "[ci-gate] workflow defaults/env can alter the embedded contract",
    ),
    "audit-step-skipped": (STEP_SKIP_REASON,),
    "audit-step-best-effort": (
        "[ci-gate] selected verification cannot ignore failures",
    ),
    "audit-command-omitted": (
        "[ci-gate] locked P3-A audit execution must remain unconditional and exact",
    ),
    "test-path-filtered": (
        "[ci-gate] Test triggers must remain complete and unfiltered",
    ),
    "gate-context-collision": (
        "[ci-gate] selected jobs cannot rename, ignore failures or override shells",
    ),
    "gate-context-cross-workflow": (CONTEXT_REASON,),
    "integration-cancelled": (_CONCURRENCY,),
    "integration-shared-group": (_CONCURRENCY,),
    "image-docker-main-push": (_DOCKER_ON,),
    "image-docker-tag-push": (
        _DOCKER_ON,
        "[release] .github/workflows/docker.yml declares on.push.tags: ['v*']",
    ),
    "image-docker-pull-request-target": (_DOCKER_ON,),
    "image-docker-push-expression": (
        "[image] docker.yml build push: must be literally false",
    ),
    "image-docker-packages-write": ("[image] docker.yml:build" + _GRANT,),
    "image-docker-login": ("[image] docker.yml must not log in to a registry",),
    "image-docker-cache-to": ("[image] docker.yml must not export a build cache",),
    "image-docker-secrets": ("[image] docker.yml must not reference secrets.",),
    "image-docker-extra-job": ("[image] docker.yml jobs must be exactly {build}",),
    "image-tag-allowlist-docker": (
        "[image] TAG_TRIGGERED_WORKFLOWS must be exactly {release.yml}",
    ),
    "image-workflow-packages-write": ("[image] image.yml:<workflow>" + _GRANT,),
    "image-job-write-all": ("[image] image.yml:verify-upstream" + _GRANT,),
    "image-promote-contents-dropped": (
        "[image] image.yml:promote-main permissions must be exactly ",
    ),
    "image-watch-packages-write": ("[image] image-watch.yml:watch" + _GRANT,),
    "image-job-no-permissions-image": (
        "[image] image.yml:build-smoke must declare permissions",
    ),
    "image-job-no-permissions-watch": (
        "[image] image-watch.yml:watch must declare permissions",
    ),
    "image-job-no-permissions-docker": (
        "[image] docker.yml:build must declare permissions",
    ),
    "image-docker-push-step": ("[image] image.yml:build-smoke contains docker push",),
    "image-buildx-push": ("[image] image.yml:build-smoke contains a buildx --push",),
    "image-type-registry": (
        "[image] image.yml:build-smoke contains a type=registry output",
    ),
    "image-curl-put": (
        "[image] image.yml:build-smoke contains " + cw.MUTATING_HTTP_LABEL,
    ),
    "image-skopeo-delete": ("[image] image.yml:build-smoke runs skopeo delete",),
    "image-crane": ("[image] image.yml:build-smoke contains crane",),
    "image-oras": ("[image] image.yml:build-smoke contains oras",),
    "image-regctl": ("[image] image.yml:build-smoke contains regctl",),
    "image-podman-push": ("[image] image.yml:build-smoke contains podman push",),
    "image-buildah-push": ("[image] image.yml:build-smoke contains buildah push",),
    "image-promote-outside": (
        "[image] image.yml:build-smoke contains an image_publish.py write",
    ),
    "image-stray-ghcr": ("[image] image.yml:build-smoke names ghcr.io",),
    "image-promote-if-vars": (
        "[image] image.yml:promote-main decides on vars.PMCP_IMAGE_PUBLISH in an if:",
    ),
    "image-needs-gate-dropped": (_PROMOTE_NEEDS,),
    "image-needs-verify-dropped": (_PROMOTE_NEEDS,),
    "image-gate-lower": (_GATE_FORM,),
    "image-gate-literal-output": (_GATE_FORM,),
    "image-gate-extra-step": (_GATE_FORM,),
    "image-gate-literal-env": (_GATE_FORM,),
    "image-gate-if": (_GATE_FORM,),
    "image-candidate-ref-head-sha": ("[image] image.yml:build-smoke" + _CHECKOUT_FORM,),
    "image-persist-credentials": ("[image] image.yml:build-smoke" + _CHECKOUT_FORM,),
    "image-trusted-ref-main": ("[image] image.yml:build-smoke" + _CHECKOUT_FORM,),
    "image-cone-mode": ("[image] image.yml:verify-upstream" + _CHECKOUT_FORM,),
    "image-watch-baselines-dropped": (
        "[image] image-watch.yml checkout differs from its pinned form",
    ),
    "image-gate-checkout": ("[image] image.yml:gate" + _CHECKOUT_FORM,),
    "image-git-clone": (
        "[image] image.yml:verify-upstream run step contains "
        "git clone/fetch/pull/checkout",
    ),
    "image-curl-contents": (
        "[image] image.yml:verify-upstream run step contains a contents API path",
    ),
    "image-run-head-sha": (
        "[image] image.yml:build-smoke run step contains workflow_run.head_sha",
    ),
    "image-download-run-id": (
        "[image] image.yml:promote-main downloads another run's artifact",
    ),
    "image-cancel-in-progress": (
        "[image] image.yml:promote-main concurrency must be pmcp-image-main "
        "without cancellation",
    ),
    "image-trigger-push-tags": (_IMAGE_ON,),
    "image-trigger-workflow-call": (_IMAGE_ON,),
    "image-trigger-schedule": (_IMAGE_ON,),
    "image-trigger-repository-dispatch": (_IMAGE_ON,),
    "image-trigger-workflow-dispatch": (_IMAGE_ON,),
    "image-types-requested": (_IMAGE_ON,),
    "image-branches-removed": (_IMAGE_ON,),
    "image-tag-caller": ("[image] image-tag.yml:publish calls image.yml",),
    "image-watch-push": (_WATCH_ON,),
    "image-watch-pull-request": (_WATCH_ON,),
    "image-ack-docker": (
        "[image] release-diff-ack does not cover .github/workflows/docker.yml",
    ),
    "image-ack-image": (
        "[image] release-diff-ack does not cover .github/workflows/image.yml",
    ),
    "image-ack-dockerfile": ("[image] release-diff-ack does not cover Dockerfile",),
    "image-ack-baselines": (
        "[image] release-diff-ack does not cover .consiliency/evidence/image-baselines/",
    ),
}
# These two sets already carry the reason their rows must produce.
ROW_REASONS.update({name: (cw.MUTATING_HTTP_LABEL,) for name in HTTP_MUTANTS})
ROW_REASONS.update({name: (text,) for name, text in SPECIFIC_REASONS.items()})


# --- applying a row with the shell helper -------------------------------------


@functools.lru_cache(maxsize=None)
def _parsed(text: str) -> Any:
    """``yaml.safe_load``, once per distinct text. Callers must not edit it."""
    return yaml.safe_load(text)


class Applied(NamedTuple):
    """One helper row applied to a scratch repository and checked by the CLI."""

    changed: frozenset[str]
    exit_code: int
    reasons: tuple[str, ...]
    files: dict[str, bytes]

    def doc(self, filename: str) -> dict[str, Any]:
        text = self.files[f".github/workflows/{filename}"].decode()
        return copy.deepcopy(_parsed(text))


def _scratch_checker(root: Path) -> Any:
    """The checker of ``root``, parsing each distinct YAML text only once."""
    spec = importlib.util.spec_from_file_location(
        "check_workflows_row", root / "scripts" / "check_workflows.py"
    )
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    checker.yaml = SimpleNamespace(
        safe_load=lambda text: copy.deepcopy(_parsed(text)), YAMLError=yaml.YAMLError
    )
    return checker


def _scratch_files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for top in (".github", "scripts")
        for path in sorted((root / top).rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def _scratch_git(root: Path, *args: str) -> str:
    # Without the caller's GIT_*: under a git hook, GIT_DIR would point these
    # commands at the real checkout.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    # hooksPath: nor may a global hook run in the scratch repository.
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    isolated = ["-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
    return subprocess.run(
        ["git", *identity, *isolated, *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _run_checker(root: Path, base: str) -> tuple[int, tuple[str, ...]]:
    """``check_workflows.py --base-ref <base>`` run in ``root``."""
    out = io.StringIO()
    with pytest.MonkeyPatch.context() as patch, contextlib.redirect_stdout(out):
        for key in [k for k in os.environ if k.startswith("GIT_")]:
            patch.delenv(key)
        patch.delenv("GITHUB_ACTIONS", raising=False)
        patch.chdir(root)
        code = _scratch_checker(root).main(["--base-ref", base])
    lines = out.getvalue().splitlines()
    return code, tuple(
        line.removeprefix("FAIL ") for line in lines if line.startswith("FAIL ")
    )


@pytest.fixture(scope="module")
def mutated(tmp_path_factory: pytest.TempPathFactory) -> Callable[[str], Applied]:
    """Apply a helper row to its own scratch repository; each row runs once."""
    home = tmp_path_factory.mktemp("mutants")
    template = _image_tree(home)
    _scratch_git(template, "init", "-q", "--template=")
    _scratch_git(template, "add", "-A")
    _scratch_git(template, "commit", "-qm", "base")
    base = _scratch_git(template, "rev-parse", "HEAD")
    before = _scratch_files(template)
    # Every reason a row reports below is therefore the row's own.
    assert _run_checker(template, base) == (0, ())

    @functools.lru_cache(maxsize=None)
    def apply(mutant: str) -> Applied:
        root = home / mutant
        shutil.copytree(
            template, root, ignore=shutil.ignore_patterns("__pycache__"), symlinks=True
        )
        try:
            _mutate(root, mutant)
            files = _scratch_files(root)
            changed = frozenset(
                name
                for name in before.keys() | files.keys()
                if before.get(name) != files.get(name)
            )
            if changed:
                _scratch_git(root, "add", "-A")
                _scratch_git(root, "commit", "-qm", mutant)
            code, reasons = _run_checker(root, base)
        finally:
            shutil.rmtree(root)
        return Applied(changed, code, reasons, files)

    return apply


class TestReleaseInvariants:
    @pytest.mark.parametrize("mutant", sorted(RELEASE_MUTANTS))
    def test_mutant_is_rejected(
        self, mutant: str, mutated: Callable[[str], Applied]
    ) -> None:
        reasons = cw.release_invariants(mutated(mutant).doc("release.yml"))
        assert reasons, f"{mutant} passed release_invariants unnoticed"
        assert all(r.startswith("[release]") for r in reasons)
        # The in-memory form other tests build on is the helper's edit.
        doc = release_doc()
        RELEASE_MUTANTS[mutant](doc)
        assert cw.release_invariants(doc) == reasons

    def test_a_deleted_release_file_is_a_failure_not_a_pass(self) -> None:
        # mutant: file-deleted. Nothing else in the checker sees a file that is
        # gone, so the absent case has to be a failure here.
        reasons = cw.release_invariants(None)
        assert reasons and "missing" in reasons[0]

    def test_the_list_form_of_needs_is_accepted(self) -> None:
        # mutant: needs-as-list (expected exit 0). The real file uses the scalar
        # form; rejecting `needs: [build]` would be a false positive on a
        # legitimate edit.
        doc = release_doc()
        _publish(doc)["needs"] = ["build"]
        assert cw.release_invariants(doc) == []

    def test_the_environment_is_checked_by_name_not_by_presence(self) -> None:
        doc = release_doc()
        _publish(doc)["environment"] = "dev"
        reasons = cw.release_invariants(doc)
        assert any("environment" in r and "dev" in r for r in reasons)

    def test_the_step_level_continue_on_error_is_caught_not_just_the_job(self) -> None:
        # The nastiest live mutant: the tag push reports GREEN while the PyPI
        # upload failed. A job-level-only rule is bypassed one level down.
        doc = release_doc()
        _pypi_step(doc)["continue-on-error"] = True
        reasons = cw.release_invariants(doc)
        assert any("step" in r and "continue-on-error" in r for r in reasons)

    def test_an_extra_trigger_event_is_caught_even_with_the_tag_filter_intact(
        self,
    ) -> None:
        # The trigger block below keeps `push.tags: ["v*"]` untouched, so a
        # check that only looks for "v*" in push.tags passes it. It also makes
        # `publish` — id-token: write, against an environment whose
        # protection_rules are [] — reachable from any same-repository PR and
        # from every ordinary push to main.
        doc = release_doc()
        _on(doc).update({"pull_request": {}})
        _on(doc)["push"].update({"branches": ["main"]})
        assert cw._as_list(_on(doc)["push"]["tags"]) == ["v*"], (
            "this test is only meaningful while the tag filter is still correct"
        )
        reasons = cw.release_invariants(doc)
        assert any("extra trigger event" in r for r in reasons)
        assert any("branches" in r for r in reasons)
        assert all(r.startswith("[release]") for r in reasons)

    @pytest.mark.parametrize(
        "trigger",
        [
            {"push": {"tags": ["v*"]}, "pull_request": {}},
            {"push": {"tags": ["v*"]}, "workflow_dispatch": None},
            {"push": {"tags": ["v*"], "branches": ["main"]}},
            {"push": {"tags": ["v*"], "paths": ["**"]}},
            {"push": {"tags": ["v*", "release-*"]}},
        ],
    )
    def test_the_trigger_set_must_be_exactly_a_tag_push(self, trigger: Any) -> None:
        doc = release_doc()
        doc.pop(True)
        doc["on"] = trigger
        assert cw.release_invariants(doc), f"{trigger!r} passed unnoticed"

    def test_the_committed_trigger_set_is_the_only_accepted_one(self) -> None:
        doc = release_doc()
        doc.pop(True)
        doc["on"] = {"push": {"tags": ["v*"]}}
        assert cw.release_invariants(doc) == []

    def test_a_workflow_level_permissions_block_is_caught(self) -> None:
        # It leaves every job's permissions map untouched while widening the
        # build job, so a job-level-only check passes it.
        doc = release_doc()
        doc["permissions"] = "write-all"
        assert any(
            "workflow-level permissions" in r for r in cw.release_invariants(doc)
        )


class TestTagTriggerInvariants:
    """The release path is not one file — it is every file that runs at tag push."""

    @pytest.mark.parametrize("path", sorted(WORKFLOW_DIR.glob("*.y*ml")))
    def test_every_committed_workflow_passes(self, path: Path) -> None:
        doc = yaml.safe_load(path.read_text())
        assert cw.tag_trigger_invariants(doc, path) == []

    def test_a_new_tag_triggered_workflow_is_rejected(self) -> None:
        # mutant: new-tag-triggered-workflow. It passes the release invariants
        # (it is not release.yml), passes drift (a new file has no base
        # version) and never trips release-diff-ack (which greps for
        # release.yml) — so this is the only layer that can see it.
        doc = yaml.safe_load(
            'name: Release notes\non:\n  push:\n    tags:\n      - "v*"\n'
            "jobs:\n  notes:\n    timeout-minutes: 10\n"
        )
        reasons = cw.tag_trigger_invariants(doc, ".github/workflows/release-notes.yml")
        assert reasons and reasons[0].startswith("[release]")
        assert "on.push.tags" in reasons[0]

    def test_only_the_release_workflow_is_allowlisted(self) -> None:
        # docker.yml left the allowlist with the guarded image cutover: it is a
        # read-only pull-request build, so a tag trigger on it is a regression.
        doc = yaml.safe_load('on:\n  push:\n    tags:\n      - "v*"\njobs: {}\n')
        assert cw.TAG_TRIGGERED_WORKFLOWS == {"release.yml"}
        assert cw.tag_trigger_invariants(doc, ".github/workflows/release.yml") == []
        reasons = cw.tag_trigger_invariants(doc, ".github/workflows/docker.yml")
        assert reasons and reasons[0].startswith("[release]")

    def test_a_new_workflow_without_a_tag_trigger_is_fine(self) -> None:
        doc = yaml.safe_load("on:\n  pull_request:\njobs: {}\n")
        assert cw.tag_trigger_invariants(doc, ".github/workflows/anything.yml") == []

    @pytest.mark.real_cwd  # subject IS the committed tree at the invocation root;
    # scripts/check_workflows.py resolves .github/workflows relative to cwd by design.
    def test_the_allowlist_matches_the_committed_tree(self) -> None:
        tag_triggered = set()
        for path in cw.workflow_files():
            on = cw.get_on(yaml.safe_load(path.read_text()))
            push = on.get("push") if isinstance(on, dict) else None
            if isinstance(push, dict) and cw._as_list(push.get("tags")):
                tag_triggered.add(path.name)
        assert tag_triggered == cw.TAG_TRIGGERED_WORKFLOWS


class TestTimeoutInvariants:
    @pytest.mark.parametrize("path", sorted(WORKFLOW_DIR.glob("*.y*ml")))
    def test_every_committed_workflow_passes(self, path: Path) -> None:
        doc = yaml.safe_load(path.read_text())
        assert cw.timeout_invariants(doc, path) == []

    @pytest.mark.parametrize("mutant", sorted(TIMEOUT_MUTANTS))
    def test_mutant_is_rejected(
        self, mutant: str, mutated: Callable[[str], Applied]
    ) -> None:
        doc = mutated(mutant).doc("release.yml")
        value = doc["jobs"]["build"]["timeout-minutes"]
        assert repr(value) == repr(TIMEOUT_MUTANTS[mutant])
        reasons = cw.timeout_invariants(doc, "release.yml")
        assert reasons, f"{mutant} passed timeout_invariants unnoticed"
        assert reasons[0].startswith("[timeout]")

    def test_a_missing_timeout_is_rejected(self) -> None:
        # mutant: timeout-deleted. GitHub's default is 360 minutes.
        doc = {"jobs": {"build": {"runs-on": "ubuntu-latest"}}}
        assert cw.timeout_invariants(doc, "release.yml")

    @pytest.mark.parametrize("value", [10, 12, 20, 25, 30])
    def test_legitimate_values_pass(self, value: int) -> None:
        doc = {"jobs": {"build": {"timeout-minutes": value}}}
        assert cw.timeout_invariants(doc, "release.yml") == []

    def test_true_is_rejected_even_though_python_calls_it_an_int(self) -> None:
        assert cw.timeout_invariants({"jobs": {"b": {"timeout-minutes": True}}}, "x")

    def test_a_reusable_workflow_call_is_skipped(self) -> None:
        # A `uses:` job cannot carry timeout-minutes; requiring one would force
        # invalid YAML.
        doc = {"jobs": {"call": {"uses": "./.github/workflows/other.yml"}}}
        assert cw.timeout_invariants(doc, "x.yml") == []


_SHA = "0123456789abcdef0123456789abcdef01234567"
_COMPOSITE_YML = (
    REPO_ROOT / ".github" / "actions" / "pipeline-bootstrap-setup" / "action.yml"
)


def _write(tmp_path: Path, rel: str, body: str) -> Path:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    return path


def _wf(uses: str) -> str:
    return f"name: x\non:\n  push:\njobs:\n  j:\n    timeout-minutes: 10\n    steps:\n      - uses: {uses}\n"


class TestShaPinning:
    """Consiliency/pmcp#217: every remote `uses:` is `owner/action@<sha> # <release>`."""

    def test_every_committed_file_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.chdir(REPO_ROOT)
        assert cw.all_uses_are_sha_pinned(cw.pin_scan_files()) == []

    def test_the_scan_covers_the_composite_action(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # It runs inside a job holding id-token: write and contents: write, and
        # Dependabot's root entry had never scanned it.
        monkeypatch.chdir(REPO_ROOT)
        assert _COMPOSITE_YML.resolve() in {p.resolve() for p in cw.pin_scan_files()}

    def test_the_committed_tree_has_the_expected_remote_ref_count(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Spelled twice on purpose, like EXPECTED_USES: a new remote action is a
        # deliberate event, and this guard is what makes it one. 34 in the
        # workflows + 1 in the composite.
        #
        # Was 30 until the `audit` job (pip-audit, see #224) added a checkout
        # and a setup-uv; 32 until the `windows-smoke` job
        # (Consiliency/pmcp#388 round 8) added the same two, already-pinned
        # actions. Raising this number is the deliberate step; the guard
        # firing on an unreviewed addition is the point.
        monkeypatch.chdir(REPO_ROOT)
        # Milestone A adds the safe diagnostic artifact uploader.
        # Release alignment adds its explicit Node setup too.
        # Artifact verification checks out its same trusted tag in publish.
        # Separate published-wheel observation uses four read-only actions.
        # The guarded image cutover drops docker.yml's login action and adds
        # eight already-pinned uses: seven in image.yml, one in image-watch.yml.
        # The advisory SDK qualification workflow adds three already-pinned
        # read-only uses: checkout, setup-uv and the receipt upload.
        assert len(cw.remote_uses(cw.pin_scan_files())) == 51

    def test_expected_uses_is_sha_form_without_comments(self) -> None:
        # yaml.safe_load strips comments before _collect_uses runs, so a value
        # carrying `# vX` could never match; a mutable tag defeats the point.
        for job, values in cw.EXPECTED_USES.items():
            for value in values:
                assert cw.re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", value), (
                    job,
                    value,
                )

    def test_the_pypa_pin_is_at_or_above_the_advisory_floor(self) -> None:
        # GHSA-5xjx-3w67-w9x9: <= 1.14.2 is vulnerable. Compared NUMERICALLY —
        # a lexical comparison is how v1.9.0 once looked newer than v1.14.2.
        line = next(
            ln
            for ln in RELEASE_YML.read_text().splitlines()
            if "pypa/gh-action-pypi-publish@" in ln
        )
        comment = line.split("#", 1)[1].strip()
        assert comment.startswith("v")
        version = tuple(int(part) for part in comment[1:].split("."))
        assert version >= (1, 14, 3), comment

    @pytest.mark.parametrize("mutant", PIN_MUTANTS)
    def test_mutant_is_rejected(
        self, mutant: str, tmp_path: Path, mutated: Callable[[str], Applied]
    ) -> None:
        applied = mutated(mutant)
        (name,) = applied.changed
        copy_path = _write(tmp_path, Path(name).name, applied.files[name].decode())
        reasons = cw.all_uses_are_sha_pinned([copy_path])
        assert reasons and all(r.startswith("[pin]") for r in reasons), reasons

    @pytest.mark.parametrize(
        ("uses", "ok"),
        [
            (f"actions/checkout@{_SHA} # v7.0.1", True),
            (f"actions/checkout@{_SHA} #v7.0.1", True),
            (f"owner/repo/sub/dir@{_SHA} # v1", True),  # subdirectory action
            ("actions/checkout@v7", False),  # mutable tag
            ("actions/checkout@main", False),  # branch
            (f"actions/checkout@{_SHA}", False),  # no comment
            (f"actions/checkout@{_SHA[:39]} # v7", False),  # 39 hex
            (f"actions/checkout@{_SHA.upper()} # v7", False),  # not lowercase hex
            ("docker://alpine:3.20", False),  # remote, not pinnable here
        ],
    )
    def test_step_level_forms(self, tmp_path: Path, uses: str, ok: bool) -> None:
        path = _write(tmp_path, ".github/workflows/x.yml", _wf(uses))
        assert (cw.all_uses_are_sha_pinned([path]) == []) is ok, uses

    @pytest.mark.parametrize(
        "step",
        [
            '- "uses": actions/checkout@v7',  # quoted key
            "- uses : actions/checkout@v7",  # space before the colon
            "- {uses: actions/checkout@v7}",  # flow mapping
            "- uses: >-\n          actions/checkout@v7",  # block scalar
            "- uses: 'actions/checkout@v7'",  # quoted value
        ],
    )
    def test_a_uses_the_line_scan_cannot_see_fails_closed(
        self, tmp_path: Path, step: str
    ) -> None:
        # All valid YAML that GitHub executes as a mutable-ref step. The raw
        # scan sees none of them; the parsed inventory does, and the two must
        # be equal. A guard that only reads lines would let these run unpinned.
        body = (
            "name: x\non:\n  push:\njobs:\n  j:\n    timeout-minutes: 10\n"
            f"    steps:\n      {step}\n"
        )
        path = _write(tmp_path, ".github/workflows/x.yml", body)
        assert [s.get("uses") for s in yaml.safe_load(body)["jobs"]["j"]["steps"]] == [
            "actions/checkout@v7"
        ]
        reasons = cw.all_uses_are_sha_pinned([path])
        assert any("inventory mismatch" in r for r in reasons), (step, reasons)

    def test_a_quoted_value_with_a_valid_pin_still_fails_closed(
        self, tmp_path: Path
    ) -> None:
        # Even a correct pin in a form the scan cannot read is refused: the
        # convention is one spelling, so the comment is always visible.
        path = _write(
            tmp_path,
            ".github/workflows/x.yml",
            _wf(f"'actions/checkout@{_SHA}' # v7.0.1"),
        )
        assert cw.all_uses_are_sha_pinned([path]) != []

    def test_the_inventories_agree_on_the_committed_tree(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(REPO_ROOT)
        for path in cw.pin_scan_files():
            assert cw._unseen_by_raw_scan(path) == [], path

    def test_a_same_repository_path_is_skipped(self, tmp_path: Path) -> None:
        path = _write(
            tmp_path, ".github/workflows/x.yml", _wf("./.github/actions/local")
        )
        assert cw.all_uses_are_sha_pinned([path]) == []
        assert cw.remote_uses([path]) == []

    @pytest.mark.parametrize(
        ("uses", "ok"),
        [
            (f"owner/repo/.github/workflows/build.yml@{_SHA} # v1.2.3", True),
            ("owner/repo/.github/workflows/build.yml@main", False),
            ("./.github/workflows/build.yml", True),
        ],
    )
    def test_job_level_reusable_workflows(
        self, tmp_path: Path, uses: str, ok: bool
    ) -> None:
        # A remote reusable workflow is remote code and must be pinned; a
        # same-repository one is reviewed like any file. NOT a blanket skip.
        path = _write(
            tmp_path,
            ".github/workflows/x.yml",
            f"name: x\non:\n  push:\njobs:\n  call:\n    uses: {uses}\n",
        )
        assert (cw.all_uses_are_sha_pinned([path]) == []) is ok, uses

    def test_both_extensions_are_scanned_for_actions_and_workflows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Renaming to .yaml keeps the file executable; it must not leave the scan.
        monkeypatch.chdir(tmp_path)
        _write(tmp_path, ".github/workflows/a.yaml", _wf("actions/checkout@v7"))
        _write(
            tmp_path,
            ".github/actions/thing/action.yaml",
            "name: t\nruns:\n  using: composite\n  steps:\n    - uses: actions/setup-node@v4\n",
        )
        reasons = cw.all_uses_are_sha_pinned(cw.pin_scan_files())
        assert len(reasons) == 2, reasons
        assert any("a.yaml" in r for r in reasons)
        assert any("action.yaml" in r for r in reasons)

    def test_a_composite_runs_block_is_scanned_as_steps(self, tmp_path: Path) -> None:
        path = _write(
            tmp_path,
            ".github/actions/thing/action.yml",
            f"name: t\nruns:\n  using: composite\n  steps:\n    - uses: actions/setup-node@{_SHA} # v4.4.0\n",
        )
        assert cw.remote_uses([path]) == [
            (path, 5, f"actions/setup-node@{_SHA} # v4.4.0")
        ]
        assert cw.all_uses_are_sha_pinned([path]) == []

    def test_the_reason_names_file_line_and_ref(self, tmp_path: Path) -> None:
        path = _write(tmp_path, ".github/workflows/x.yml", _wf("actions/checkout@v7"))
        (reason,) = cw.all_uses_are_sha_pinned([path])
        assert reason.startswith("[pin]")
        assert f"{path}:8" in reason
        assert "actions/checkout@v7" in reason


def _run(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)


def _orphan_commit(cwd: Path) -> str:
    """A commit that RESOLVES but shares no history with HEAD.

    `git commit-tree` takes its committer from the environment, and a CI runner
    has no global git identity — `actions/checkout` does not set one — so the
    identity is supplied explicitly rather than inherited. Without this the test
    passed on a developer machine and failed on the runner, which is the same
    class of "green locally, dead in CI" this whole change exists to prevent.
    """
    identity = {
        "GIT_AUTHOR_NAME": "workflow guard test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "workflow guard test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    env = {**os.environ, **identity}
    tree = subprocess.run(
        ["git", "write-tree"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()
    # Unreachable from any ref, so git gc collects it; nothing is written to the
    # working tree or the index.
    return subprocess.run(
        ["git", "commit-tree", tree, "-m", "no merge base"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway git repo with two workflow files committed."""
    _run(["git", "init", "-q", "-b", "main"], tmp_path)
    _run(["git", "config", "user.email", "t@example.com"], tmp_path)
    _run(["git", "config", "user.name", "test"], tmp_path)
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "test.yml").write_text(
        "name: Test\non:\n  push:\njobs:\n"
        "  alpha:\n    timeout-minutes: 10\n"
        "  beta:\n    timeout-minutes: 10\n"
    )
    (workflows / "maintenance.yml").write_text(
        "name: Maintenance\non:\n  push:\njobs:\n  notify-worker:\n    timeout-minutes: 10\n"
    )
    _run(["git", "add", "-A"], tmp_path)
    _run(["git", "commit", "-qm", "base"], tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _commit(repo: Path, message: str) -> None:
    _run(["git", "add", "-A"], repo)
    _run(["git", "commit", "-qm", message], repo)


class TestJobSetDrift:
    def test_an_unchanged_tree_reports_nothing(self, repo: Path) -> None:
        paths = cw.changed_workflow_paths("HEAD")
        assert cw.job_set_drift(paths, "HEAD") == []

    def test_a_removed_job_fails_and_names_it(self, repo: Path) -> None:
        # mutant: changelog-job-deleted, in miniature.
        path = repo / ".github/workflows/test.yml"
        path.write_text(
            "name: Test\non:\n  push:\njobs:\n  alpha:\n    timeout-minutes: 10\n"
        )
        _commit(repo, "drop beta")
        reasons = cw.job_set_drift([".github/workflows/test.yml"], "HEAD~1")
        assert len(reasons) == 1
        assert reasons[0].startswith("[drift]")
        assert "beta" in reasons[0]

    def test_an_added_job_passes(self, repo: Path) -> None:
        path = repo / ".github/workflows/test.yml"
        path.write_text(path.read_text() + "  gamma:\n    timeout-minutes: 10\n")
        _commit(repo, "add gamma")
        assert cw.job_set_drift([".github/workflows/test.yml"], "HEAD~1") == []

    def test_a_renamed_job_fails(self, repo: Path) -> None:
        # A rename is a removal plus an addition, and the removal is what
        # breaks a required status check that names the old job.
        path = repo / ".github/workflows/test.yml"
        path.write_text(path.read_text().replace("  beta:", "  bravo:"))
        _commit(repo, "rename beta")
        reasons = cw.job_set_drift([".github/workflows/test.yml"], "HEAD~1")
        assert reasons and "beta" in reasons[0]

    def test_a_deleted_file_reports_instead_of_crashing(self, repo: Path) -> None:
        # mutant: maintenance-deleted. Rev 4 read the head blob unconditionally,
        # which raises on a file that is gone — and a traceback does not name
        # the jobs that were removed, so the one guard against silent job
        # deletion would have shipped dead.
        (repo / ".github/workflows/maintenance.yml").unlink()
        _commit(repo, "delete maintenance")
        paths = cw.changed_workflow_paths("HEAD~1")
        assert ".github/workflows/maintenance.yml" in paths, (
            "git diff must include deletions; a worktree glob cannot see a file "
            "that is gone"
        )
        reasons = cw.job_set_drift(paths, "HEAD~1")
        assert len(reasons) == 1
        assert "notify-worker" in reasons[0]
        assert "deleted" in reasons[0]

    def test_a_renamed_file_fails(self, repo: Path) -> None:
        workflows = repo / ".github/workflows"
        (workflows / "maintenance.yml").rename(workflows / "maint.yml")
        _commit(repo, "rename the file")
        paths = cw.changed_workflow_paths("HEAD~1")
        reasons = cw.job_set_drift(paths, "HEAD~1")
        assert reasons and "notify-worker" in reasons[0]

    def test_a_brand_new_workflow_file_passes(self, repo: Path) -> None:
        (repo / ".github/workflows/new.yml").write_text(
            "name: New\non:\n  push:\njobs:\n  fresh:\n    timeout-minutes: 10\n"
        )
        _commit(repo, "add a workflow")
        paths = cw.changed_workflow_paths("HEAD~1")
        assert paths == [".github/workflows/new.yml"]
        assert cw.job_set_drift(paths, "HEAD~1") == []

    def test_an_unresolvable_base_fails_closed(self, repo: Path) -> None:
        # The whole point: a shallow clone, a bad ref or a failed fetch must not
        # look like "every file is new". That would exit 0 with drift silently
        # disabled.
        reasons = cw.job_set_drift(
            [".github/workflows/test.yml"], "0000000000000000000000000000000000000000"
        )
        assert reasons and "does not resolve" in reasons[0]

    def test_a_failing_git_diff_is_never_read_as_no_changes(self, repo: Path) -> None:
        # A base that RESOLVES but shares no history with HEAD makes
        # `git diff A...B` exit 128 with "no merge base". Returning [] there
        # passes every subsequent check vacuously — a different fault from an
        # unresolvable ref, and it defeats the same fail-closed property on
        # exactly the histories where drift matters: divergent or rewritten
        # history, shallow clones, force-pushed bases.
        orphan = _orphan_commit(repo)
        assert cw._base_resolves(orphan), "the orphan must be a resolvable commit"
        with pytest.raises(cw.GitError) as excinfo:
            cw.changed_workflow_paths(orphan)
        assert "no merge base" in str(excinfo.value)

    def test_the_two_drift_faults_are_reported_distinctly(
        self, repo: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # They must not be conflated behind one message: one means "fetch more
        # history", the other means "this base shares no history with HEAD".
        orphan = _orphan_commit(repo)

        assert cw.main(["--base-ref", "definitely-not-a-ref"]) == 1
        unresolvable = capsys.readouterr().out
        assert "does not resolve to a commit" in unresolvable
        assert "no merge base" not in unresolvable

        assert cw.main(["--base-ref", orphan]) == 1
        no_base = capsys.readouterr().out
        assert "no merge base" in no_base
        assert "does not resolve to a commit" not in no_base

    def test_a_failing_base_tree_read_is_not_read_as_a_new_file(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The same defect wearing a different hat: inferring "this path is new"
        # from a non-zero git invocation would make drift pass on a file whose
        # jobs had in fact been deleted.
        def boom(args: list[str]) -> str:
            raise cw.GitError("`git ls-tree` failed (exit 128): simulated")

        monkeypatch.setattr(cw, "_git_checked", boom)
        reasons = cw.job_set_drift([".github/workflows/test.yml"], "HEAD")
        assert reasons and reasons[0].startswith("[drift]")
        assert "simulated" in reasons[0]

    def test_a_missing_base_and_a_new_file_are_distinguished(self, repo: Path) -> None:
        (repo / ".github/workflows/new.yml").write_text(
            "name: New\non:\n  push:\njobs:\n  fresh:\n    timeout-minutes: 10\n"
        )
        _commit(repo, "add a workflow")
        assert cw.job_set_drift([".github/workflows/new.yml"], "HEAD~1") == []
        assert cw.job_set_drift([".github/workflows/new.yml"], "nope-not-a-ref") != []

    def test_invalid_yaml_is_reported_not_raised(self, repo: Path) -> None:
        (repo / ".github/workflows/test.yml").write_text("jobs: [unclosed\n")
        _commit(repo, "break the yaml")
        reasons = cw.job_set_drift([".github/workflows/test.yml"], "HEAD~1")
        assert reasons and "not valid YAML" in reasons[0]


class TestOnKeyParsing:
    """YAML 1.1 reads a bare ``on:`` as the boolean ``True``.

    ``yaml.safe_load`` on the real release.yml yields keys ``['name', True,
    'jobs']``, so ``"on" in doc`` is False and a guard written as ``doc["on"]``
    inside a ``try`` passes vacuously — the guard is dead and looks green.
    Both spellings have to work: drop either branch and one of these goes red.
    """

    def test_the_bare_form_parses_to_the_boolean_true(self) -> None:
        doc = yaml.safe_load(RELEASE_YML.read_text())
        assert "on" not in doc
        assert True in doc

    def test_get_on_reads_the_boolean_key(self) -> None:
        assert cw.get_on({True: {"push": {}}, "jobs": {}}) == {"push": {}}

    def test_get_on_reads_the_string_key(self) -> None:
        assert cw.get_on({"on": {"push": {}}, "jobs": {}}) == {"push": {}}

    def test_the_real_document_passes_with_the_boolean_key(self) -> None:
        # Goes red if only the "on" string branch survives.
        assert cw.release_invariants(release_doc()) == []

    def test_a_quoted_on_key_passes_too(self) -> None:
        # Goes red if only the True branch survives.
        doc = release_doc()
        doc["on"] = doc.pop(True)
        assert cw.release_invariants(doc) == []

    def test_a_document_with_no_trigger_is_reported_not_raised(self) -> None:
        doc = release_doc()
        doc.pop(True)
        reasons = cw.release_invariants(doc)
        assert any("tags" in r for r in reasons)


class TestCheckerEntryPoint:
    def test_the_unmutated_tree_exits_zero(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(REPO_ROOT)
        assert cw.main(["--base-ref", "HEAD"]) == 0

    def test_an_empty_base_ref_skips_drift_and_still_runs_invariants(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.chdir(REPO_ROOT)
        assert cw.main(["--base-ref", ""]) == 0
        out = capsys.readouterr().out
        assert "drift: SKIPPED" in out

    def test_an_unresolvable_base_ref_exits_non_zero(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(REPO_ROOT)
        assert cw.main(["--base-ref", "definitely-not-a-ref"]) == 1

    def test_a_base_with_no_merge_base_exits_non_zero(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(REPO_ROOT)
        orphan = _orphan_commit(REPO_ROOT)
        assert cw.main(["--base-ref", orphan]) == 1

    def test_both_workflow_extensions_are_globbed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # bypass-proofs-187.md §A: globbing *.yml alone left a .yaml workflow
        # unchecked, and GitHub runs both.
        monkeypatch.chdir(REPO_ROOT)
        patterns = {p.suffix for p in cw.workflow_files()}
        assert patterns <= {".yml", ".yaml"}
        assert any(str(p).endswith("release.yml") for p in cw.workflow_files())


# --- the CI wiring itself -----------------------------------------------------

_TEST_WF = yaml.safe_load(TEST_YML.read_text())
_TEST_WF_TEXT = TEST_YML.read_text()


def _job(name: str) -> dict[str, Any]:
    return _TEST_WF["jobs"][name]


def _step_named(job: dict[str, Any], fragment: str) -> dict[str, Any]:
    for step in job["steps"]:
        if fragment in str(step.get("name", "")):
            return step
    raise AssertionError(f"no step named like {fragment!r}")


class TestCiWiring:
    """A correct script wired up wrongly guards nothing, and a script-level test
    cannot see that. These assert the workflow expressions themselves."""

    def test_full_bootstrap_contract_is_wired(self) -> None:
        assert cw.full_bootstrap_invariants(_TEST_WF) == []

    @pytest.mark.parametrize(
        "mutant",
        [
            "scope-manufactures-asset",
            "gate-no-always",
            "gate-missing-audit",
            "test-needs-before-protection",
        ],
    )
    def test_bootstrap_mutants_fail(
        self, mutant: str, mutated: Callable[[str], Applied]
    ) -> None:
        doc = mutated(mutant).doc("test.yml")
        assert cw.full_bootstrap_invariants(doc) == list(ROW_REASONS[mutant])

    @pytest.mark.parametrize(
        "mutant",
        [
            "gate-static-needs",
            "gate-step-false",
            "gate-shell-override",
            "scope-output-rebound",
            "scope-step-id",
            "scope-force-full-unbound",
            "gate-job-name",
            "gate-matrix",
            "workflow-shell-default",
            "audit-step-skipped",
            "audit-step-best-effort",
            "audit-command-omitted",
            "test-path-filtered",
            "gate-context-collision",
            "gate-context-cross-workflow",
        ],
    )
    def test_complete_bootstrap_wiring_mutants_fail(
        self, mutant: str, mutated: Callable[[str], Applied]
    ) -> None:
        applied = mutated(mutant)
        if mutant == "gate-context-cross-workflow":
            reasons = cw.stable_context_invariants(
                applied.doc("maintenance.yml"), Path("maintenance.yml")
            )
        else:
            reasons = cw.full_bootstrap_invariants(applied.doc("test.yml"))
        assert reasons == list(ROW_REASONS[mutant])

    @pytest.mark.parametrize("job", ["ci-scope", "ci-required"])
    @pytest.mark.parametrize("condition", [False, None, 0, "", "${{ false }}"])
    def test_falsy_bootstrap_step_conditions_fail(
        self, job: str, condition: Any
    ) -> None:
        doc = copy.deepcopy(_TEST_WF)
        doc["jobs"][job]["steps"][0]["if"] = condition
        assert cw.full_bootstrap_invariants(doc)

    @pytest.mark.parametrize(
        "mutation",
        [
            "global-env",
            "gate-defaults",
            "scope-environment",
            "scope-container",
            "suite-env",
            "suite-job-env",
        ],
    )
    def test_execution_overrides_fail(self, mutation: str) -> None:
        doc = copy.deepcopy(_TEST_WF)
        if mutation == "global-env":
            doc["env"] = {"PATH": "/wrong"}
        elif mutation == "gate-defaults":
            doc["jobs"]["ci-required"]["defaults"] = {"run": {"shell": "python {0}"}}
        elif mutation == "scope-environment":
            doc["jobs"]["ci-scope"]["environment"] = "wrong"
        elif mutation == "scope-container":
            doc["jobs"]["ci-scope"]["container"] = "untrusted"
        elif mutation == "suite-job-env":
            doc["jobs"]["test"]["env"]["PYTEST_ADDOPTS"] = "-k one_test"
        else:
            suite = next(
                s
                for s in doc["jobs"]["test"]["steps"]
                if s.get("name") == "Run tests with coverage"
            )
            suite["env"] = {"PYTEST_ADDOPTS": "-k one_test"}
        assert cw.full_bootstrap_invariants(doc)

    @pytest.mark.parametrize(
        "condition", [False, "${{ github.event_name == 'never' }}"]
    )
    def test_selected_workflow_verification_cannot_skip(self, condition: Any) -> None:
        doc = copy.deepcopy(_TEST_WF)
        doc["jobs"]["workflows"]["if"] = condition
        assert cw.full_bootstrap_invariants(doc)

    @pytest.mark.parametrize(
        "mutant", ["integration-cancelled", "integration-shared-group"]
    )
    def test_integration_concurrency_mutants_fail(
        self, mutant: str, mutated: Callable[[str], Applied]
    ) -> None:
        doc = mutated(mutant).doc("test.yml")
        assert cw.validation_concurrency_invariants(doc, TEST_YML)

    def test_diagnostic_contract_is_wired(self) -> None:
        assert cw.diagnostic_invariants(_TEST_WF) == []

    @pytest.mark.parametrize(
        "mutant",
        [
            "diagnostics-upload-raw",
            "diagnostics-upload-ungated",
            "diagnostics-sanitize-not-always",
            "diagnostics-retention",
        ],
    )
    def test_diagnostic_mutants_fail(
        self, mutant: str, mutated: Callable[[str], Applied]
    ) -> None:
        doc = mutated(mutant).doc("test.yml")
        assert cw.diagnostic_invariants(doc) == list(ROW_REASONS[mutant])

    @pytest.mark.parametrize("mutation", ["missing", "before-tests", "not-always"])
    def test_diagnostics_environment_cannot_suppress_tests(self, mutation: str) -> None:
        doc = copy.deepcopy(_TEST_WF)
        steps = doc["jobs"]["test"]["steps"]
        recorder = next(
            s for s in steps if s.get("name") == "Record environment identity"
        )
        if mutation == "missing":
            steps.remove(recorder)
        elif mutation == "before-tests":
            steps.remove(recorder)
            steps.insert(0, recorder)
        else:
            recorder.pop("if")
        assert cw.diagnostic_invariants(doc)

    def test_both_guard_jobs_exist(self) -> None:
        assert "workflows" in _TEST_WF["jobs"]
        assert "release-diff-ack" in _TEST_WF["jobs"]

    @pytest.mark.parametrize("name", ["workflows", "release-diff-ack"])
    def test_the_guard_jobs_obey_the_timeout_invariant(self, name: str) -> None:
        assert cw.TIMEOUT_MIN <= _job(name)["timeout-minutes"] <= cw.TIMEOUT_MAX

    @pytest.mark.parametrize("name", ["workflows", "release-diff-ack"])
    def test_the_guard_jobs_repeat_contents_read(self, name: str) -> None:
        # A job-level permissions: block REPLACES the repo default for every
        # scope, so omitting contents: read costs actions/checkout its access.
        assert _job(name)["permissions"]["contents"] == "read"

    @pytest.mark.parametrize("name", ["workflows", "release-diff-ack"])
    def test_the_guard_jobs_check_out_full_history(self, name: str) -> None:
        # Both do a three-dot diff against the base; a depth-1 clone has no base.
        checkout = [s for s in _job(name)["steps"] if "checkout" in str(s.get("uses"))]
        assert checkout and checkout[0]["with"]["fetch-depth"] == 0

    def test_the_checker_step_cannot_fail_open(self) -> None:
        step = _step_named(_job("workflows"), "Check workflow invariants")
        assert "|| true" not in step["run"]
        assert "continue-on-error" not in step
        assert "if" not in step
        assert "scripts/check_workflows.py" in step["run"]

    def test_no_step_of_the_guard_jobs_continues_on_error(self) -> None:
        for name in ("workflows", "release-diff-ack"):
            assert "continue-on-error" not in _job(name)
            for step in _job(name)["steps"]:
                assert "continue-on-error" not in step

    def test_the_guard_job_is_not_restricted_to_pull_request(self) -> None:
        # The invariants are worth running on push and schedule too; only drift
        # needs a base, and the script says so when it has none.
        assert "if" not in _job("workflows")

    def test_the_drift_base_is_the_pr_base_sha_on_pull_request(self) -> None:
        # Rev 2 of the plan wired only github.event.before, which is a PushEvent
        # field and is UNSET on pull_request: every PR would have run with an
        # empty base and skipped drift entirely, on the path that gates merges.
        step = _step_named(_job("workflows"), "Resolve the drift base")
        assert step["env"]["PR_BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
        assert step["env"]["PUSH_BEFORE"] == "${{ github.event.before }}"
        run = step["run"]
        assert 'pull_request) BASE="$PR_BASE_SHA"' in run
        assert 'push)         BASE="$PUSH_BEFORE"' in run
        # schedule / workflow_dispatch fall through to no base.
        assert '*)            BASE=""' in run

    def test_the_resolved_base_is_the_one_passed_to_the_checker(self) -> None:
        resolve = _step_named(_job("workflows"), "Resolve the drift base")
        check = _step_named(_job("workflows"), "Check workflow invariants")
        assert resolve["id"] == "drift-base"
        assert "steps.drift-base.outputs.base" in check["run"]

    def test_actionlint_is_pinned_and_digest_checked_before_extraction(self) -> None:
        step = _step_named(_job("workflows"), "Install actionlint")
        assert step["env"]["ACTIONLINT_VERSION"] == "1.7.12"
        assert (
            step["env"]["ACTIONLINT_SHA256"]
            == "8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"
        )
        run = step["run"]
        assert run.index("sha256sum -c -") < run.index("tar -xzf"), (
            "the digest must be asserted BEFORE extraction"
        )
        # The installed executable is a different byte stream from the archive,
        # so it gets its own assertion rather than the same digest.
        assert "actionlint --version | head -n1" in run

    def test_actionlint_runs_bare_with_no_glob(self) -> None:
        # `actionlint *.yml` leaves a .yaml workflow unchecked.
        step = _step_named(_job("workflows"), "Run actionlint")
        assert step["run"].strip() == "actionlint"

    def test_release_diff_ack_reads_live_labels_not_the_frozen_payload(self) -> None:
        step = _step_named(_job("release-diff-ack"), "Require an acknowledgement")
        run = step["run"]
        # The event payload is frozen at trigger time and a re-run replays it,
        # so a label applied to an already-failed PR would never be seen.
        assert "gh api" in run and "/pulls/" in run
        code = "\n".join(
            line for line in run.splitlines() if not line.lstrip().startswith("#")
        )
        assert "github.event.pull_request.labels" not in code
        # It is allowed as the fallback, passed by env so label text can never
        # be parsed as shell.
        assert "labels.*.name" in step["env"]["PAYLOAD_LABELS_JSON"]
        assert "release-change-approved" in run

    def test_release_diff_ack_passes_when_release_yml_is_untouched(self) -> None:
        step = _step_named(_job("release-diff-ack"), "Require an acknowledgement")
        run = step["run"]
        assert "release|test" in run and "release_artifacts\\.py" in run
        assert "verify_release_bundle\\.py" in run and "check_workflows\\.py" in run
        assert "release_installed\\.py" in run and "p1_probe_server\\.py" in run
        assert "no acknowledgement required" in run

    def test_release_diff_ack_only_runs_on_pull_request(self) -> None:
        assert _job("release-diff-ack")["if"] == "github.event_name == 'pull_request'"


class TestMutationHelperContract:
    """The mutant list and the tests must be the same list.

    Four consecutive plan revisions shipped a mutation contract that disagreed
    with the loop meant to execute it, so the loop certified a checker that had
    never seen half the mutants.
    """

    @staticmethod
    def _rows() -> list[tuple[str, str, str, str]]:
        out = subprocess.run(
            [str(MUTATE_SH), "--list"], capture_output=True, text=True, check=True
        ).stdout
        rows = []
        for line in out.splitlines():
            if not line.strip():
                continue
            parts = line.split("|")
            assert len(parts) == 4, f"malformed mutant row: {line}"
            rows.append((parts[0], parts[1], parts[2], parts[3]))
        return rows

    @pytest.fixture(scope="class")
    def rows(self) -> dict[str, Any]:
        return {row[0]: row for row in self._rows()}

    def test_the_helper_is_executable(self) -> None:
        assert MUTATE_SH.exists()

    def test_names_are_unique(self) -> None:
        names = [row[0] for row in self._rows()]
        assert len(names) == len(set(names))

    @pytest.mark.parametrize("mutant", sorted(TESTED_MUTANTS))
    def test_every_mutant_these_tests_exercise_is_in_the_helper(
        self, mutant: str
    ) -> None:
        rows = {row[0]: row for row in self._rows()}
        assert mutant in rows, f"{mutant} is tested here but the helper cannot apply it"
        assert rows[mutant][1] == "1", f"{mutant} must be expected to fail the checker"

    def test_the_inclusion_is_bidirectional(self) -> None:
        # One-directional (suite ⊆ helper) is not enough: a phantom row appended
        # to the TSV would still pass while nothing here ever exercised it, and
        # the evidence matrix is generated from that TSV.
        expected_to_fail = {row[0] for row in self._rows() if row[1] == "1"}
        assert expected_to_fail == TESTED_MUTANTS, (
            "helper rows and tested mutants have diverged: "
            f"only in helper={sorted(expected_to_fail - TESTED_MUTANTS)}, "
            f"only in tests={sorted(TESTED_MUTANTS - expected_to_fail)}"
        )

    def test_every_listed_row_is_applied_by_these_tests(self) -> None:
        # The rows test_every_row_... runs, against --list: a row missing there
        # could stop applying without anyone noticing (Consiliency/pmcp#464).
        assert {row[0] for row in self._rows()} == TESTED_MUTANTS | set(EXPECTED_GREEN)

    @pytest.mark.parametrize("mutant", sorted(TESTED_MUTANTS | set(EXPECTED_GREEN)))
    def test_every_row_applies_and_gets_its_stated_verdict(
        self, mutant: str, mutated: Callable[[str], Applied], rows: dict[str, Any]
    ) -> None:
        _, expected_exit, tags, _ = rows[mutant]
        applied = mutated(mutant)
        assert applied.changed, f"{mutant} left the scratch tree unchanged"
        assert applied.exit_code == int(expected_exit), applied.reasons
        if mutant in EXPECTED_GREEN:
            assert applied.reasons == ()
            # Not a comment or whitespace edit that nothing could ever see.
            (name,) = applied.changed
            filename = Path(name).name
            committed = _parsed((WORKFLOW_DIR / filename).read_text())
            assert applied.doc(filename) != committed
            return
        stated = ROW_REASONS[mutant]
        for text in stated:
            assert any(text in reason for reason in applied.reasons), (
                text,
                applied.reasons,
            )
        # The stated reasons carry exactly the tags the row declares.
        reported = {
            reason.split(" ", 1)[0]
            for reason in applied.reasons
            if any(text in reason for text in stated)
        }
        assert reported == set(tags.split())

    def test_the_if_expression_matches_the_shell_helper(self) -> None:
        # RELEASE_MUTANTS keeps an in-memory form of each release edit, compared
        # with the helper's by the reasons it produces. This pins the one value
        # where the two had already drifted apart.
        source = MUTATE_SH.read_text()
        assert "github.actor != " in source
        assert "nobody" in _IF_EXPR and "github.actor != " in _IF_EXPR

    @pytest.mark.parametrize("mutant", DRIFT_MUTANTS)
    def test_the_drift_only_mutants_declare_drift_as_their_catcher(
        self, mutant: str
    ) -> None:
        # AC2: drift has to be proven by its own reported reason. The release
        # and timeout invariants only see surviving files, so if drift were
        # replaced by `return []` these would go green with nothing else to
        # catch them.
        rows = {row[0]: row for row in self._rows()}
        assert rows[mutant][2] == "[drift]"

    @pytest.mark.parametrize("mutant", sorted(PIN_MUTANTS))
    def test_the_pin_mutants_declare_pin_as_their_catcher(self, mutant: str) -> None:
        rows = {row[0]: row for row in self._rows()}
        assert rows[mutant][2] == "[pin]"

    @pytest.mark.parametrize("mutant", ["sha-moved", "pypa-rolled-back"])
    def test_the_wrong_commit_mutants_are_caught_by_the_allowlist_not_the_form(
        self, mutant: str
    ) -> None:
        # Both are form-valid pins; if the tag said [pin] the evidence would be
        # claiming a catch the pin invariant cannot make.
        rows = {row[0]: row for row in self._rows()}
        assert rows[mutant][2] == "[release]"

    @pytest.mark.parametrize("mutant", EXPECTED_GREEN)
    def test_the_uncovered_cases_are_listed_as_expected_green(
        self, mutant: str
    ) -> None:
        # Named individually rather than omitted, so the evidence cannot imply
        # coverage that does not exist.
        rows = {row[0]: row for row in self._rows()}
        assert rows[mutant][1] == "0"

    @pytest.mark.parametrize(
        ("source", "allowed"),
        [
            # The one deliberate literal: the v1.9.0 rollback TARGET.
            (MUTATE_SH, {"ec4db0b4ddc65acdf4bff5fa45ac92d78b56bdf0"}),
            # Same target, plus the synthetic fixture SHA and the all-zeros
            # placeholder the CI-wiring tests use.
            (
                Path(__file__),
                {"ec4db0b4ddc65acdf4bff5fa45ac92d78b56bdf0", _SHA, "0" * 40},
            ),
        ],
    )
    def test_no_pin_anchor_hardcodes_a_real_sha(
        self, source: Path, allowed: set[str]
    ) -> None:
        # #219: the first Dependabot bump of the composite's pin changed the
        # line two mutants and two tests anchored on by literal, and CI went
        # red on a correct one-line update. Anchors match the FORM of a pin
        # (`@<40 hex> # <release>`); only a mutation's *target* may be literal.
        found = set(cw.re.findall(r"\b[0-9a-f]{40}\b", source.read_text()))
        assert found <= allowed, sorted(found - allowed)

    def test_an_unknown_mutant_name_is_refused(self) -> None:
        result = subprocess.run(
            [str(MUTATE_SH), "no-such-mutant"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0


# Spelled again here on purpose, like the pins: narrowing the suite (a path, a
# marker, `|| true`) in the workflow and the checker together still needs a
# deliberate edit in this file.
FULL_SUITE_COMMAND = (
    "uv run --locked python -m pytest tests/ -v --tb=short -n auto --dist loadfile "
    "--cov --cov-report=xml --cov-report=term-missing -p tests.ci_diagnostics "
    "--junitxml=.ci-reports/raw/junit.xml --durations=50"
)


def _suite_step(steps: list[dict[str, Any]]) -> dict[str, Any]:
    (step,) = [s for s in steps if s.get("name") == "Run tests with coverage"]
    return step


@pytest.mark.parametrize(
    ("mutant", "reason"),
    [
        ("bootstrap-suite-decoy", STEP_NAMES_REASON),
        ("bootstrap-selected-shell", STEP_SHELL_REASON),
        ("bootstrap-suite-second-copy", SUITE_BINDING_REASON),
        ("bootstrap-step-name-duplicate", STEP_NAMES_REASON),
    ],
)
def test_bootstrap_selected_execution_binds_actual_command(
    mutant: str, reason: str, mutated: Callable[[str], Applied]
) -> None:
    committed = _suite_step(_TEST_WF["jobs"]["test"]["steps"])
    assert committed == {"name": "Run tests with coverage", "run": FULL_SUITE_COMMAND}
    assert cw.EXPECTED_FULL_SUITE_COMMAND == FULL_SUITE_COMMAND
    doc = mutated(mutant).doc("test.yml")
    if mutant == "bootstrap-suite-decoy":
        # The step with the suite's name no longer runs the suite.
        assert _suite_step(doc["jobs"]["test"]["steps"])["run"] == "echo decoy"
    assert cw.full_bootstrap_invariants(doc) == [reason]


@pytest.mark.parametrize("job", ["test", "lint", "audit"])
@pytest.mark.parametrize("name", ["duplicate", 7])
def test_selected_step_names_are_unique_strings(job: str, name: Any) -> None:
    # Consiliency/pmcp#435: no suite step and no `if:` involved, so nothing but
    # the step-name control can reject this.
    doc = copy.deepcopy(_TEST_WF)
    extra = [{"name": name, "run": "true"}]
    # In front: the audit job's last step is bound separately.
    doc["jobs"][job]["steps"][:0] = extra * 2 if name == "duplicate" else extra
    assert cw.full_bootstrap_invariants(doc) == [STEP_NAMES_REASON]


@pytest.mark.parametrize(
    "mutation", ["renamed", "decoy-takes-the-name", "second-copy", "other-job"]
)
def test_the_suite_command_is_bound_to_its_own_step(mutation: str) -> None:
    # Consiliency/pmcp#435: every step name stays unique and no step is
    # conditional, so nothing but the command binding can reject this.
    doc = copy.deepcopy(_TEST_WF)
    steps = doc["jobs"]["test"]["steps"]
    suite = _suite_step(steps)
    if mutation == "renamed":
        suite["name"] = "Run something"
    elif mutation == "decoy-takes-the-name":
        suite["name"] = "Run something"
        steps.append({"name": "Run tests with coverage", "run": "echo decoy"})
    elif mutation == "second-copy":
        steps.append({"name": "Run something", "run": FULL_SUITE_COMMAND})
    else:
        doc["jobs"]["lint"]["steps"].append(copy.deepcopy(suite))
        suite["run"] = "echo decoy"
    assert cw.full_bootstrap_invariants(doc) == [SUITE_BINDING_REASON]


@pytest.mark.parametrize(
    "mutation",
    [
        "release-xml-root",
        "identity-removed",
        "release-history-shallow",
        "build-before-tests",
        "release-suite-env-filter",
    ],
)
def test_release_validation_identity_and_order(
    mutation: str, mutated: Callable[[str], Applied]
) -> None:
    doc = release_doc()
    steps = doc["jobs"]["build"]["steps"]
    if mutation in TESTED_MUTANTS:
        doc = mutated(mutation).doc("release.yml")
    elif mutation == "identity-removed":
        steps[:] = [x for x in steps if x.get("name") != "Record environment identity"]
    else:
        i = next(
            i
            for i, x in enumerate(steps)
            if x.get("name") == "Build and verify exact archives"
        )
        steps.insert(1, steps.pop(i))
    assert any("[release]" in x for x in cw.release_invariants(doc))


@pytest.mark.parametrize("target", ["publish", "github-release"])
def test_release_verification_must_precede_publication(target: str) -> None:
    doc = release_doc()
    steps = doc["jobs"][target]["steps"]
    verify = next(s for s in steps if s.get("name") == "Verify artifact identity")
    steps.remove(verify)
    steps.append(verify)
    assert cw.release_invariants(doc)


@pytest.mark.parametrize(
    "mutation",
    [
        "upload-path",
        "checkout-ref",
        "existing-assets-filter",
        "existing-verify-removed",
    ],
)
def test_release_exact_publication_boundary(mutation: str) -> None:
    doc = release_doc()
    if mutation == "upload-path":
        next(
            s
            for s in doc["jobs"]["build"]["steps"]
            if s.get("name") == "Upload artifacts"
        )["with"]["path"] = "."
    elif mutation == "checkout-ref":
        doc["jobs"]["github-release"]["steps"][0]["with"] = {}
    else:
        step = next(
            s
            for s in doc["jobs"]["github-release"]["steps"]
            if s.get("name") == "Create GitHub Release"
        )
        if mutation == "existing-assets-filter":
            step["run"] = step["run"].replace(
                'gh release download "$tag"',
                'gh release download "$tag" --pattern "*.whl"',
            )
        else:
            step["run"] = "\n".join(
                line
                for line in step["run"].splitlines()
                if "--released-dir" not in line
            )
    assert cw.release_invariants(doc)


@pytest.mark.parametrize(
    "mutation",
    ["hidden-disabled", "verify-env", "notes-bytes", "create-repo", "job-env"],
)
def test_release_upload_and_downstream_mapping(mutation: str) -> None:
    doc = release_doc()
    if mutation == "hidden-disabled":
        next(
            x
            for x in doc["jobs"]["build"]["steps"]
            if x.get("name") == "Upload artifacts"
        )["with"].pop("include-hidden-files")
    elif mutation == "job-env":
        doc["jobs"]["publish"]["env"] = {"GIT_CONFIG_COUNT": "0"}
    else:
        label = {
            "verify-env": "Verify artifact identity",
            "notes-bytes": "Extract release notes",
            "create-repo": "Create GitHub Release",
        }[mutation]
        target = "publish" if mutation == "verify-env" else "github-release"
        step = next(x for x in doc["jobs"][target]["steps"] if x.get("name") == label)
        if mutation == "notes-bytes":
            step["run"] += (
                "\ncp /tmp/other.whl .release-bundle/dist/pmcp-3.0.0-py3-none-any.whl\n"
            )
        else:
            step.setdefault("env", {})["GH_REPO"] = "different/repository"
    assert cw.release_invariants(doc)


@pytest.mark.parametrize(
    "filename",
    [
        ".github/workflows/release.yml",
        ".github/workflows/test.yml",
        "scripts/release_artifacts.py",
        "scripts/verify_release_bundle.py",
        "scripts/ci_environment.py",
        "scripts/check_workflows.py",
        "scripts/release-build-constraints.txt",
        ".github/probe/release_installed.py",
        ".github/probe/p1_probe_server.py",
        ".github/workflows/docker.yml",
        ".github/workflows/image.yml",
        ".github/workflows/image-watch.yml",
        "Dockerfile",
        ".consiliency/evidence/image-baselines/inventory-B1.json",
        ".consiliency/evidence/image-baselines/registry-R2.json",
        ".consiliency/evidence/image-baselines/retention.json",
        "scripts/image_publish.py",
        "scripts/image_registry_readback.py",
        "scripts/image_cutover_inventory.py",
    ],
)
def test_release_acknowledgement_covers_invoked_graph(filename: str) -> None:
    import re

    run = _step_named(_TEST_WF["jobs"]["release-diff-ack"], "Require")["run"]
    match = re.search(r"grep -Eq '([^']+)'", run)
    assert match
    assert (
        subprocess.run(
            ["grep", "-Eq", match[1]],
            input=filename + "\n",
            text=True,
            capture_output=True,
        ).returncode
        == 0
    )


# --- guarded image publication (G T7) -----------------------------------------


def _image_tree(tmp_path: Path) -> Path:
    """A scratch copy of everything the checker and the mutation helper touch."""
    root = tmp_path / "tree"
    shutil.copytree(REPO_ROOT / ".github", root / ".github")
    (root / "scripts").mkdir()
    for name in ("check_workflows.py", "_mutate_workflow.sh"):
        shutil.copy2(REPO_ROOT / "scripts" / name, root / "scripts" / name)
    return root


def _image_reasons(root: Path) -> tuple[list[str], list[str]]:
    """(image reasons, release tag-trigger reasons) for the tree at ``root``."""
    spec = importlib.util.spec_from_file_location(
        "check_workflows_scratch", root / "scripts" / "check_workflows.py"
    )
    assert spec and spec.loader
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    docs = {}
    release: list[str] = []
    for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
        doc = copy.deepcopy(_parsed(path.read_text()))
        docs[path.name] = doc
        release.extend(checker.tag_trigger_invariants(doc, path.name))
    return checker.image_publication_invariants(docs), release


def _mutate(root: Path, mutant: str) -> None:
    result = subprocess.run(
        [str(root / "scripts" / "_mutate_workflow.sh"), mutant],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"{mutant} did not apply: {result.stderr}"


class TestImagePublicationInvariants:
    """Consiliency/pmcp G: every registry write is behind the exact gate."""

    def test_the_committed_tree_passes(self, tmp_path: Path) -> None:
        image, release = _image_reasons(_image_tree(tmp_path))
        assert image == [] and release == []

    @pytest.mark.parametrize("mutant", IMAGE_MUTANTS)
    def test_mutant_is_rejected_with_the_image_tag(
        self, tmp_path: Path, mutant: str
    ) -> None:
        root = _image_tree(tmp_path)
        before, _ = _image_reasons(root)
        _mutate(root, mutant)
        after, release = _image_reasons(root)
        new = [r for r in after if r not in before]
        assert new, f"{mutant} was not rejected"
        assert all(r.startswith("[image] ") for r in after)
        if mutant == "image-docker-tag-push":
            assert release and release[0].startswith("[release]")

    def test_reordered_needs_are_an_equivalent_form(self, tmp_path: Path) -> None:
        root = _image_tree(tmp_path)
        before, _ = _image_reasons(root)
        _mutate(root, "image-needs-reordered")
        after, _ = _image_reasons(root)
        assert after == before

    def test_the_tag_allowlist_parameter_is_checked(self) -> None:
        docs = {
            p.name: yaml.safe_load(p.read_text()) for p in WORKFLOW_DIR.glob("*.y*ml")
        }
        reasons = cw.image_publication_invariants(docs, {"release.yml", "docker.yml"})
        assert any("TAG_TRIGGERED_WORKFLOWS" in r for r in reasons)

    @pytest.mark.parametrize(
        "command",
        [
            "docker push x",
            "docker image push x",
            "podman push x",
            "podman image push x",
            "buildah push x",
            "crane copy a b",
            "oras push a b",
            "regctl image copy a b",
            "docker login ghcr.io",
            "docker buildx build --push .",
            "docker buildx build --output type=registry .",
            "docker buildx build --output type=image,push=true .",
            "curl -X PUT https://example.invalid/v2/x",
            "curl --request DELETE https://example.invalid/v2/x",
            "wget --method=PATCH https://example.invalid/v2/x",
            "curl -X POST \\\n  https://example.invalid/v2/x",
            "python3 scripts/image_publish.py promote",
            "python3 scripts/image_publish.py tag --version 3.0.1",
            "skopeo copy oci-archive:a docker://example.invalid/x",
            "skopeo delete docker://example.invalid/x",
        ],
    )
    def test_publication_commands_outside_promote_main_fail(self, command: str) -> None:
        docs = {
            p.name: yaml.safe_load(p.read_text()) for p in WORKFLOW_DIR.glob("*.y*ml")
        }
        baseline = cw.image_publication_invariants(docs)
        assert baseline == [] and "maintenance.yml" in docs
        docs["extra.yml"] = {
            "on": {"pull_request": None},
            "jobs": {
                "x": {
                    "runs-on": "ubuntu-latest",
                    "timeout-minutes": 10,
                    "steps": [{"run": command}],
                }
            },
        }
        new = [r for r in cw.image_publication_invariants(docs) if r not in baseline]
        assert new and all(r.startswith("[image] ") for r in new)

    def test_the_build_smoke_skopeo_load_is_the_only_allowed_form(self) -> None:
        image = yaml.safe_load((WORKFLOW_DIR / "image.yml").read_text())
        loads = [
            s
            for s in image["jobs"]["build-smoke"]["steps"]
            if "skopeo" in str(s.get("run", ""))
        ]
        assert len(loads) == 1
        assert cw.SKOPEO_SMOKE_LOAD.fullmatch(loads[0]["run"].split("sock ", 1)[1])


class TestMutatingHttpClause:
    """Guard (d)'s curl/wget clause and its single pinned exemption."""

    def test_the_committed_notify_job_hashes_to_the_pin(self) -> None:
        doc = yaml.safe_load((WORKFLOW_DIR / "maintenance.yml").read_text())
        pin = cw.MUTATING_HTTP_EXEMPT[("maintenance.yml", "notify-worker")]
        actual = cw.job_pin(doc["jobs"]["notify-worker"])
        assert actual == pin, (
            f"maintenance.yml:notify-worker hashes to {actual}, but "
            f"MUTATING_HTTP_EXEMPT pins {pin}; re-review the job before re-pinning"
        )
        assert list(cw.MUTATING_HTTP_EXEMPT) == [("maintenance.yml", "notify-worker")]

    def test_a_job_that_does_not_serialize_is_not_exempt(self) -> None:
        assert cw.job_pin({"steps": [{"run": float("nan")}]}) is None
        assert cw.job_pin({"steps": [{"run": object()}]}) is None

    @pytest.mark.parametrize("mutant", HTTP_MUTANTS)
    def test_mutant_is_rejected_by_the_curl_wget_clause(
        self, tmp_path: Path, mutant: str
    ) -> None:
        root = _image_tree(tmp_path)
        before, _ = _image_reasons(root)
        _mutate(root, mutant)
        after, _ = _image_reasons(root)
        new = [r for r in after if r not in before]
        assert new and all(r.startswith("[image] ") for r in new)
        assert any(r.endswith(cw.MUTATING_HTTP_LABEL) for r in new), new

    @pytest.mark.parametrize(
        "command",
        [
            "curl -X PUT u",
            "curl -XPUT u",
            "curl --request PATCH u",
            "wget --method=DELETE u",
            "curl -T f u",
            "curl --upload-file f u",
            "curl -d x u",
            "curl -sd x u",
            "curl -sfT f u",
            "curl --data-binary @f u",
            "curl --data-raw x u",
            "curl --data-urlencode x u",
            "curl --json x u",
            "curl -F a=b u",
            "curl --form a=b u",
            "wget --post-data=x u",
            "wget --post-file=f u",
            "wget --body-data=x u",
            "wget --body-file=f u",
            # Round 1 (president R2): read as bash reads it.
            'curl "$URL?x=1&y=2" -X PUT',
            'curl "https://h/x;y" -T f',
            'curl "https://h/x|y" -d x',
            'curl -T/tmp/payload "$URL"',
            "curl -T./image.tar u",
            'curl -d@payload "$URL"',
            'curl -d\'{"a":1}\' "$URL"',
            "curl -sfd@f u",
            'curl -F"x=y" "$URL"',
            "curl -F'file=@image.tar' u",
            'curl -X"PUT" u',
            "curl -X'DELETE' u",
            'curl --""data @f u',
            'curl -""X PUT u',
            'c""url -X PUT u',
            'wget "http://e.com?a=1&b=2" --post-data=abc',
            'wget "http://e.com?a=1&b=2" --method=DELETE',
            'wget --post-""data=x u',
            # Regression cases, each flagged at 5d416e4.
            "/usr/bin/curl -T f u",
            "timeout 5 curl -X PUT u",
            "X=$(curl -sf -X PUT u)",
            "X=`curl -T f u`",
            "env A=1 curl -d x u",
            'bash -c "curl -X PUT u"',
            "sh -c 'curl -d x u'",
            'ssh host "curl -T f u"',
        ],
    )
    def test_the_detector_flags_explicit_and_implied_methods(
        self, command: str
    ) -> None:
        assert cw.mutating_http(command)

    @pytest.mark.parametrize(
        "command",
        [
            "curl -sf --max-time 2 http://127.0.0.1:3399/health",
            "curl -fsSL -o a.tgz https://example.invalid/a.tgz",
            "curl -X GET u",
            "curl -I u",
            'curl -s "https://h/x?a=1&b=2"',
            'curl -s "$URL" | grep -F needle',
            'curl -fsSL -o a.tgz "$URL" && tar -xzf a.tgz -T files.txt',
            'wget -qO- "https://h/x?a=1&b=2"',
        ],
    )
    def test_the_detector_leaves_reads_alone(self, command: str) -> None:
        assert not cw.mutating_http(command)

    def test_the_existing_gets_in_test_yml_are_not_flagged(self) -> None:
        texts = [
            cw._step_text(step)
            for job in _TEST_WF["jobs"].values()
            for step in cw._steps(job)
            if "curl" in str(step.get("run", ""))
        ]
        assert len(texts) == 2
        assert not any(cw.mutating_http(text) for text in texts)

    @pytest.mark.parametrize("where", ["step", "job", "workflow"])
    def test_shell_and_defaults_are_scanned_and_never_exempt(self, where: str) -> None:
        docs = {
            p.name: yaml.safe_load(p.read_text()) for p in WORKFLOW_DIR.glob("*.y*ml")
        }
        baseline = cw.image_publication_invariants(docs)
        shell = 'curl -sf -X PUT --data-binary @{0} "$URL"'
        notify = docs["maintenance.yml"]
        if where == "step":
            notify["jobs"]["notify-worker"]["steps"][0]["shell"] = shell
        elif where == "job":
            notify["jobs"]["notify-worker"]["defaults"] = {"run": {"shell": shell}}
        else:
            notify["defaults"] = {"run": {"shell": shell}}
        new = [r for r in cw.image_publication_invariants(docs) if r not in baseline]
        assert any(r.endswith(cw.MUTATING_HTTP_LABEL) for r in new), new


class TestRoundOneGuards:
    """PR Consiliency/pmcp#463 round 1: R1 (top-level keys), R3, R4."""

    @pytest.mark.parametrize("mutant", sorted(SPECIFIC_REASONS))
    def test_mutant_reports_its_specific_reason(
        self, tmp_path: Path, mutant: str
    ) -> None:
        root = _image_tree(tmp_path)
        before, _ = _image_reasons(root)
        _mutate(root, mutant)
        after, _ = _image_reasons(root)
        new = [r for r in after if r not in before]
        assert any(SPECIFIC_REASONS[mutant] in r for r in new), new

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("env", {"BASH_ENV": "$(echo open=yes >>$GITHUB_OUTPUT)"}),
            ("defaults", {"run": {"shell": "bash {0}"}}),
            ("concurrency", {"group": "x"}),
        ],
    )
    def test_extra_top_level_keys_in_image_yml_are_refused(
        self, key: str, value: Any
    ) -> None:
        docs = {
            p.name: yaml.safe_load(p.read_text()) for p in WORKFLOW_DIR.glob("*.y*ml")
        }
        reason = "image.yml top-level keys must be a subset of"
        assert not any(reason in r for r in cw.image_publication_invariants(docs))
        docs["image.yml"][key] = value
        new = [r for r in cw.image_publication_invariants(docs) if reason in r]
        assert new and key in new[0]


def _nested_bash_c(depth: int, *, double: bool) -> str:
    """``curl -s -X PUT "$URL"`` inside ``depth`` nested ``bash -c`` layers."""
    import shlex

    text = 'curl -s -X PUT "$URL"'
    for _ in range(depth):
        if double:
            escaped = text.replace("\\", "\\\\").replace('"', '\\"')
            escaped = escaped.replace("$", "\\$").replace("`", "\\`")
            text = f'bash -c "{escaped}"'
        else:
            text = "bash -c " + shlex.quote(text)
    return text


# Writes that 5d416e4 refused and the round-1 shell-word classifier accepted
# (president re-check of PR Consiliency/pmcp#463, A1-A23). R6 keeps the
# 5d416e4 detector as a second check, so each must stay flagged.
REGRESSION_CASES_5D416E4 = {
    "A1": 'curl -s $(echo -s) -X PUT "$URL"',
    "A2": 'curl -s --max-time $((30)) -X PUT "$URL"',
    "A3": 'curl -s `echo -s` -X PUT "$URL"',
    "A4": 'curl -s -o >(cat >/dev/null) -X PUT "$URL"',
    "A5": 'curl -s -u $(echo a:b) -T f "$URL"',
    "A6": "# don't retry\ncurl -sf '<url>' -X PUT\n# that's all",
    "A7": "# don't retry\ncurl -s -X 'PUT' \"$URL\"\n# that's all",
    "A8": '# don\'t log the token\nX=$(curl -s -X PUT "$URL")',
    "A9": '# it\'s fine\ntrue;curl -s -X PUT "$URL"',
    "A10": '# it\'s fine\n(curl -s -X PUT "$URL")',
    "A11": '# it\'s fine\nX=`curl -s -T f "$URL"`',
    "A12": '# it\'s fine\ntrue&&curl -s -d x "$URL"',
    "A13": 'cat <<EOF >/dev/null\nit\'s\nEOF\nX=$(curl -s -X PUT "$URL")',
    "A14-depth5-double": _nested_bash_c(5, double=True),
    "A14-depth5-single": _nested_bash_c(5, double=False),
    "A14-depth8-double": _nested_bash_c(8, double=True),
    "A14-depth8-single": _nested_bash_c(8, double=False),
    "A15-depth6-double": _nested_bash_c(6, double=True),
    "A15-depth6-single": _nested_bash_c(6, double=False),
    "A16": 'curl.exe -s -X PUT "$URL"',
    "A17": 'curl -s -X "PUT " "$URL"',
    "A18": '# don\'t log it\nX=$(wget -q -O- --post-data=x "$URL")',
    "A19": 'wget -q -O /dev/null $(echo -q) --method=PUT "$URL"',
    "A20": '$(which curl) -s -X PUT "$URL"',
    "A21": '"$(command -v curl)" -s -X PUT "$URL"',
    "A22": '${CURL:-curl} -s -X PUT "$URL"',
    "A23": 'curl -s -X P${EMPTY}UT "$URL"',
}


class TestNeverWeakerThan5d416e4:
    """R6: the guard's curl/wget clause is the union of both detectors."""

    @pytest.mark.parametrize(
        "case", sorted(REGRESSION_CASES_5D416E4), ids=sorted(REGRESSION_CASES_5D416E4)
    )
    def test_each_5d416e4_refusal_stays_flagged(self, case: str) -> None:
        assert cw.mutating_http(REGRESSION_CASES_5D416E4[case])

    @pytest.mark.parametrize(
        "case", sorted(REGRESSION_CASES_5D416E4), ids=sorted(REGRESSION_CASES_5D416E4)
    )
    def test_the_kept_5d416e4_detector_flags_each_case(self, case: str) -> None:
        assert cw._mutating_http_5d416e4(REGRESSION_CASES_5D416E4[case])

    def test_the_union_never_unflags_what_the_old_detector_flags(self) -> None:
        texts = [
            cw._step_text(step)
            for path in WORKFLOW_DIR.glob("*.y*ml")
            for job in cw._jobs(yaml.safe_load(path.read_text())).values()
            for step in cw._steps(job)
        ]
        assert texts
        for text in texts:
            if cw._mutating_http_5d416e4(text):
                assert cw.mutating_http(text)
