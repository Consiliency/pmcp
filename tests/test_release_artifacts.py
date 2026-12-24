"""The publishable filename set is exact; extra or substituted files fail."""

import importlib.util
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "release_artifacts", ROOT / "scripts/release_artifacts.py"
)
assert spec and spec.loader
artifacts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(artifacts)
verify_spec = importlib.util.spec_from_file_location(
    "verify_release_bundle", ROOT / "scripts/verify_release_bundle.py"
)
assert verify_spec and verify_spec.loader
verifier = importlib.util.module_from_spec(verify_spec)
verify_spec.loader.exec_module(verifier)


@pytest.mark.parametrize(
    "mutation",
    ["extra-wheel", "missing-sdist", "symlink", "directory", "manifest-in-dist"],
)
def test_unexpected_archive_sets_fail(tmp_path: Path, mutation: str) -> None:
    wheel = tmp_path / "pmcp-3.0.0-py3-none-any.whl"
    sdist = tmp_path / "pmcp-3.0.0.tar.gz"
    wheel.write_bytes(b"wheel")
    sdist.write_bytes(b"sdist")
    assert len(artifacts.archives(tmp_path, "3.0.0")) == 2
    if mutation == "extra-wheel":
        (tmp_path / "extra.whl").write_bytes(b"extra")
    elif mutation == "missing-sdist":
        sdist.unlink()
    elif mutation == "symlink":
        wheel.unlink()
        wheel.symlink_to(sdist)
    elif mutation == "directory":
        wheel.unlink()
        wheel.mkdir()
    else:
        (tmp_path / "manifest.json").write_text("{}")
    with pytest.raises(ValueError):
        artifacts.archives(tmp_path, "3.0.0")


@pytest.mark.parametrize(
    "mutation",
    [
        "none",
        "altered-hash",
        "extra-wheel",
        "wrong-run",
        "wrong-attempt",
        "rehearsal",
        "wrong-sha",
        "missing-sdist",
    ],
)
def test_identity_and_archive_substitutions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str
) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("pmcp-3.0.0-py3-none-any.whl", "pmcp-3.0.0.tar.gz"):
        (dist / name).write_bytes(b"exact-tested-bytes")
    manifest = {
        "schema": 1,
        "purpose": "release",
        "version": "3.0.0",
        "tag": "v3.0.0",
        "sha": "a" * 40,
        "run_id": "123",
        "attempt": "1",
        "archives": {
            p.name: {
                "bytes": p.stat().st_size,
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            }
            for p in dist.iterdir()
        },
    }
    for key, value in {
        "GITHUB_SHA": "a" * 40,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REF_NAME": "v3.0.0",
    }.items():
        monkeypatch.setenv(key, value)
    if mutation == "altered-hash":
        (dist / "pmcp-3.0.0.tar.gz").write_bytes(b"different-bytes")
    elif mutation == "extra-wheel":
        (dist / "extra.whl").write_bytes(b"extra")
    elif mutation == "wrong-run":
        manifest["run_id"] = "124"
    elif mutation == "wrong-attempt":
        manifest["attempt"] = "2"
    elif mutation == "rehearsal":
        manifest["purpose"] = "rehearsal"
    elif mutation == "wrong-sha":
        manifest["sha"] = "b" * 40
    elif mutation == "missing-sdist":
        (dist / "pmcp-3.0.0.tar.gz").unlink()
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    if mutation == "none":
        assert verifier.verify(tmp_path)["sha"] == "a" * 40
    else:
        with pytest.raises(ValueError):
            verifier.verify(tmp_path)


@pytest.mark.parametrize("tracked_change", [False, True])
def test_export_uses_only_committed_tree(tmp_path: Path, tracked_change: bool) -> None:
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    (repo / "tracked").write_text("committed")
    subprocess.run(["git", "add", "tracked"], cwd=repo, check=True)
    # Local synthetic fixture only; never pushed or used as an implementation identity.
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-m",
            "fixture",
        ],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "coverage.xml").write_text("private generated runner path")
    if tracked_change:
        (repo / "tracked").write_text("modified")
        with pytest.raises(subprocess.CalledProcessError):
            artifacts.export_committed_source(repo, "HEAD", tmp_path / "exported")
    else:
        artifacts.export_committed_source(repo, "HEAD", tmp_path / "exported")
        assert sorted(p.name for p in (tmp_path / "exported").iterdir()) == ["tracked"]
        assert (tmp_path / "exported/tracked").read_text() == "committed"


WHEEL, SDIST = "pmcp-3.0.0-py3-none-any.whl", "pmcp-3.0.0.tar.gz"
RUNBOOK = ROOT / "docs/partial-release-recovery.md"


