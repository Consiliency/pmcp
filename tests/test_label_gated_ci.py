"""What the owner-acknowledged CI steps do, run rather than read.

Most tests here run a step's own shell or Python text from ``test.yml``, with
``git`` and ``gh`` replaced by stubs, so a rewrite of the step cannot leave
them passing on a copy. The structural guards live in
``tests/test_workflow_guards.py``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.test_workflow_guards import cw

REPO_ROOT = Path(__file__).resolve().parents[1]
_WORKFLOWS = REPO_ROOT / ".github" / "workflows"
_JOBS = yaml.safe_load((_WORKFLOWS / "test.yml").read_text())["jobs"]
_RELEASE_JOBS = yaml.safe_load((_WORKFLOWS / "release.yml").read_text())["jobs"]
_AUDIT_TOOL_LOCK = "scripts/pip-audit-requirements.txt"


def _step(job: dict[str, Any], fragment: str) -> dict[str, Any]:
    found = [s for s in job["steps"] if fragment in str(s.get("name", ""))]
    assert len(found) == 1, (fragment, [s.get("name") for s in found])
    return found[0]


def _bash(
    script: str, cwd: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run a step the way Actions does: ``bash -e`` on a script file."""
    path = cwd / "step.sh"
    path.write_text(script)
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", str(path)],
        cwd=cwd,
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=False,
    )


# --- release-diff-ack (Consiliency/pmcp#471) ----------------------------------


def _acknowledge(
    tmp_path: Path, changed: list[str], labels: str = ""
) -> subprocess.CompletedProcess[str]:
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (tmp_path / "changed").write_text("".join(f"{name}\n" for name in changed))
    (tmp_path / "labels").write_text(labels)
    for name, source in (("git", "changed"), ("gh", "labels")):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\ncat "{tmp_path / source}"\n')
        stub.chmod(0o755)
    run = _step(_JOBS["release-diff-ack"], "Require an acknowledgement")["run"]
    return _bash(
        re.sub(r"\$\{\{.*?\}\}", "x", run),
        tmp_path,
        {
            "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
            "GITHUB_BASE_REF": "main",
            "PAYLOAD_LABELS_JSON": "[]",
        },
    )


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/release.yml",
        ".github/workflows/test.yml",
        "Dockerfile",
        "scripts/check_workflows.py",
        ".github/probe/p1_probe_server.py",
        _AUDIT_TOOL_LOCK,
        *cw.ACK_REQUIRED_PATHS,
    ],
)
def test_the_acknowledgement_refusal_names_the_files_that_need_it(
    tmp_path: Path, path: str
) -> None:
    result = _acknowledge(tmp_path, ["README.md", path, "src/pmcp/cli.py"])
    assert result.returncode == 1, result.stdout + result.stderr
    (refusal,) = [
        line for line in result.stdout.splitlines() if line.startswith("::error::")
    ]
    assert path in refusal
    assert "release-change-approved" in refusal
    # Only what the check matched: no file that needs nothing, and no
    # release.yml on a PR that does not touch it.
    assert "README.md" not in refusal and "src/pmcp/cli.py" not in refusal
    if path != ".github/workflows/release.yml":
        assert "release.yml" not in refusal


def test_a_non_ascii_name_is_not_quoted_past_the_acknowledgement() -> None:
    # Quoted, `"…/image-baselines/\\303…"` starts with `"` and matches nothing.
    run = _step(_JOBS["release-diff-ack"], "Require an acknowledgement")["run"]
    assert "git -c core.quotePath=false diff --name-only" in run


def test_the_acknowledgement_refusal_names_every_matched_file(tmp_path: Path) -> None:
    changed = ["Dockerfile", "README.md", "scripts/image_publish.py"]
    result = _acknowledge(tmp_path, changed)
    assert result.returncode == 1
    assert "Dockerfile, scripts/image_publish.py." in result.stdout


def test_the_acknowledgement_list_shown_is_the_pattern_that_decides() -> None:
    # One pattern in the step: the log prints the function that holds it, so
    # there is no second list to fall out of date.
    run = _step(_JOBS["release-diff-ack"], "Require an acknowledgement")["run"]
    assert run.count("grep -E") == 1
    assert "declare -f needs_ack" in run


def test_an_unlabelled_refusal_prints_every_covered_kind(tmp_path: Path) -> None:
    result = _acknowledge(tmp_path, ["Dockerfile"])
    for fragment in ("release|test|docker", "image-baselines", "check_workflows"):
        assert fragment in result.stdout


