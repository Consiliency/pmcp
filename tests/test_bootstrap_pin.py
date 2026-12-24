"""Privileged bootstrap must fail closed before any mutable tool install."""

import copy
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ".github/workflows/pipeline-bootstrap.yml"
SETUP_ACTION = ".github/actions/pipeline-bootstrap-setup/action.yml"

# The only lines of the install step that may name a URL, a remote or a fetch.
# Equality is the check: listing bad token spellings would miss the next one.
REMOTE_LINE = (
    'git -C "$gp_dir" remote add origin '
    '"https://github.com/${GOVERNED_PIPELINE_REPOSITORY}.git"'
)
HEADER_KEY_LINE = "GIT_CONFIG_KEY_0=http.https://github.com/.extraheader \\"
FETCH_LINE = 'git -C "$gp_dir" fetch --depth 1 origin "$GOVERNED_PIPELINE_REF"'

GIT_TRACING = re.compile(r"GIT_TRACE|GIT_CURL_VERBOSE")
XTRACE = re.compile(
    r"xtrace|SHELLOPTS"
    r"|\bset\b[^\n;&|]*\s-[A-Za-z]*x"
    r"|\b(?:ba|da|k|z)?sh\b[^\n;&|]*\s-[A-Za-z]*x"
)


def _load(path: str) -> dict[Any, Any]:
    doc = yaml.safe_load((ROOT / path).read_text())
    assert isinstance(doc, dict)
    return doc


def _install_step(doc: dict[Any, Any]) -> dict[str, Any]:
    return next(
        s
        for s in doc["jobs"]["bootstrap"]["steps"]
        if s.get("name") == "Install governed-pipeline CLI"
    )