def released_bundle(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, sha: str = "a" * 40
) -> tuple[Path, Path]:
    """A verified bundle from attempt 1, and an equal copy already released."""
    bundle, released = root / "bundle", root / "released"
    files = {WHEEL: b"tested wheel", SDIST: b"tested sdist"}
    for directory in (bundle / "dist", released):
        directory.mkdir(parents=True)
        for name, data in files.items():
            (directory / name).write_bytes(data)
    (bundle / "manifest.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "purpose": "release",
                "version": "3.0.0",
                "tag": "v3.0.0",
                "sha": sha,
                "run_id": "123",
                "attempt": "1",
                "archives": {
                    name: {
                        "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                    for name, data in files.items()
                },
            }
        )
    )
    for key, value in {
        "GITHUB_SHA": sha,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REF_TYPE": "tag",
        "GITHUB_REF_NAME": "v3.0.0",
    }.items():
        monkeypatch.setenv(key, value)
    return bundle, released


def contents(directory: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in directory.iterdir()}


@pytest.mark.parametrize(
    ("changes", "refusal"),
    [
        pytest.param({}, None, id="complete"),
        pytest.param({SDIST: None}, "unexpected archive set", id="missing-sdist"),
        pytest.param({WHEEL: None}, "unexpected archive set", id="missing-wheel"),
        pytest.param(
            {WHEEL: None, SDIST: None}, "unexpected archive set", id="no-assets"
        ),
        pytest.param({"notes.txt": b"x"}, "unexpected archive set", id="extra-asset"),
        pytest.param(
            {WHEEL: b"edited wheel"}, "archive hash mismatch", id="same-size-bytes"
        ),
        pytest.param(
            {SDIST: b"a rebuilt sdist"}, "archive size/type mismatch", id="other-size"
        ),
    ],
)
def test_existing_release_assets_are_compared_and_never_changed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, bytes | None],
    refusal: str | None,
) -> None:
    bundle, released = released_bundle(tmp_path, monkeypatch)
    for name, data in changes.items():
        if data is None:
            (released / name).unlink()
        else:
            (released / name).write_bytes(data)
    before = contents(released)
    # The bundle itself is good, so a refusal can only be about the release.
    verifier.verify(bundle)
    if refusal is None:
        assert verifier.verify(bundle, released_dir=released)["version"] == "3.0.0"
    else:
        with pytest.raises(ValueError, match=f"^{refusal}$"):
            verifier.verify(bundle, released_dir=released)
        assert f"`{refusal}`" in RUNBOOK.read_text()
    assert contents(released) == before


@pytest.mark.parametrize("public", ["nothing", "partial", "complete"])
def test_old_attempt_bundle_is_refused_whatever_is_already_public(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, public: str
) -> None:
    """Re-running failed jobs hands attempt 1's bundle to attempt 2."""
    bundle, released = released_bundle(tmp_path, monkeypatch)
    if public == "partial":
        (released / SDIST).unlink()
    released_dir = None if public == "nothing" else released
    verifier.verify(bundle)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")
    # The identity refusal comes first, so it says nothing about the assets.
    with pytest.raises(ValueError, match="^release identity mismatch$"):
        verifier.verify(bundle, released_dir=released_dir)
    assert "`release identity mismatch`" in RUNBOOK.read_text()


@pytest.mark.parametrize("state", ["annotated", "lightweight", "moved", "deleted"])
def test_current_remote_tag_must_still_name_the_released_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    # Local repositories only: "origin" is a directory, and nothing is pushed.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-git-config"))
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Fixture")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "fixture@example.invalid")
    origin, checkout = tmp_path / "origin", tmp_path / "checkout"

    def git(repo: Path, *args: str) -> str:
        return subprocess.check_output(
            ["git", "-C", str(repo), *args], text=True, stderr=subprocess.STDOUT
        ).strip()

    for repo in (origin, checkout):
        repo.mkdir()
        git(repo, "init")
    git(checkout, "remote", "add", "origin", str(origin))
    git(origin, "commit", "--allow-empty", "-m", "released")
    released_sha = git(origin, "rev-parse", "HEAD")
    if state == "lightweight":
        git(origin, "tag", "v3.0.0")
    else:
        git(origin, "tag", "-a", "v3.0.0", "-m", "v3.0.0")
    if state == "moved":
        git(origin, "commit", "--allow-empty", "-m", "later")
        git(origin, "tag", "-f", "-a", "v3.0.0", "-m", "v3.0.0")
    elif state == "deleted":
        git(origin, "tag", "-d", "v3.0.0")

    bundle, released = released_bundle(tmp_path, monkeypatch, sha=released_sha)
    monkeypatch.chdir(checkout)
    monkeypatch.setattr(
        "sys.argv", ["verify", str(bundle), "--released-dir", str(released)]
    )
    if state == "moved":
        refusal = "remote release tag moved or disappeared"
        with pytest.raises(ValueError, match=f"^{refusal}$"):
            verifier.main()
        assert f"`{refusal}`" in RUNBOOK.read_text()
    elif state == "deleted":
        # `git ls-remote --exit-code` fails first, so the message above, which
        # also says "disappeared", is not the one an operator sees.
        with pytest.raises(subprocess.CalledProcessError) as caught:
            verifier.main()
        assert caught.value.returncode == 2
    else:
        assert verifier.main() == 0
