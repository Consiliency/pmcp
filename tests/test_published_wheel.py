"""A published-wheel observation never accepts an ambiguous or foreign archive."""

from __future__ import annotations

from collections.abc import Callable
from email.message import Message
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import urllib.request
from urllib.response import addinfourl

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "check_published_wheel", ROOT / "scripts/check_published_wheel.py"
)
assert spec and spec.loader
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

METADATA = "https://pypi.org/pypi/pmcp/json"
WHEEL_URL = "https://files.pythonhosted.org/packages/archive.whl"
WHEEL = b"wheel bytes"
Response = tuple[int, dict[str, str], bytes]


class Web:
    """Canned responses behind urllib's real redirect logic; no socket is opened."""

    def __init__(self) -> None:
        self.responses: dict[str, Response] = {}
        self.requested: list[str] = []
        self.reported_url: str | None = None

    def redirect(self, url: str, target: str) -> None:
        self.responses[url] = (302, {"Location": target}, b"")

    def open(self, request: urllib.request.Request) -> addinfourl:
        url = request.full_url
        self.requested.append(url)
        # A URL the checker should have refused is answered, not failed, so that
        # only the checker's own refusal can make a negative test pass.
        code, headers, body = self.responses.get(url, (200, {}, b"foreign"))
        message = Message()
        for name, value in headers.items():
            message[name] = value
        response = addinfourl(io.BytesIO(body), message, self.reported_url or url, code)
        response.msg = "canned"  # type: ignore[attr-defined]
        return response


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Web:
    fake = Web()

    class Transport(urllib.request.BaseHandler):
        def https_open(self, request: urllib.request.Request) -> addinfourl:
            return fake.open(request)

        http_open = ftp_open = https_open

    for name in ("HTTPSHandler", "HTTPHandler", "FTPHandler"):
        monkeypatch.setattr(urllib.request, name, Transport)
    # urlopen() caches an opener; drop it so that it cannot reach a real socket.
    monkeypatch.setattr(urllib.request, "_opener", None)
    return fake


