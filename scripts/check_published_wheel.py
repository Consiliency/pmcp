"""Observe a current PyPI wheel separately from the newest main-source probe.

The report's schema is documented in .consiliency/evidence/published-compatibility.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request

METADATA_HOST = "pypi.org"
METADATA_URL = f"https://{METADATA_HOST}/pypi/pmcp/json"
ARCHIVE_HOST = "files.pythonhosted.org"

# Raise this whenever a report key is added, removed, renamed or redefined, and
# update .consiliency/evidence/published-compatibility.md with it.
REPORT_SCHEMA = 2

# Removed from every child: names that redirect Python, pytest, npm or pnpm
# (the same eight as release_artifacts.py), and operator configuration of pmcp
# and of the servers it starts.
STRIPPED_NAMES = frozenset(
    {
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONOPTIMIZE",
        "PYTEST_ADDOPTS",
        "VIRTUAL_ENV",
        "npm_config_cache",
        "npm_config_store_dir",
        "pnpm_config_store_dir",
    }
)
STRIPPED_PREFIXES = ("PMCP_", "CONTEXT7_", "PLAYWRIGHT_")


def require_origin(url: str, host: str) -> None:
    """Refuse any URL that is not https on exactly this host and default port."""
    if not re.fullmatch(r"[!-~]+", url):
        # urlsplit drops tabs and newlines that urllib would still connect with.
        raise ValueError("unexpected URL characters")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise ValueError("unexpected URL scheme")
    if "@" in parts.netloc:
        raise ValueError("unexpected URL userinfo")
    name, _, port = parts.netloc.partition(":")
    if name != host:
        raise ValueError("unexpected URL host")
    if port not in {"", "443"}:
        raise ValueError("unexpected URL port")


class SameOriginRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only within the expected origin, checked at every hop."""

    def __init__(self, host: str) -> None:
        self.host = host

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        require_origin(newurl, self.host)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, host: str, *, limit: int, timeout: int) -> bytes:
    require_origin(url, host)
    opener = urllib.request.build_opener(SameOriginRedirects(host))
    with opener.open(url, timeout=timeout) as response:
        require_origin(response.geturl(), host)
        data: bytes = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("response exceeds limit")
    return data


def child_env() -> dict[str, str]:
    """The inherited environment without tool redirection or pmcp configuration.

    uv creates the venv and installs with this and keeps the runner's HOME,
    because dependency resolution deliberately follows the runner's uv
    configuration.
    """
    return {
        k: v
        for k, v in os.environ.items()
        if k not in STRIPPED_NAMES and not k.startswith(STRIPPED_PREFIXES)
    }


def isolated_env(home: Path) -> dict[str, str]:
    """child_env() re-homed to scratch, for every step after the install.

    The CLI loads the HOME credential store before it handles --version, and
    listing the packages starts the venv's Python, which runs any .pth file.
    """
    dirs = {
        "HOME": home,
        "USERPROFILE": home,
        "XDG_CONFIG_HOME": home / ".config",
        "XDG_DATA_HOME": home / ".local/share",
        "XDG_STATE_HOME": home / ".local/state",
        "XDG_CACHE_HOME": home / ".cache",
    }
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    return {**child_env(), **{k: str(v) for k, v in dirs.items()}}


def current_wheel() -> dict[str, str]:
    index = json.loads(
        fetch(METADATA_URL, METADATA_HOST, limit=5 * 1024 * 1024, timeout=20)
    )
    version = index["info"]["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[a-z]+[0-9]+)?", version):
        raise ValueError("unsupported release version")
    filename = f"pmcp-{version}-py3-none-any.whl"
    wheels = [
        x
        for x in index["urls"]
        if x["filename"] == filename
        and x["packagetype"] == "bdist_wheel"
        and not x.get("yanked")
    ]
    if len(wheels) != 1:
        raise ValueError("ambiguous published wheel")
    wheel = wheels[0]
    require_origin(wheel["url"], ARCHIVE_HOST)
    sha = wheel["digests"]["sha256"]
    if not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("invalid archive digest")
    return {
        "version": version,
        "filename": filename,
        "sha256": sha,
        "url": wheel["url"],
        "wheel_metadata_url": METADATA_URL,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    # A run that never learns the wheel's identity must not leave an older report.
    args.report.unlink(missing_ok=True)
    wheel = current_wheel()
    report: dict[str, object] = {k: v for k, v in wheel.items() if k != "url"}
    report.update(
        schema=REPORT_SCHEMA,
        status="failed",
        source_sha=os.environ["GITHUB_SHA"],
        run_id=os.environ["GITHUB_RUN_ID"],
        attempt=os.environ["GITHUB_RUN_ATTEMPT"],
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, sort_keys=True) + "\n")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write("report_ready=true\n")
    with tempfile.TemporaryDirectory(prefix="pmcp-published-") as scratch:
        root = Path(scratch)
        archive = root / wheel["filename"]
        data = fetch(wheel["url"], ARCHIVE_HOST, limit=100 * 1024 * 1024, timeout=30)
        if hashlib.sha256(data).hexdigest() != wheel["sha256"]:
            raise ValueError("published wheel identity mismatch")
        archive.write_bytes(data)
        work, venv = root / "work", root / "venv"
        work.mkdir()
        for script in ("release_installed.py", "p1_probe_server.py"):
            shutil.copy2(source / ".github/probe" / script, work / script)

        uv_env, pmcp_env = child_env(), isolated_env(root / "home")

        def run(command: list[str], env: dict[str, str]) -> None:
            subprocess.run(command, cwd=work, env=env, check=True, timeout=300)

        run(["uv", "venv", "--python", "3.12", str(venv)], uv_env)
        python = venv / "bin/python"
        run(
            [
                "uv",
                "--no-cache",
                "pip",
                "install",
                "--python",
                str(python),
                str(archive) + "[http]",
            ],
            uv_env,
        )
        report["dependencies"] = json.loads(
            subprocess.check_output(
                ["uv", "pip", "list", "--python", str(python), "--format", "json"],
                cwd=work,
                env=pmcp_env,
                text=True,
                timeout=30,
            )
        )
        args.report.write_text(json.dumps(report, sort_keys=True) + "\n")
        run([str(venv / "bin/pmcp"), "--version"], pmcp_env)
        run([str(venv / "bin/pmcp"), "--help"], pmcp_env)
        run(
            [
                str(python),
                "-I",
                "-B",
                str(work / "release_installed.py"),
                wheel["version"],
            ],
            pmcp_env,
        )
    report["status"] = "success"
    args.report.write_text(json.dumps(report, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