@pytest.mark.parametrize(
    "changed", [[], ["README.md"], ["docs/Dockerfile"], ["scripts/check_workflows.pyi"]]
)
def test_other_changes_need_no_acknowledgement(
    tmp_path: Path, changed: list[str]
) -> None:
    result = _acknowledge(tmp_path, changed)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no acknowledgement required" in result.stdout


def test_the_label_acknowledges_and_a_similar_one_does_not(tmp_path: Path) -> None:
    for number, (label, expected) in enumerate(
        (("release-change-approved\n", 0), ("not-release-change-approved\n", 1))
    ):
        case = tmp_path / str(number)
        case.mkdir()
        assert _acknowledge(case, ["Dockerfile"], label).returncode == expected


# --- the audit tool's own dependencies (Consiliency/pmcp#436) -----------------


def _audits() -> dict[str, str]:
    return {
        "test": _step(_JOBS["audit"], "pip-audit")["run"],
        "release": _step(_RELEASE_JOBS["build"], "Audit locked dependencies")["run"],
    }


def test_both_audits_run_the_same_commands() -> None:
    audits = _audits()
    assert audits["test"] == audits["release"]


@pytest.mark.parametrize("workflow", ["test", "release"])
def test_the_audit_tool_is_installed_only_from_hashed_wheels(workflow: str) -> None:
    lines = _audits()[workflow].splitlines()
    installs = [line for line in lines if "pip install" in line]
    assert len(installs) == 1
    words = installs[0].split()
    assert "--require-hashes" in words
    # A source distribution would run a build backend that no hash covers.
    assert "--no-build" in words
    assert words[words.index("-r") + 1] == _AUDIT_TOOL_LOCK
    assert not any("--with" in line or "uvx" in line for line in lines)
    # The audited input and the policy flags are unchanged.
    assert lines[0].startswith("uv export --locked --all-extras --dev ")
    assert lines[-1].endswith(
        '/bin/pip-audit" --progress-spinner off --strict --disable-pip'
        ' -r "$RUNNER_TEMP/requirements.txt"'
    )


def test_an_audit_that_accepts_unhashed_packages_is_rejected() -> None:
    def unhashed(step: dict[str, Any]) -> None:
        changed = step["run"].replace(" --require-hashes", "")
        assert changed != step["run"]
        step["run"] = changed

    release = yaml.safe_load((_WORKFLOWS / "release.yml").read_text())
    unhashed(_step(release["jobs"]["build"], "Audit locked dependencies"))
    (reason,) = cw.release_invariants(release)
    assert reason.startswith("[release]") and "Audit locked dependencies" in reason
    test = yaml.safe_load((_WORKFLOWS / "test.yml").read_text())
    unhashed(_step(test["jobs"]["audit"], "pip-audit"))
    (reason,) = cw.full_bootstrap_invariants(test)
    assert reason.startswith("[ci-gate]") and "audit" in reason


def test_every_audit_tool_requirement_is_exact_and_hashed() -> None:
    text = (REPO_ROOT / _AUDIT_TOOL_LOCK).read_text().replace("\\\n", " ")
    requirements = [
        line for line in text.splitlines() if line and not line.lstrip().startswith("#")
    ]
    names = set()
    for line in requirements:
        match = re.fullmatch(
            r"([a-z0-9-]+)==([0-9][0-9.]*)((?:\s+--hash=sha256:[0-9a-f]{64})+)\s*", line
        )
        assert match, line
        names.add(match[1])
    # `pip-api`, a dependency, runs `python -m pip`.
    assert {"pip-audit", "pip-api", "pip"} <= names


# --- min-version-smoke (Consiliency/pmcp#442) ---------------------------------

_FLOOR_JOB = _JOBS["min-version-smoke"]

_PYPROJECT = """\
[project]
dependencies = ["mcp>=2.2.0,<3.0.0", "httpx>=0.27.0", "httpx2>=2.0.0",
                "aiohttp>=3.14.4", "pyjwt[crypto]>=2.15.0",
                "pydantic>=2.0", "pyyaml>=6.0"]
[project.optional-dependencies]
http = ["uvicorn>=0.23.0", "sse-starlette>=1.6.0"]
"""
_LOWEST = """\
aiohttp==3.14.4
httpx2==2.0.0
httpx==0.27.0
idna==3.22
mcp==2.2.0
pydantic==2.12.0
pyjwt==2.15.0
pyyaml==6.0.1
sse-starlette==3.0.0
uvicorn==0.31.1
"""