@pytest.mark.parametrize(
    "mutation",
    [
        "none",
        "foreign-host",
        "http",
        "missing-digest",
        "duplicate",
        "yanked",
        "wrong-filename",
    ],
)
def test_index_binding(
    web: Web, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    wheel = {
        "filename": "pmcp-3.0.0-py3-none-any.whl",
        "packagetype": "bdist_wheel",
        "url": "https://files.pythonhosted.org/packages/archive.whl",
        "digests": {"sha256": "a" * 64},
    }
    doc = {"info": {"version": "3.0.0"}, "urls": [wheel]}
    if mutation == "foreign-host":
        wheel["url"] = "https://example.org/archive.whl"
    elif mutation == "http":
        wheel["url"] = "http://files.pythonhosted.org/archive.whl"
    elif mutation == "missing-digest":
        wheel["digests"]["sha256"] = "invalid"
    elif mutation == "duplicate":
        doc["urls"].append(dict(wheel))
    elif mutation == "yanked":
        wheel["yanked"] = True
    elif mutation == "wrong-filename":
        wheel["filename"] = "extra.whl"
    web.responses[METADATA] = (200, {}, json.dumps(doc).encode())
    if mutation == "none":
        monkeypatch.setenv(
            "UV_INDEX_URL", "https://private-index-canary.invalid/simple"
        )
        selected = checker.current_wheel()
        assert selected["sha256"] == "a" * 64
        assert selected["wheel_metadata_url"] == "https://pypi.org/pypi/pmcp/json"
        assert "index" not in selected
        assert "private-index-canary" not in json.dumps(selected)
    else:
        with pytest.raises(ValueError):
            checker.current_wheel()


ORIGINS = [(METADATA, "pypi.org"), (WHEEL_URL, "files.pythonhosted.org")]
# Each case is one deviation from the expected origin, and the refusal it earns.
DEVIATIONS = [
    pytest.param("http://{host}/x", "scheme", id="scheme"),
    pytest.param("https://{host}:8443/x", "port", id="port"),
    pytest.param("https://user@{host}/x", "userinfo", id="userinfo"),
    pytest.param("https://@{host}/x", "userinfo", id="empty-userinfo"),
    pytest.param("https://example.org/x", "host", id="host"),
    pytest.param("https://{host}.example.org/x", "host", id="host-suffix"),
    pytest.param("https://{host}\t/x", "characters", id="control-character"),
]


@pytest.mark.parametrize("template, reason", DEVIATIONS)
@pytest.mark.parametrize("host", [host for _, host in ORIGINS])
def test_unexpected_origin_is_refused_before_any_request(
    web: Web, host: str, template: str, reason: str
) -> None:
    with pytest.raises(ValueError, match=f"unexpected URL {reason}"):
        checker.fetch(template.format(host=host), host, limit=100, timeout=1)
    assert web.requested == []


@pytest.mark.parametrize(
    "url, reason",
    [
        ("https://files.pythonhosted.org:8443/packages/archive.whl", "port"),
        ("https://@files.pythonhosted.org/packages/archive.whl", "userinfo"),
    ],
)
def test_metadata_naming_an_unexpected_wheel_origin_is_refused(
    web: Web, url: str, reason: str
) -> None:
    serve_release(web, url=url)
    with pytest.raises(ValueError, match=f"unexpected URL {reason}"):
        checker.current_wheel()


def test_redirected_metadata_is_refused(web: Web) -> None:
    """The mirror's answer is valid, so only the origin check refuses it."""
    serve_release(web)
    mirror = "https://example.org/pypi/pmcp/json"
    web.responses[mirror] = web.responses[METADATA]
    web.redirect(METADATA, mirror)
    with pytest.raises(ValueError, match="unexpected URL host"):
        checker.current_wheel()
    assert web.requested == [METADATA]


@pytest.mark.parametrize(
    "template, reason",
    # urllib percent-encodes a Location, so a control character cannot arrive raw.
    [case for case in DEVIATIONS if case.id != "control-character"],
)
@pytest.mark.parametrize("start, host", ORIGINS)
def test_every_redirect_hop_must_keep_the_origin(
    web: Web, start: str, host: str, template: str, reason: str
) -> None:
    """The bad hop is in the middle: checking only the final URL would miss it."""
    bad = template.format(host=host)
    web.redirect(start, f"https://{host}/second")
    web.redirect(f"https://{host}/second", bad)
    web.redirect(bad, f"https://{host}/final")
    with pytest.raises(ValueError, match=f"unexpected URL {reason}"):
        checker.fetch(start, host, limit=100, timeout=1)
    assert web.requested == [start, f"https://{host}/second"]


@pytest.mark.parametrize("start, host", ORIGINS)
def test_redirect_within_the_origin_is_followed(
    web: Web, start: str, host: str
) -> None:
    web.redirect(start, "/second")
    web.redirect(f"https://{host}/second", f"https://{host}:443/final")
    web.responses[f"https://{host}:443/final"] = (200, {}, b"body")
    assert checker.fetch(start, host, limit=4, timeout=1) == b"body"
    with pytest.raises(ValueError, match="exceeds limit"):
        checker.fetch(start, host, limit=3, timeout=1)


def test_final_reported_url_is_checked(web: Web) -> None:
    web.reported_url = "https://example.org/x"
    with pytest.raises(ValueError, match="unexpected URL host"):
        checker.fetch(METADATA, "pypi.org", limit=100, timeout=1)


def serve_release(web: Web, *, url: str = WHEEL_URL, body: bytes = WHEEL) -> None:
    wheel = {
        "filename": "pmcp-3.0.0-py3-none-any.whl",
        "packagetype": "bdist_wheel",
        "url": url,
        "digests": {"sha256": hashlib.sha256(WHEEL).hexdigest()},
    }
    doc = {"info": {"version": "3.0.0"}, "urls": [wheel]}
    web.responses[METADATA] = (200, {}, json.dumps(doc).encode())
    web.responses[url] = (200, {}, body)


DEPENDENCIES = [{"name": "mcp", "version": "2.2.0"}]


class Lane:
    """main() with every subprocess mocked, recording what a reader could see."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.report = tmp_path / "out/report.json"
        self.output = tmp_path / "github-output"
        self.output.touch()
        # (step, environment, report on disk, GITHUB_OUTPUT) at each subprocess.
        self.steps: list[tuple[str, dict[str, str], dict[str, Any], str]] = []
        # (report written, GITHUB_OUTPUT at that moment).
        self.writes: list[tuple[dict[str, Any], str]] = []
        self.fail_at: str | None = None
        self.on_step: Callable[[str, dict[str, str]], None] = lambda step, env: None
        write_text = Path.write_text

        def recording_write(path: Path, data: str, *args: Any, **kwargs: Any) -> int:
            if path == self.report:
                self.writes.append((json.loads(data), self.output.read_text()))
            return write_text(path, data, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", recording_write)
        monkeypatch.setattr(subprocess, "run", self._run)
        monkeypatch.setattr(subprocess, "check_output", self._check_output)
        monkeypatch.setattr(
            sys, "argv", ["check_published_wheel.py", "--report", str(self.report)]
        )
        for name, value in {
            "GITHUB_SHA": "b" * 40,
            "GITHUB_RUN_ID": "1",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_OUTPUT": str(self.output),
        }.items():
            monkeypatch.setenv(name, value)

    def _run(self, command: list[str], *, env: dict[str, str], **_: Any) -> None:
        step = next(
            (word for word in command if word in {"venv", "install", "list"}),
            "probe" if "-I" in command else command[-1],
        )
        self.steps.append(
            (step, env, json.loads(self.report.read_text()), self.output.read_text())
        )
        self.on_step(step, env)
        if step == self.fail_at:
            raise subprocess.CalledProcessError(1, step)

    def _check_output(self, command: list[str], **kwargs: Any) -> str:
        self._run(command, **kwargs)
        return json.dumps(DEPENDENCIES)

    def read(self) -> dict[str, Any]:
        return json.loads(self.report.read_text())

    def names(self) -> list[str]:
        return [step[0] for step in self.steps]


@pytest.fixture
def lane(web: Web, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lane:
    serve_release(web)
    return Lane(tmp_path, monkeypatch)


ALL_STEPS = ["venv", "install", "list", "--version", "--help", "probe"]
INSTALLED_STEPS = {"--version", "--help", "probe"}
SCRATCH_HOME_STEPS = INSTALLED_STEPS | {"list"}


def test_report_is_ready_after_its_first_write_and_successful_last(lane: Lane) -> None:
    assert checker.main() == 0
    assert lane.names() == ALL_STEPS
    first, *_, last = lane.writes
    assert first[0]["status"] == "failed" and first[1] == ""
    assert last[0]["status"] == "success"
    # Every subprocess, the last included, ran while the report still said failed.
    assert {report["status"] for _, _, report, _ in lane.steps} == {"failed"}
    assert {output for *_, output in lane.steps} == {"report_ready=true\n"}
    assert [report["status"] for report, _ in lane.writes].count("success") == 1


def test_unwritable_report_is_never_announced(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any, **__: Any) -> int:
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", refuse)
    with pytest.raises(OSError, match="disk full"):
        checker.main()
    assert lane.output.read_text() == "" and lane.steps == []


@pytest.mark.parametrize("fail_at", ALL_STEPS)
def test_failure_replaces_a_stale_report_and_keeps_dependencies(
    lane: Lane, fail_at: str
) -> None:
    lane.report.parent.mkdir()
    lane.report.write_text('{"status": "success", "stale": true}')
    lane.fail_at = fail_at
    with pytest.raises(subprocess.CalledProcessError):
        checker.main()
    assert lane.names()[-1] == fail_at
    report = lane.read()
    assert report["status"] == "failed" and "stale" not in report
    assert report.get("dependencies") == (
        DEPENDENCIES if fail_at in INSTALLED_STEPS else None
    )


def test_stale_report_does_not_survive_a_metadata_failure(lane: Lane, web: Web) -> None:
    lane.report.parent.mkdir()
    lane.report.write_text('{"status": "success"}')
    web.responses[METADATA] = (200, {}, b"not json")
    with pytest.raises(ValueError):
        checker.main()
    assert not lane.report.exists()
    assert lane.output.read_text() == "" and lane.steps == []


def test_wheel_digest_mismatch_is_refused_before_install(lane: Lane, web: Web) -> None:
    serve_release(web, body=b"other bytes")
    with pytest.raises(ValueError, match="identity mismatch"):
        checker.main()
    assert lane.steps == [] and lane.read()["status"] == "failed"


def test_redirected_wheel_is_refused_before_install(lane: Lane, web: Web) -> None:
    web.redirect(WHEEL_URL, "http://files.pythonhosted.org/packages/archive.whl")
    with pytest.raises(ValueError, match="unexpected URL scheme"):
        checker.main()
    assert lane.steps == [] and lane.read()["status"] == "failed"


def test_installed_cli_cannot_see_the_operator_home(
    lane: Lane, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    operator = tmp_path / "operator"
    homes = {
        "HOME": operator,
        "USERPROFILE": operator,
        "XDG_CONFIG_HOME": operator / ".config",
        "XDG_DATA_HOME": operator / ".local/share",
        "XDG_STATE_HOME": operator / ".local/state",
        "XDG_CACHE_HOME": operator / ".cache",
    }
    for name, path in homes.items():
        path.mkdir(parents=True, exist_ok=True)
        (path / "canary").write_text("operator")
        monkeypatch.setenv(name, str(path))
    checked = []

    def look(step: str, env: dict[str, str]) -> None:
        if step not in SCRATCH_HOME_STEPS:
            # uv keeps the runner's home: resolution follows its configuration.
            assert env["HOME"] == str(operator)
            return
        for name in homes:
            path = Path(env[name])
            assert path.is_dir(), name
            assert not path.is_relative_to(operator), name
            assert not (path / "canary").exists(), name
        checked.append(step)

    lane.on_step = look
    assert checker.main() == 0
    assert set(checked) == SCRATCH_HOME_STEPS


def test_operator_configuration_is_stripped_from_every_child(
    lane: Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    stripped = [
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONOPTIMIZE",
        "PYTEST_ADDOPTS",
        "VIRTUAL_ENV",
        "npm_config_cache",
        "npm_config_store_dir",
        "pnpm_config_store_dir",
        "PMCP_CONFIG",
        "PMCP_POLICY",
        "PMCP_MANIFEST_PATH",
        "PMCP_CWD",
        "PMCP_HOME",
        "PMCP_AUTH_TOKEN",
        "CONTEXT7_API_KEY",
        "PLAYWRIGHT_BROWSERS_PATH",
    ]
    for name in stripped:
        monkeypatch.setenv(name, "operator")
    monkeypatch.setenv("UV_INDEX_URL", "https://private-index-canary.invalid/simple")
    assert checker.main() == 0
    assert lane.names() == ALL_STEPS
    for step, env, *_ in lane.steps:
        assert not set(stripped) & set(env), step
        # uv may use a private index; only the report must not mention it.
        assert env["UV_INDEX_URL"].startswith("https://private-index-canary")
        assert env["PATH"] == os.environ["PATH"]
    assert "private-index-canary" not in lane.report.read_text()


def test_report_schema_matches_its_document(lane: Lane) -> None:
    assert checker.main() == 0
    report = lane.read()
    assert report["schema"] == 2
    document = (ROOT / ".consiliency/evidence/published-compatibility.md").read_text()
    section = document.split("## Report schema 2\n", 1)[1].split("\n## ", 1)[0]
    documented = {
        line.split("`")[1] for line in section.splitlines() if line.startswith("| `")
    }
    assert documented == set(report)


def test_checkout_keeps_no_credentials_and_no_secret_is_mapped() -> None:
    text = (ROOT / ".github/workflows/published-wheel.yml").read_text()
    steps = yaml.safe_load(text)["jobs"]["published-wheel"]["steps"]
    checkouts = [s for s in steps if s.get("uses", "").startswith("actions/checkout@")]
    assert len(checkouts) == 1
    assert checkouts[0]["with"]["persist-credentials"] is False
    assert "secrets" not in text and "github.token" not in text


def test_schedule_is_read_only_and_distinct_from_main_source() -> None:
    doc = yaml.safe_load((ROOT / ".github/workflows/published-wheel.yml").read_text())
    assert set(doc.get("on", doc.get(True))) == {"schedule", "workflow_dispatch"}
    assert doc["permissions"] == {"contents": "read"}
    assert doc["jobs"]["published-wheel"]["timeout-minutes"] == 10
    assert all(
        "packages" not in job.get("permissions", {}) for job in doc["jobs"].values()
    )


def test_failed_probe_retains_only_ready_safe_report() -> None:
    doc = yaml.safe_load((ROOT / ".github/workflows/published-wheel.yml").read_text())
    steps = doc["jobs"]["published-wheel"]["steps"]
    probe = next(s for s in steps if s.get("id") == "published")
    upload = next(
        s for s in steps if s.get("name") == "Retain public compatibility identity"
    )
    assert (
        upload["if"]
        == "${{ always() && steps.published.outputs.report_ready == 'true' && vars.PMCP_CI_DISABLE_REPORTS == '' }}"
    )
    assert steps.index(probe) < steps.index(upload)
    assert upload["with"] == {
        "name": "published-wheel-${{ github.run_id }}-${{ github.run_attempt }}",
        "path": "${{ runner.temp }}/published-wheel/report.json",
        "retention-days": 14,
        "if-no-files-found": "error",
    }
    assert (
        "continue-on-error" not in probe
        and "continue-on-error" not in doc["jobs"]["published-wheel"]
    )
    node = next(s for s in steps if s.get("name") == "Verify Node and npm environment")
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    assert node["run"] == next(
        s["run"]
        for s in release["jobs"]["build"]["steps"]
        if s.get("name") == "Verify Node and npm environment"
    )
    assert steps.index(node) < steps.index(probe)