def _strings(node: object) -> Iterator[str]:
    """Every key and value, so env blocks and run scripts are both read."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(key)
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def _credential_exposures(
    workflow: dict[Any, Any], action: dict[Any, Any]
) -> list[str]:
    """Edits that would store the fetch credential in a URL or print it in a log.

    This catches accidental edits. It is no defence against a workflow author
    who sets out to hide one; exact-head review is.
    """
    step = _install_step(workflow)
    stripped = [line.strip() for line in step["run"].splitlines()]
    lines = [line for line in stripped if not line.startswith("#")]
    found = []
    if [line for line in lines if "://" in line] != [REMOTE_LINE, HEADER_KEY_LINE]:
        found.append("url")
    if [line for line in lines if re.search(r"\bremote\b", line)] != [REMOTE_LINE]:
        found.append("remote")
    if [line for line in lines if re.search(r"\bfetch\b", line)] != [FETCH_LINE]:
        found.append("fetch")
    # An earlier step can export a variable to this one, so read every string.
    if any(GIT_TRACING.search(text) for text in _strings([workflow, action])):
        found.append("git-tracing")
    # xtrace prints the encoded credential when it is assigned, before the mask
    # exists. Refuse it in the whole step and in each place that sets its shell.
    job = workflow["jobs"]["bootstrap"]
    shell_settings = [
        step["run"],
        step.get("shell"),
        step["env"],
        *(scope.get(key) for scope in (job, workflow) for key in ("env", "defaults")),
    ]
    if any(XTRACE.search(text) for text in _strings(shell_settings)):
        found.append("xtrace")
    return found


def test_bootstrap_installs_only_exact_verified_lock() -> None:
    doc = yaml.safe_load(
        (ROOT / ".github/workflows/pipeline-bootstrap.yml").read_text()
    )
    step = next(
        s
        for s in doc["jobs"]["bootstrap"]["steps"]
        if s.get("name") == "Install governed-pipeline CLI"
    )
    assert (
        step["env"]["GOVERNED_PIPELINE_REF"]
        == "798109d271405378c9f15bdf9db9a383814d5f42"
    )
    assert (
        step["env"]["GOVERNED_PIPELINE_LOCK_SHA256"]
        == "72ce0d6e867d66a99ba8965802b8740135b40d204a3fa49196a4f2079eed3afc"
    )
    assert (
        step["env"]["GOVERNED_PIPELINE_REPOSITORY"] == "Consiliency/governed-pipeline"
    )
    script = step["run"]
    assert script.index("::add-mask::") < script.index("GIT_CONFIG_VALUE_0=")
    assert "||" not in script and "git clone" not in script
    assert "npm install" not in script
    assert 'npm ci --ignore-scripts --prefix "$gp_dir"' in script
    assert "rev-parse FETCH_HEAD)" in script
    assert (
        script.index("rev-parse FETCH_HEAD)")
        < script.index("sha256sum -c -")
        < script.index("npm ci")
    )
    assert "x-access-token:${" not in script
    assert doc["jobs"]["bootstrap"]["permissions"] == {
        "id-token": "write",
        "contents": "write",
    }


def test_bootstrap_dispatch_boundary_remains_separate() -> None:
    doc = yaml.safe_load(
        (ROOT / ".github/workflows/pipeline-bootstrap.yml").read_text()
    )
    events = doc.get("on", doc.get(True))
    assert set(events) == {"repository_dispatch", "workflow_dispatch"}


def test_bootstrap_fetch_neither_stores_nor_traces_the_credential() -> None:
    assert _credential_exposures(_load(WORKFLOW), _load(SETUP_ACTION)) == []


def _replace(old: str, new: str) -> Callable[[dict[Any, Any], dict[Any, Any]], None]:
    def edit(workflow: dict[Any, Any], action: dict[Any, Any]) -> None:
        step = _install_step(workflow)
        assert step["run"].count(old) == 1
        step["run"] = step["run"].replace(old, new)

    return edit


def _first(line: str) -> Callable[[dict[Any, Any], dict[Any, Any]], None]:
    def edit(workflow: dict[Any, Any], action: dict[Any, Any]) -> None:
        step = _install_step(workflow)
        step["run"] = f"{line}\n{step['run']}"

    return edit


def _set(
    scope: str, key: str, value: object
) -> Callable[[dict[Any, Any], dict[Any, Any]], None]:
    def edit(workflow: dict[Any, Any], action: dict[Any, Any]) -> None:
        target = {
            "workflow": workflow,
            "job": workflow["jobs"]["bootstrap"],
            "step": _install_step(workflow),
        }[scope]
        if isinstance(value, dict):
            target[key] = {**target.get(key, {}), **value}
        else:
            target[key] = value

    return edit


def _export_from_setup_action(workflow: dict[Any, Any], action: dict[Any, Any]) -> None:
    action["runs"]["steps"][-1]["run"] += '\necho GIT_TRACE=1 >> "$GITHUB_ENV"'


HOST = "https://github.com/${GOVERNED_PIPELINE_REPOSITORY}.git"
TOKEN_HOST = HOST.replace("https://", "https://$GOVERNED_PIPELINE_TOKEN@")
MASK = 'echo "::add-mask::$auth_base64"'
FETCH = "fetch --depth 1 origin"


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        pytest.param(_replace(HOST, TOKEN_HOST), ["url", "remote"], id="bare-token"),
        pytest.param(
            _replace(HOST, HOST.replace("://", "://x-access-token:$auth@")),
            ["url", "remote"],
            id="user-and-token",
        ),
        pytest.param(
            _replace(MASK, f'{MASK}\ngit -C "$gp_dir" remote set-url origin "$url"'),
            ["remote"],
            id="second-remote-command",
        ),
        pytest.param(
            _replace(FETCH, 'fetch --depth 1 "$url"'), ["fetch"], id="fetch-from-url"
        ),
        pytest.param(
            _replace(MASK, f'{MASK}\ngit -C "$gp_dir" fetch "$url"'),
            ["fetch"],
            id="second-fetch",
        ),
        pytest.param(_first("set -x"), ["xtrace"], id="set-x"),
        pytest.param(_first("set -euxo pipefail"), ["xtrace"], id="set-combined"),
        pytest.param(_first("set -e -x"), ["xtrace"], id="set-separate"),
        pytest.param(_first("set -o xtrace"), ["xtrace"], id="set-o-xtrace"),
        pytest.param(
            _set("step", "shell", "bash -ex {0}"), ["xtrace"], id="step-shell"
        ),
        pytest.param(
            _set("job", "defaults", {"run": {"shell": "bash -x {0}"}}),
            ["xtrace"],
            id="job-default-shell",
        ),
        pytest.param(
            _set("workflow", "env", {"SHELLOPTS": "xtrace"}),
            ["xtrace"],
            id="workflow-shellopts",
        ),
        pytest.param(_first("export GIT_TRACE=1"), ["git-tracing"], id="git-trace"),
        pytest.param(
            _replace("GIT_CONFIG_COUNT=1", "GIT_TRACE_CURL=1 GIT_CONFIG_COUNT=1"),
            ["git-tracing"],
            id="git-trace-curl-on-the-fetch",
        ),
        pytest.param(
            _set("step", "env", {"GIT_TRACE_PACKET": "1"}),
            ["git-tracing"],
            id="step-env-git-trace-packet",
        ),
        pytest.param(
            _set("job", "env", {"GIT_CURL_VERBOSE": "1"}),
            ["git-tracing"],
            id="job-env-git-curl-verbose",
        ),
        pytest.param(
            _export_from_setup_action, ["git-tracing"], id="exported-by-setup-action"
        ),
    ],
)
def test_each_credential_exposing_edit_is_refused(
    edit: Callable[[dict[Any, Any], dict[Any, Any]], None], expected: list[str]
) -> None:
    workflow, action = _load(WORKFLOW), _load(SETUP_ACTION)
    before = copy.deepcopy((workflow, action))
    edit(workflow, action)
    assert (workflow, action) != before
    assert _credential_exposures(workflow, action) == expected