def _floors(
    tmp_path: Path, pyproject: str, lowest: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    pytest.importorskip("tomllib")
    run = _step(_FLOOR_JOB, "Resolve the declared floors")["run"]
    code = run.split("<<'PY'\n", 1)[1].split("\nPY", 1)[0]
    (tmp_path / "pyproject.toml").write_text(pyproject)
    (tmp_path / "lowest.txt").write_text(lowest)
    (tmp_path / "floors.txt").unlink(missing_ok=True)
    result = subprocess.run(
        [sys.executable, "-", "lowest.txt", "floors.txt"],
        input=code,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    floors = tmp_path / "floors.txt"
    return result, floors.read_text().splitlines() if floors.exists() else []


def test_every_declared_floor_is_pinned(tmp_path: Path) -> None:
    result, floors = _floors(tmp_path, _PYPROJECT, _LOWEST)
    assert result.returncode == 0, result.stderr
    # Every direct dependency, and no transitive one (idna). By line, as `comm`
    # needs it: by name, httpx would come before httpx2.
    assert floors == [
        line for line in _LOWEST.splitlines() if not line.startswith("idna")
    ]


def test_a_floor_that_cannot_be_installed_is_reported(tmp_path: Path) -> None:
    result, _ = _floors(tmp_path, _PYPROJECT, _LOWEST)
    warnings = [ln for ln in result.stdout.splitlines() if ln.startswith("::warning::")]
    assert len(warnings) == 4
    assert any("pydantic>=2.0 " in ln and "2.12.0" in ln for ln in warnings)


@pytest.mark.parametrize(
    ("pyproject", "lowest"),
    [
        # A security floor that resolves higher than it is declared.
        (_PYPROJECT, _LOWEST.replace("aiohttp==3.14.4", "aiohttp==3.14.5")),
        # ... or lower: the resolver was given something else.
        (_PYPROJECT, _LOWEST.replace("aiohttp==3.14.4", "aiohttp==3.14.3")),
        (_PYPROJECT, _LOWEST.replace("aiohttp==3.14.4\n", "")),
        # A dependency with no lower bound this job could test.
        (_PYPROJECT.replace("aiohttp>=3.14.4", "aiohttp"), _LOWEST),
        (_PYPROJECT.replace("aiohttp>=3.14.4", "aiohttp!=3.0"), _LOWEST),
        # An entry in the known-unreachable list that is no longer true.
        (_PYPROJECT.replace("pydantic>=2.0", "pydantic>=2.12"), _LOWEST),
    ],
)
def test_floor_resolution_fails_closed(
    tmp_path: Path, pyproject: str, lowest: str
) -> None:
    result, floors = _floors(tmp_path, pyproject, lowest)
    assert result.returncode != 0
    assert floors == []


def test_the_committed_security_floors_are_all_read(tmp_path: Path) -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text()
    pytest.importorskip("tomllib")
    import tomllib

    project = tomllib.loads(pyproject)["project"]
    declared = {}
    for line in project["dependencies"] + project["optional-dependencies"]["http"]:
        match = re.match(r"([a-z0-9-]+)(?:\[[a-z,]+\])?>=([0-9.]+)", line)
        assert match, line
        declared[match[1]] = match[2]
    reachable = declared | {
        line.split("==")[0]: line.split("==")[1]
        for line in _LOWEST.splitlines()
        if line.split("==")[0] in {"pydantic", "pyyaml", "sse-starlette", "uvicorn"}
    }
    lowest = "".join(f"{name}=={version}\n" for name, version in reachable.items())
    result, floors = _floors(tmp_path, pyproject, lowest)
    assert result.returncode == 0, result.stderr
    for name in ("mcp", "aiohttp", "pyjwt", "python-dotenv", "starlette", "certifi"):
        assert f"{name}=={declared[name]}" in floors
    assert floors == sorted(floors)


def test_every_floor_install_uses_the_pins_and_is_checked() -> None:
    resolve = _step(_FLOOR_JOB, "Resolve the declared floors")["run"]
    assert "--resolution lowest-direct" in resolve and "--extra http" in resolve
    installs = [
        line
        for step in _FLOOR_JOB["steps"]
        for line in str(step.get("run", "")).splitlines()
        if "uv pip install" in line
    ]
    assert len(installs) == 2
    assert all("--constraint /tmp/floors.txt" in line for line in installs)
    # The installed set is compared with the pins, not only printed.
    install = _step(_FLOOR_JOB, "Install at the floor")["run"]
    assert "comm -23 /tmp/floors.txt" in install
    # aiohttp's floor is a security boundary, so its request path runs too.
    checks = _step(_FLOOR_JOB, "SDK rejection security checks")["run"]
    assert "/tmp/floor/bin/python scripts/wheel_security_checks.py" in checks
    selected = (REPO_ROOT / "scripts" / "wheel_security_checks.py").read_text()
    assert '"tests/test_floor_http_client.py"' in selected
    assert "or test_floor_http_client" in selected


# --- the diagnostics summary (Consiliency/pmcp#434) ---------------------------


def _summary(
    tmp_path: Path, report: str | None, *, status: str = "success", disabled: str = ""
) -> str:
    safe = tmp_path / ".ci-reports" / "safe"
    safe.mkdir(parents=True)
    if report is not None:
        (safe / "timings-7-2-controller.json").write_text(report)
    summary = tmp_path / "summary.md"
    result = _bash(
        _step(_JOBS["test"], "Report diagnostic availability")["run"],
        tmp_path,
        {
            "GITHUB_STEP_SUMMARY": str(summary),
            "GITHUB_RUN_ID": "7",
            "GITHUB_RUN_ATTEMPT": "2",
            "REPORT_STATUS": status,
            "REPORTS_DISABLED": disabled or "false",
        },
    )
    assert result.returncode == 0, result.stderr
    return summary.read_text()


@pytest.mark.parametrize(
    "report", [json.dumps({"complete": False}), json.dumps({}), "[", None]
)
def test_the_summary_says_when_timing_evidence_is_incomplete(
    tmp_path: Path, report: str | None
) -> None:
    summary = _summary(tmp_path, report)
    assert "Timing evidence is incomplete" in summary
    assert "job result" in summary


def test_the_summary_says_incomplete_with_uploads_disabled(tmp_path: Path) -> None:
    summary = _summary(tmp_path, json.dumps({"complete": False}), disabled="true")
    assert "disabled by operator" in summary
    assert "Timing evidence is incomplete" in summary


def test_the_summary_adds_nothing_to_complete_or_refused_evidence(
    tmp_path: Path,
) -> None:
    complete, refused = tmp_path / "complete", tmp_path / "refused"
    assert "incomplete" not in _summary(complete, json.dumps({"complete": True}))
    summary = _summary(refused, None, status="failure")
    assert "missing or unsafe" in summary and "incomplete" not in summary


# --- the smoke job's downstream fixture (Consiliency/pmcp#406) ----------------


def test_the_probe_docstring_does_not_describe_the_removed_startup_scan() -> None:
    text = (REPO_ROOT / ".github" / "probe" / "p1_probe_server.py").read_text()
    assert "SIGKILL" not in text and "orphan" not in text


# --- one uv version everywhere ------------------------------------------------


def _uv_docs() -> dict[str, Any]:
    return {
        path.name: yaml.safe_load(path.read_text())
        for path in sorted(_WORKFLOWS.glob("*.y*ml"))
    }


_DOCKERFILE = (REPO_ROOT / "Dockerfile").read_text()


def test_every_committed_uv_pin_is_the_expected_version() -> None:
    assert cw.uv_pin_invariants(_uv_docs(), _DOCKERFILE) == []


@pytest.mark.parametrize(
    ("name", "job"),
    [
        (name, job)
        for name, doc in _uv_docs().items()
        for job, body in doc["jobs"].items()
        if any("setup-uv@" in str(s.get("uses", "")) for s in body.get("steps", []))
    ],
)
@pytest.mark.parametrize("version", [None, "latest", "0.13.1"])
def test_a_moved_or_missing_uv_version_is_rejected(
    name: str, job: str, version: str | None
) -> None:
    docs = _uv_docs()
    (step,) = [
        s
        for s in docs[name]["jobs"][job]["steps"]
        if "setup-uv@" in str(s.get("uses", ""))
    ]
    if version is None:
        step["with"].pop("version")
    else:
        step["with"]["version"] = version
    (reason,) = cw.uv_pin_invariants(docs, _DOCKERFILE)
    assert reason.startswith("[uv]") and f"{name}:{job}" in reason


@pytest.mark.parametrize(
    "dockerfile",
    [
        "FROM python\n",
        "RUN pip install uv\n",
        "RUN pip install uv==0.13.1\n",
        f"{_DOCKERFILE}RUN pip install uv==0.13.1\n",
        f"{_DOCKERFILE}RUN pip install --upgrade uv\n",
    ],
)
def test_a_moved_or_missing_dockerfile_uv_pin_is_rejected(
    dockerfile: str,
) -> None:
    (reason,) = cw.uv_pin_invariants(_uv_docs(), dockerfile)
    assert reason.startswith("[uv]") and "Dockerfile" in reason
