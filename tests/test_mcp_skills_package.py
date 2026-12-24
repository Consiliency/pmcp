"""S0a: the packaged first-party Skills content and its exact-byte verifier.

``specs/mcp-skills.md`` (ratified, receipt SHA-256 ``fa297093...d995f``) and
``plans/phase-plan-v14-SKILLS.md`` SL-0. Everything here enters the package
reader (``pmcp.skills.upstream``): the distributed manifest, the startup
pin/version check, the static manifest validation before publication and the
bounded, screened, exact-byte read of each member.

``test_installed_manifest_bytes`` reads the package through the installed
package reader, so ``scripts/wheel_security_checks.py`` runs it against the
built wheel in install-smoke and min-version-smoke: a member missing from the
wheel fails there even when the checkout still has it.

Limits run at injected lower bounds in the ordinary selection; the
production-limit boundary and one-over cases are marked ``slow`` (Skills-heavy).
"""

from __future__ import annotations

import asyncio

import base64
import hashlib
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from pmcp import secret_registry
from pmcp.skills import upstream
from pmcp.skills.upstream import (
    DEFAULT_LIMITS,
    SkillsLimits,
    SkillsRefusal,
    UnsafeYaml,
    classify_skill_uri,
    first_reason,
    json_equal,
    load_package,
    load_yaml_core12,
    map_r8_refusal,
    refusal_error,
    split_frontmatter,
    verify_file,
)

#: Synthetic only: nothing here is, or is shaped like, a real credential.
SECRET = "registered-synthetic-skills-0001"

ENTRY_FM = {"name": "demo", "description": "A demo skill naming gateway.health."}
ENTRY_TEXT = (
    "---\nname: demo\ndescription: A demo skill naming gateway.health.\n---\n\n"
    "Call `gateway.health`.\r\nKeep  this  spacing — and Unicode ✓.\n"
)


# --- fixture package builder (also used by tests/test_mcp_skills_upstream.py) --


def skill_entry(
    root: Path,
    path: str,
    files: dict[str, bytes],
    *,
    frontmatter: dict[str, Any] | None = None,
    discoverable: bool = True,
    rows: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write ``files`` under ``root/path`` and return the manifest entry whose
    records describe them exactly (``rows`` overrides a record's fields)."""
    resources = []
    for relative, data in files.items():
        target = root / path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        row = {
            "uri": f"skill://pmcp/{path}/{relative}",
            "size": len(data),
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "mimeType": "text/markdown" if relative.endswith(".md") else "text/plain",
            "representation": "text",
        }
        row.update((rows or {}).get(relative, {}))
        resources.append(row)
    name = path.rsplit("/", 1)[-1]
    return {
        "uri": f"skill://pmcp/{path}/SKILL.md",
        "discoverable": discoverable,
        "frontmatter": frontmatter
        if frontmatter is not None
        else {"name": name, "description": f"The {name} skill."},
        "resources": resources,
    }


def write_manifest(
    root: Path, entries: list[Any], *, version: str | None = None, extra: Any = None
) -> str:
    """Write the manifest; return its pin."""
    manifest: dict[str, Any] = {
        "schema": upstream.MANIFEST_SCHEMA,
        "distribution": "pmcp",
        "version": version if version is not None else upstream.installed_version(),
        "skills": entries,
    }
    if extra:
        manifest.update(extra)
    root.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    (root / upstream.MANIFEST_NAME).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def entry_text(name: str, description: str | None = None) -> bytes:
    description = description or f"The {name} skill."
    return f"---\nname: {name}\ndescription: {description}\n---\n\nBody of {name}.\n".encode()


def demo_package(root: Path, **kwargs: Any) -> str:
    entry = skill_entry(
        root,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode("utf-8"), "notes/a.md": b"supporting\n"},
        frontmatter=dict(ENTRY_FM),
        **kwargs,
    )
    return write_manifest(root, [entry])


def _load(root: Path, pin: str, limits: SkillsLimits = DEFAULT_LIMITS) -> Any:
    return load_package(
        root, pin=pin, version=upstream.installed_version(), limits=limits
    )


async def _verify(root: Path, pin: str, uri: str, **limits: Any) -> Any:
    bounds = SkillsLimits(**limits) if limits else DEFAULT_LIMITS
    package = _load(root, pin, bounds)
    assert package.state == "ready"
    entry = package.entries[package.owners[uri]]
    return await verify_file(root, entry, entry.files[uri], bounds)


async def _refused(root: Path, pin: str, uri: str, **limits: Any) -> str:
    with pytest.raises(SkillsRefusal) as caught:
        await _verify(root, pin, uri, **limits)
    return caught.value.reason


@pytest.fixture
def registered_secret() -> Any:
    secret_registry.register_secret_value(SECRET)
    yield SECRET
    secret_registry.reset_registered_secrets()


# --- the distributed package ---------------------------------------------------


async def test_installed_manifest_bytes() -> None:
    """The distributed manifest through the package reader: distribution,
    installed version, pin, and every member's identity, representation, MIME,
    size and digest -- each member compared byte-for-byte."""
    root = upstream.packaged_root()
    raw_manifest = upstream._child(root, upstream.MANIFEST_NAME).read_bytes()
    pin = hashlib.sha256(raw_manifest).hexdigest()
    assert upstream.packaged_manifest_sha256() == pin
    manifest = json.loads(raw_manifest)
    version = upstream.installed_version()
    assert manifest["distribution"] == "pmcp"
    assert manifest["version"] == version, (
        "the packaged Skills manifest names another pmcp version: bump "
        "src/pmcp/skills/builtin/manifest.json (and the operator's pin) with "
        "the release"
    )
    package = load_package(root, pin=pin, version=version)
    assert package.state == "ready" and package.catalog_reason is None
    assert list(package.entries) == ["skill://pmcp/gateway-health/SKILL.md"]
    entry = package.entries["skill://pmcp/gateway-health/SKILL.md"]
    assert entry.withheld is None and entry.discoverable
    assert entry.frontmatter["name"] == "gateway-health"
    assert "gateway.health" in entry.frontmatter["description"]
    assert set(entry.files) == {
        "skill://pmcp/gateway-health/SKILL.md",
        "skill://pmcp/gateway-health/references/health-fields.md",
    }
    for record in entry.files.values():
        node = upstream._child(root, *record.relative)
        assert node.is_file(), f"{record.uri} is not in the installed package"
        data = node.read_bytes()
        assert len(data) == record.size, (record.uri, len(data))
        assert record.digest == "sha256:" + hashlib.sha256(data).hexdigest(), (
            record.uri,
            "sha256:" + hashlib.sha256(data).hexdigest(),
        )
        assert (record.mime_type, record.representation) == ("text/markdown", "text")
        verified = await verify_file(root, entry, record, DEFAULT_LIMITS)
        assert verified.uri == record.uri and verified.blob is None
        assert verified.text is not None
        assert verified.text.encode("utf-8") == data
    # The entry's own frontmatter is the approved frontmatter, exactly.
    head = upstream._child(root, *entry.files[entry.uri].relative).read_bytes().decode()
    assert json_equal(load_yaml_core12(split_frontmatter(head)), entry.frontmatter)


async def test_clean_entry_and_supporting_file_exact_bytes(tmp_path: Path) -> None:
    pin = demo_package(tmp_path)
    head = await _verify(tmp_path, pin, "skill://pmcp/demo/SKILL.md")
    # Unicode, doubled spaces and the CRLF survive unchanged.
    assert head.text.encode("utf-8") == ENTRY_TEXT.encode("utf-8")
    assert head.mime_type == "text/markdown"
    note = await _verify(tmp_path, pin, "skill://pmcp/demo/notes/a.md")
    assert note.text == "supporting\n"


async def test_binary_member_is_canonical_base64(tmp_path: Path) -> None:
    data = bytes(range(256))
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "img.bin": data},
        frontmatter=dict(ENTRY_FM),
        rows={
            "img.bin": {
                "mimeType": "application/octet-stream",
                "representation": "blob",
            }
        },
    )
    pin = write_manifest(tmp_path, [entry])
    verified = await _verify(tmp_path, pin, "skill://pmcp/demo/img.bin")
    assert verified.text is None
    assert base64.b64decode(verified.blob, validate=True) == data
    assert verified.mime_type == "application/octet-stream"


# --- startup: pin and installed version ---------------------------------------


@pytest.mark.parametrize(
    "case", ["wrong_pin", "missing_pin", "version", "distribution"]
)
def test_startup_pin_or_version_mismatch(tmp_path: Path, case: str) -> None:
    pin = demo_package(tmp_path)
    if case == "version":
        pin = write_manifest(
            tmp_path,
            json.loads((tmp_path / "manifest.json").read_text())["skills"],
            version="0.0.0",
        )
    if case == "distribution":
        raw = json.loads((tmp_path / "manifest.json").read_text())
        raw["distribution"] = "not-pmcp"
        data = json.dumps(raw).encode()
        (tmp_path / "manifest.json").write_bytes(data)
        pin = hashlib.sha256(data).hexdigest()
    pin_used = {"wrong_pin": "0" * 64, "missing_pin": None}.get(case, pin)
    package = load_package(tmp_path, pin=pin_used, version=upstream.installed_version())
    expected = (
        "pin_mismatch" if case in ("wrong_pin", "missing_pin") else "version_mismatch"
    )
    assert package.state == expected
    assert package.entries == {} and package.owners == {}


def test_drifted_manifest_under_old_pin_is_a_pin_mismatch(tmp_path: Path) -> None:
    """An upgrade that changes the manifest invalidates approval even under an
    unchanged version: the old pin no longer matches."""
    pin = demo_package(tmp_path)
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "notes/a.md": b"changed\n"},
        frontmatter=dict(ENTRY_FM),
    )
    write_manifest(tmp_path, [entry])
    assert _load(tmp_path, pin).state == "pin_mismatch"


# --- manifest validation before publication -----------------------------------


def _withheld(tmp_path: Path, entry: dict[str, Any], **limits: Any) -> str | None:
    pin = write_manifest(tmp_path, [entry])
    bounds = SkillsLimits(**limits) if limits else DEFAULT_LIMITS
    package = _load(tmp_path, pin, bounds)
    assert package.state == "ready", package.catalog_reason
    return package.entries[entry["uri"]].withheld


def _demo(tmp_path: Path, **kwargs: Any) -> dict[str, Any]:
    return skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "notes/a.md": b"supporting\n"},
        frontmatter=kwargs.pop("frontmatter", dict(ENTRY_FM)),
        **kwargs,
    )


@pytest.mark.parametrize(
    ("mutation", "reason"),
    [
        pytest.param(
            lambda e: e.update(resources="dynamic"),
            "dynamic_entry",
            id="dynamic_resources",
        ),
        pytest.param(
            lambda e: e.pop("resources"), "dynamic_entry", id="missing_resources"
        ),
        pytest.param(
            lambda e: e["resources"][1].pop("digest"),
            "dynamic_entry",
            id="row_without_digest",
        ),
        pytest.param(
            lambda e: e["resources"].pop(0),
            "unsafe_metadata",
            id="missing_entry_member",
        ),
        pytest.param(
            lambda e: e["resources"].append(dict(e["resources"][1])),
            "unsafe_metadata",
            id="duplicate_member",
        ),
        pytest.param(
            lambda e: e["resources"][1].update(uri="skill://pmcp/other/a.md"),
            "unsafe_metadata",
            id="out_of_root_member",
        ),
        pytest.param(
            lambda e: e["resources"][1].update(uri="skill://pmcp/demo/../a.md"),
            "unsafe_metadata",
            id="dot_segment_member",
        ),
        pytest.param(
            lambda e: e["resources"][1].update(digest="sha256:" + "A" * 64),
            "unsafe_metadata",
            id="uppercase_digest",
        ),
        pytest.param(
            lambda e: e["resources"][1].update(size=True),
            "unsafe_metadata",
            id="boolean_size",
        ),
        pytest.param(
            lambda e: e["resources"][1].update(size=-1),
            "unsafe_metadata",
            id="negative_size",
        ),
        pytest.param(
            lambda e: e["resources"][0].update(mimeType="text/plain"),
            "unsafe_metadata",
            id="entry_mime_not_markdown",
        ),
        pytest.param(
            lambda e: e["resources"][0].update(representation="blob"),
            "unsafe_metadata",
            id="entry_as_blob",
        ),
        pytest.param(
            lambda e: e["resources"][1].update(representation="other"),
            "unsafe_metadata",
            id="unknown_representation",
        ),
        pytest.param(
            lambda e: e.update(extra=1), "unsafe_metadata", id="unknown_entry_key"
        ),
    ],
)
def test_manifest_member_controls_withhold_whole_entry(
    tmp_path: Path, mutation: Any, reason: str
) -> None:
    entry = _demo(tmp_path)
    mutation(entry)
    assert _withheld(tmp_path, entry) == reason


# Agent Skills specification @ 217be548 (plan's frontmatter oracle).
@pytest.mark.parametrize(
    "frontmatter",
    [
        pytest.param({**ENTRY_FM, "extra": "x"}, id="unknown_key"),
        pytest.param({**ENTRY_FM, "allowed-tools": "Bash"}, id="allowed_tools"),
        pytest.param({**ENTRY_FM, "hooks": {}}, id="hooks"),
        pytest.param(
            {**ENTRY_FM, "metadata": {"k": {"nested": "v"}}}, id="nested_metadata_value"
        ),
        pytest.param({**ENTRY_FM, "metadata": {"k": 1}}, id="metadata_number_value"),
        pytest.param({**ENTRY_FM, "description": "d" * 1025}, id="description_1025"),
        pytest.param({**ENTRY_FM, "description": ""}, id="empty_description"),
        pytest.param({**ENTRY_FM, "compatibility": "c" * 501}, id="compatibility_501"),
        pytest.param({**ENTRY_FM, "license": 3}, id="license_not_string"),
        pytest.param({"description": "no name"}, id="missing_name"),
        pytest.param({"name": "demo"}, id="missing_description"),
        pytest.param({**ENTRY_FM, "name": "Demo"}, id="name_uppercase"),
        pytest.param({**ENTRY_FM, "name": "other"}, id="name_unequal_to_directory"),
        pytest.param(
            {**ENTRY_FM, "metadata": {upstream.FILES_META_KEY: "x"}}, id="files_key"
        ),
    ],
)
def test_frontmatter_admission_withholds_whole_entry(
    tmp_path: Path, frontmatter: dict[str, Any]
) -> None:
    assert (
        _withheld(tmp_path, _demo(tmp_path, frontmatter=frontmatter))
        == "unsafe_metadata"
    )


def test_admissible_frontmatter_boundaries(tmp_path: Path) -> None:
    frontmatter = {
        **ENTRY_FM,
        "description": "d" * 1024,
        "compatibility": "c" * 500,
        "license": "MIT",
        "metadata": {"k": "v"},
    }
    assert _withheld(tmp_path, _demo(tmp_path, frontmatter=frontmatter)) is None


def test_nested_and_duplicate_roots_are_ambiguous(tmp_path: Path) -> None:
    outer = skill_entry(tmp_path, "demo", {"SKILL.md": entry_text("demo")})
    inner = skill_entry(tmp_path, "demo/inner", {"SKILL.md": entry_text("inner")})
    pin = write_manifest(tmp_path, [outer, inner])
    package = _load(tmp_path, pin)
    assert {e.withheld for e in package.entries.values()} == {"ambiguous_uri"}
    assert package.owners == {}


def test_nested_skill_file_is_supporting_data(tmp_path: Path) -> None:
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "nested/SKILL.md": entry_text("nested")},
        frontmatter=dict(ENTRY_FM),
    )
    assert _withheld(tmp_path, entry) is None


@pytest.mark.parametrize(
    "corrupt",
    [
        pytest.param(b'{"schema": 1, "schema": 2}', id="duplicate_key"),
        pytest.param(b"{not json", id="unparsable"),
        pytest.param(b'{"x": NaN}', id="nan"),
        pytest.param(b"\xff\xfe", id="not_utf8"),
        pytest.param(b"[]", id="not_object"),
    ],
)
def test_unparsable_manifest_refuses_the_catalog(
    tmp_path: Path, corrupt: bytes
) -> None:
    (tmp_path / "manifest.json").write_bytes(corrupt)
    package = _load(tmp_path, hashlib.sha256(corrupt).hexdigest())
    assert package.state == "invalid" and package.catalog_reason == "unsafe_metadata"


def test_unidentifiable_entry_refuses_the_catalog(tmp_path: Path) -> None:
    good = _demo(tmp_path)
    pin = write_manifest(tmp_path, [good, {"uri": 5}])
    assert _load(tmp_path, pin).catalog_reason == "unsafe_metadata"


# --- limits at injected lower bounds (production values: Skills-heavy) ---------


def _many(tmp_path: Path, count: int) -> dict[str, Any]:
    files = {"SKILL.md": ENTRY_TEXT.encode()}
    files.update({f"f{i}.md": b"x" for i in range(count - 1)})
    return skill_entry(tmp_path, "demo", files, frontmatter=dict(ENTRY_FM))


@pytest.mark.parametrize(("count", "withheld"), [(3, None), (4, "budget_exceeded")])
def test_files_per_skill_bound(
    tmp_path: Path, count: int, withheld: str | None
) -> None:
    assert (
        _withheld(tmp_path, _many(tmp_path, count), max_files_per_skill=3) == withheld
    )


@pytest.mark.parametrize(("bound", "withheld"), [(0, None), (-1, "budget_exceeded")])
def test_total_bytes_per_skill_bound(
    tmp_path: Path, bound: int, withheld: str | None
) -> None:
    entry = _demo(tmp_path)
    total = sum(row["size"] for row in entry["resources"])
    assert _withheld(tmp_path, entry, max_skill_bytes=total + bound) == withheld


@pytest.mark.parametrize(("bound", "withheld"), [(0, None), (-1, "budget_exceeded")])
def test_declared_file_size_bound(
    tmp_path: Path, bound: int, withheld: str | None
) -> None:
    entry = _demo(tmp_path)
    largest = max(row["size"] for row in entry["resources"])
    assert _withheld(tmp_path, entry, max_file_bytes=largest + bound) == withheld


@pytest.mark.parametrize(("count", "reason"), [(2, None), (3, "budget_exceeded")])
def test_candidate_entries_bound(
    tmp_path: Path, count: int, reason: str | None
) -> None:
    entries = [
        skill_entry(tmp_path, f"s{i}", {"SKILL.md": entry_text(f"s{i}")})
        for i in range(count)
    ]
    pin = write_manifest(tmp_path, entries)
    assert _load(tmp_path, pin, SkillsLimits(max_candidates=2)).catalog_reason == reason


@pytest.mark.parametrize(("depth", "withheld"), [(4, None), (5, "unsafe_metadata")])
def test_metadata_depth_bound(depth: int, withheld: str | None) -> None:
    # ``depth`` nested objects: the outer one is depth zero, so the deepest is
    # at ``depth - 1``. Bound 3 admits depth 3 and refuses depth 4. Admissible
    # frontmatter cannot nest this deep, so the protocol-object walk that
    # screens list/get entries is driven directly.
    nested: Any = "v"
    for _ in range(depth):
        nested = {"k": nested}
    assert upstream._json_screen(nested, 3) == withheld


@pytest.mark.parametrize(
    ("size", "reason"), [(7, "invalid_content"), (8, "budget_exceeded")]
)
async def test_actual_file_over_bound_is_refused_before_decoding(
    tmp_path: Path, size: int, reason: str
) -> None:
    """Bytes on disk over the file bound are refused ``budget_exceeded``
    without decoding; within the bound the same bad UTF-8 is
    ``invalid_content``."""
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "notes/a.md": b"\xff" * size},
        frontmatter=dict(ENTRY_FM),
        rows={"notes/a.md": {"size": 4}},
    )
    pin = write_manifest(tmp_path, [entry])
    package = _load(tmp_path, pin)
    record = package.entries[entry["uri"]].files["skill://pmcp/demo/notes/a.md"]
    with pytest.raises(SkillsRefusal) as caught:
        await verify_file(
            tmp_path,
            package.entries[entry["uri"]],
            record,
            SkillsLimits(max_file_bytes=7),
        )
    assert caught.value.reason == reason


@pytest.mark.parametrize(("bound", "reason"), [(0, None), (-1, "budget_exceeded")])
async def test_blob_encoded_bound(
    tmp_path: Path, bound: int, reason: str | None
) -> None:
    data = b"\x00\x01\x02\x03\x04"
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "b.bin": data},
        frontmatter=dict(ENTRY_FM),
        rows={
            "b.bin": {"mimeType": "application/octet-stream", "representation": "blob"}
        },
    )
    pin = write_manifest(tmp_path, [entry])
    encoded = len(base64.b64encode(data))
    uri = "skill://pmcp/demo/b.bin"
    if reason is None:
        verified = await _verify(
            tmp_path, pin, uri, max_blob_encoded_bytes=encoded + bound
        )
        assert base64.b64decode(verified.blob) == data
    else:
        assert (
            await _refused(tmp_path, pin, uri, max_blob_encoded_bytes=encoded + bound)
            == reason
        )


@pytest.mark.parametrize(
    ("blob", "bound", "reason"),
    [
        pytest.param("AAA", 8, "invalid_content", id="bad_padding_within_bound"),
        pytest.param("AAA" * 4, 8, "budget_exceeded", id="bad_padding_over_bound"),
        pytest.param("AAB=", 8, "invalid_content", id="nonzero_pad_bits"),
        pytest.param("AA-_", 8, "invalid_content", id="urlsafe_alphabet"),
        pytest.param("QUJD", 8, None, id="canonical"),
    ],
)
def test_blob_admission_order(blob: str, bound: int, reason: str | None) -> None:
    limits = SkillsLimits(max_blob_encoded_bytes=bound, max_file_bytes=6)
    if reason is None:
        assert upstream.admit_blob(blob, limits) == b"ABC"
    else:
        with pytest.raises(SkillsRefusal) as caught:
            upstream.admit_blob(blob, limits)
        assert caught.value.reason == reason


# --- read verification and the refusal order -----------------------------------


async def test_non_utf8_text_member_is_invalid_content(tmp_path: Path) -> None:
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "notes/a.md": b"\xc3\x28"},
        frontmatter=dict(ENTRY_FM),
    )
    pin = write_manifest(tmp_path, [entry])
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/notes/a.md")
        == "invalid_content"
    )


async def test_missing_member_is_unavailable(tmp_path: Path) -> None:
    pin = demo_package(tmp_path)
    (tmp_path / "demo" / "notes" / "a.md").unlink()
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/notes/a.md") == "unavailable"
    )


@pytest.mark.parametrize(
    ("replacement", "reason"),
    [
        pytest.param(b"supporting\r\n", "size_mismatch", id="size_and_digest"),
        pytest.param(b"supportinG\n", "digest_mismatch", id="same_size_digest"),
    ],
)
async def test_changed_bytes(tmp_path: Path, replacement: bytes, reason: str) -> None:
    pin = demo_package(tmp_path)
    (tmp_path / "demo" / "notes" / "a.md").write_bytes(replacement)
    assert await _refused(tmp_path, pin, "skill://pmcp/demo/notes/a.md") == reason


async def test_secret_with_wrong_digest_is_secret_match(
    tmp_path: Path, registered_secret: str
) -> None:
    pin = demo_package(tmp_path)
    (tmp_path / "demo" / "notes" / "a.md").write_bytes(registered_secret.encode())
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/notes/a.md") == "secret_match"
    )


@pytest.mark.parametrize("form", ["decoded", "encoded"])
async def test_secret_in_blob_is_secret_match(tmp_path: Path, form: str) -> None:
    """Both the decoded bytes and the base64 text of a blob are screened."""
    data = b"\x00payload\x01"
    encoded_secret = base64.b64encode(data).decode()
    secret_registry.register_secret_value(
        SECRET if form == "decoded" else encoded_secret
    )
    try:
        payload = data + SECRET.encode() if form == "decoded" else data
        entry = skill_entry(
            tmp_path,
            "demo",
            {"SKILL.md": ENTRY_TEXT.encode(), "b.bin": payload},
            frontmatter=dict(ENTRY_FM),
            rows={
                "b.bin": {
                    "mimeType": "application/octet-stream",
                    "representation": "blob",
                }
            },
        )
        pin = write_manifest(tmp_path, [entry])
        assert (
            await _refused(tmp_path, pin, "skill://pmcp/demo/b.bin") == "secret_match"
        )
    finally:
        secret_registry.reset_registered_secrets()


@pytest.mark.parametrize(
    "limits",
    [
        pytest.param({"scan_work_bytes": 8}, id="scan_work"),
        pytest.param({"max_secret_forms": 0}, id="forms"),
        pytest.param({"max_secret_form_bytes": 4}, id="pattern_bytes"),
    ],
)
async def test_scan_budget_exhaustion_is_budget_exceeded(
    tmp_path: Path, registered_secret: str, limits: dict[str, int]
) -> None:
    pin = demo_package(tmp_path)
    reason = await _refused(tmp_path, pin, "skill://pmcp/demo/notes/a.md", **limits)
    assert reason == "budget_exceeded"


async def test_secret_hit_before_work_limit_is_secret_match(
    tmp_path: Path, registered_secret: str
) -> None:
    pin = demo_package(tmp_path)
    (tmp_path / "demo" / "notes" / "a.md").write_bytes(registered_secret.encode())
    size = len(registered_secret.encode())
    reason = await _refused(
        tmp_path, pin, "skill://pmcp/demo/notes/a.md", scan_work_bytes=10 * size + 4096
    )
    assert reason == "secret_match"


def _entry_with(
    tmp_path: Path, text: str, frontmatter: dict[str, Any] | None = None
) -> str:
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": text.encode("utf-8"), "notes/a.md": b"supporting\n"},
        frontmatter=frontmatter if frontmatter is not None else dict(ENTRY_FM),
    )
    return write_manifest(tmp_path, [entry])


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("no frontmatter\n", id="missing"),
        pytest.param("---\nname: demo\n", id="unterminated"),
        pytest.param("---\nname: &a demo\ndescription: *a\n---\n", id="anchor_alias"),
        pytest.param("---\nname: !!str demo\ndescription: d\n---\n", id="explicit_tag"),
        pytest.param(
            "---\nname: demo\nname: demo\ndescription: d\n---\n", id="duplicate_key"
        ),
        pytest.param(
            "---\nname: demo\ndescription: d\nallowed-tools: Bash\n---\n",
            id="unknown_key",
        ),
        pytest.param("---\n- a\n---\n", id="not_object"),
        pytest.param("\ufeff---\nname: demo\ndescription: d\n---\n", id="leading_bom"),
    ],
)
async def test_entry_frontmatter_unsafe_on_read(tmp_path: Path, text: str) -> None:
    pin = _entry_with(tmp_path, text)
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/SKILL.md") == "unsafe_metadata"
    )


async def test_unsafe_frontmatter_beats_secret_and_digest(
    tmp_path: Path, registered_secret: str
) -> None:
    pin = _entry_with(tmp_path, ENTRY_TEXT)
    (tmp_path / "demo" / "SKILL.md").write_text(
        f"---\nname: demo\ndescription: {registered_secret}\nhooks: x\n---\n"
    )
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/SKILL.md") == "unsafe_metadata"
    )


_HEAD = "---\nname: demo\ndescription: A demo skill naming gateway.health.\n"


@pytest.mark.parametrize(
    ("approved", "text"),
    [
        pytest.param(
            {**ENTRY_FM, "description": "A demo skill naming gateway.health. "},
            _HEAD + "---\n",
            id="description_trailing_space",
        ),
        pytest.param(
            {**ENTRY_FM, "license": "on"},
            _HEAD + "license: 'off'\n---\n",
            id="license_value",
        ),
        pytest.param(
            dict(ENTRY_FM), _HEAD + "license: MIT\n---\n", id="extra_authored_key"
        ),
        pytest.param(
            {**ENTRY_FM, "license": "MIT"}, _HEAD + "---\n", id="missing_authored_key"
        ),
        pytest.param(
            {**ENTRY_FM, "metadata": {"k": "v"}},
            _HEAD + "metadata:\n  k: V\n---\n",
            id="metadata_value",
        ),
        pytest.param(
            {**ENTRY_FM, "metadata": {"k": "e\u0301"}},
            _HEAD + "metadata:\n  k: \u00e9\n---\n",
            id="unicode_not_normalized",
        ),
    ],
)
async def test_valid_unequal_frontmatter_is_frontmatter_mismatch(
    tmp_path: Path, approved: dict[str, Any], text: str
) -> None:
    # The bytes match the manifest, so only the parsed comparison differs.
    pin = _entry_with(tmp_path, text, approved)
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/SKILL.md")
        == "frontmatter_mismatch"
    )


async def test_key_order_does_not_matter(tmp_path: Path) -> None:
    text = "---\nlicense: MIT\ndescription: A demo skill naming gateway.health.\nname: demo\n---\n"
    pin = _entry_with(tmp_path, text, {**ENTRY_FM, "license": "MIT"})
    verified = await _verify(tmp_path, pin, "skill://pmcp/demo/SKILL.md")
    assert verified.text == text


async def test_plain_on_stays_a_string_end_to_end(tmp_path: Path) -> None:
    approved = {**ENTRY_FM, "license": "on", "metadata": {"flag": "yes"}}
    text = (
        "---\nname: demo\ndescription: A demo skill naming gateway.health.\n"
        "license: on\nmetadata:\n  flag: yes\n---\nbody\n"
    )
    pin = _entry_with(tmp_path, text, approved)
    verified = await _verify(tmp_path, pin, "skill://pmcp/demo/SKILL.md")
    assert verified.text == text


async def test_entry_yaml_is_parsed_once_off_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop_thread = threading.get_ident()
    parser_threads = []
    make_loader = upstream.Core12Loader.__init__

    def record_loader(self: Any, *args: Any, **kwargs: Any) -> None:
        parser_threads.append(threading.get_ident())
        make_loader(self, *args, **kwargs)

    monkeypatch.setattr(upstream.Core12Loader, "__init__", record_loader)
    pin = _entry_with(tmp_path, ENTRY_TEXT)
    verified = await _verify(tmp_path, pin, "skill://pmcp/demo/SKILL.md")
    assert verified.text == ENTRY_TEXT
    assert len(parser_threads) == 1
    assert parser_threads[0] != loop_thread


async def test_yaml_byte_budget_on_entry_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = ENTRY_TEXT.replace("name: demo", "# café\nname: demo")
    pin = _entry_with(tmp_path, text)
    uri = "skill://pmcp/demo/SKILL.md"
    size = len(split_frontmatter(text).encode("utf-8"))
    assert (await _verify(tmp_path, pin, uri, max_yaml_bytes=size)).text == text

    def unexpected_loader(*args: Any) -> None:
        pytest.fail("over-budget frontmatter entered the parser")

    monkeypatch.setattr(upstream, "Core12Loader", unexpected_loader)
    assert (
        await _refused(tmp_path, pin, uri, max_yaml_bytes=size - 1) == "budget_exceeded"
    )


async def test_yaml_wait_for_worker_has_a_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With no time to queue, the deadline must also work before the parser
    # can check its clock. No dependency on scheduler speed.
    async def unexpected_job(*args: Any) -> None:
        pytest.fail("started worker after the request budget expired")

    monkeypatch.setattr(secret_registry, "run_scan_job", unexpected_job)
    pin = _entry_with(tmp_path, ENTRY_TEXT)
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/SKILL.md", max_yaml_seconds=0)
        == "budget_exceeded"
    )


async def test_yaml_wait_for_a_busy_worker_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A positive budget that expires while the job is still waiting: the wait
    # is cancelled and the request refuses, instead of waiting for the worker.
    started = asyncio.Event()
    cancelled = []

    async def stuck_job(*args: Any) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(secret_registry, "run_scan_job", stuck_job)
    pin = _entry_with(tmp_path, ENTRY_TEXT)
    reason = await asyncio.wait_for(
        _refused(tmp_path, pin, "skill://pmcp/demo/SKILL.md", max_yaml_seconds=0.05),
        timeout=10,
    )
    assert reason == "budget_exceeded"
    assert started.is_set() and cancelled == [True]


def test_yaml_worker_stops_at_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Expire at the second event. Screening stops inside composition.
    clock = iter([1.0, 2.0])
    monkeypatch.setattr(upstream, "monotonic", lambda: next(clock))
    with pytest.raises(SkillsRefusal, match="^budget_exceeded$"):
        load_yaml_core12("name: demo", deadline=2.0)


@pytest.mark.parametrize(
    ("prefix", "fmt"), [("", "d"), ("+", "d"), ("-", "d"), ("0o", "o"), ("0x", "X")]
)
def test_yaml_integer_bit_budget(prefix: str, fmt: str) -> None:
    first_over = 1 << 1024
    largest = first_over - 1
    literal = prefix + "000" + format(largest, fmt)
    assert load_yaml_core12(literal) == (-largest if prefix == "-" else largest)
    for digits in (format(first_over, fmt), "1" * 4096):
        with pytest.raises(SkillsRefusal, match="^budget_exceeded$"):
            load_yaml_core12(prefix + "000" + digits)


async def test_yaml_integer_budget_reaches_entry_read(tmp_path: Path) -> None:
    text = ENTRY_TEXT.replace("name: demo", "name: demo\nlicense: " + str(1 << 1024))
    pin = _entry_with(tmp_path, text)
    assert (
        await _refused(tmp_path, pin, "skill://pmcp/demo/SKILL.md") == "budget_exceeded"
    )


# --- the YAML 1.2 core-schema profile ------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a: on", {"a": "on"}),
        ("a: off", {"a": "off"}),
        ("a: yes", {"a": "yes"}),
        ("a: y", {"a": "y"}),
        ("a: 012", {"a": 12}),
        ("a: 0o17", {"a": 15}),
        ("a: 0x1F", {"a": 31}),
        ("a: 1_000", {"a": "1_000"}),
        ("a: +0xFF", {"a": "+0xFF"}),
        ("a: -0o10", {"a": "-0o10"}),
        ("a: 0xA_F", {"a": "0xA_F"}),
        ("a: 0o7_0", {"a": "0o7_0"}),
        ("a: 1:30", {"a": "1:30"}),
        ("a: 2026-01-01", {"a": "2026-01-01"}),
        ("a: true", {"a": True}),
        ("a: False", {"a": False}),
        ("a: ~", {"a": None}),
        ("a:", {"a": None}),
        ("a: 1.5e3", {"a": 1500.0}),
        ("<<: x", {"<<": "x"}),
        ("a: '1'", {"a": "1"}),
    ],
)
def test_yaml_core12_scalars(text: str, expected: Any) -> None:
    loaded = load_yaml_core12(text)
    assert json_equal(loaded, expected), loaded
    assert {k: type(v) for k, v in loaded.items()} == {
        k: type(v) for k, v in expected.items()
    }


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("a: &x 1\nb: *x", id="anchor_alias"),
        pytest.param("a: &x 1", id="anchor"),
        pytest.param("a: !!str 1", id="explicit_tag"),
        pytest.param("a: !custom 1", id="local_tag"),
        pytest.param("a: ! 1", id="nonspecific_tag"),
        pytest.param("a: 1\na: 2", id="duplicate_key"),
        pytest.param("m:\n  b: 1\n  b: 2", id="nested_duplicate_key"),
        pytest.param("1: a", id="non_string_key"),
        pytest.param("m:\n  true: a", id="nested_non_string_key"),
        pytest.param("? [a]\n: b", id="complex_key"),
        pytest.param("a: .nan", id="nan"),
        pytest.param("a: .inf", id="inf"),
        pytest.param("a: -.Inf", id="negative_inf"),
        pytest.param("%YAML 1.1\n---\na: 1", id="directive"),
        pytest.param("a: 1\n---\nb: 2", id="two_documents"),
        pytest.param("a: [1", id="unparsable"),
        pytest.param("a: !!binary aGk=", id="binary"),
        pytest.param("a: !!timestamp 2026-01-01", id="timestamp"),
    ],
)
def test_yaml_profile_rejects(text: str) -> None:
    with pytest.raises(UnsafeYaml):
        load_yaml_core12(text)


@pytest.mark.parametrize(("depth", "ok"), [(3, True), (4, False)])
def test_yaml_depth_bound(depth: int, ok: bool) -> None:
    text = "a: " + "[" * depth + "]" * depth
    if ok:
        assert load_yaml_core12(text, max_depth=depth)
    else:
        with pytest.raises(UnsafeYaml):
            load_yaml_core12(text, max_depth=depth - 1)


def test_yaml_non_object_still_loads_but_is_not_admissible() -> None:
    assert load_yaml_core12("- a") == ["a"]
    assert not upstream.frontmatter_is_admissible(["a"], "demo")


def test_pyyaml_safe_load_is_not_the_profile() -> None:
    """The reason for the custom loader, kept as an executable note."""
    import yaml

    assert yaml.safe_load("a: on") == {"a": True}
    assert yaml.safe_load("a: 1\na: 2") == {"a": 2}
    assert load_yaml_core12("a: on") == {"a": "on"}


# --- frontmatter comparison -----------------------------------------------------


@pytest.mark.parametrize(
    ("left", "right", "equal"),
    [
        ({"a": 1, "b": 2}, {"b": 2, "a": 1}, True),
        ([1, 2], [2, 1], False),
        ({"a": True}, {"a": 1}, False),
        ({"a": False}, {"a": 0}, False),
        ({"a": 1}, {"a": 1.0}, True),
        ({"a": "é"}, {"a": "e\u0301"}, False),
        ({"a": "x\r\n"}, {"a": "x\n"}, False),
        ({"a": None}, {"a": "null"}, False),
        ({"a": {"b": [1, {"c": "d"}]}}, {"a": {"b": [1, {"c": "d"}]}}, True),
        ({"a": 1}, {"a": 1, "b": None}, False),
    ],
)
def test_frontmatter_comparison_by_json_type(
    left: Any, right: Any, equal: bool
) -> None:
    assert json_equal(left, right) is equal
    assert json_equal(right, left) is equal


# --- the refusal envelope and order ---------------------------------------------


def test_reason_order_and_codes() -> None:
    assert first_reason({"secret_match", "digest_mismatch"}) == "secret_match"
    assert first_reason({"budget_exceeded", "secret_match"}) == "budget_exceeded"
    assert first_reason({"unlisted_file", "approval_changed"}) == "approval_changed"
    assert first_reason({"access_denied", "unavailable", "unqualified_route"}) == (
        "unqualified_route"
    )
    assert first_reason(set()) is None
    for reason in upstream.REASON_ORDER:
        error = refusal_error(reason)
        params = reason in ("not_a_skill", "unlisted_file", "invalid_cursor")
        assert error.code == (-32602 if params else -31001)
        assert error.message == (
            "Invalid params" if params else "Skills request refused"
        )
        assert error.data == {"reason": reason}


@pytest.mark.parametrize(
    ("r8", "skills"),
    [
        ("invalid_uri", "invalid_content"),
        ("invalid_blob", "invalid_content"),
        ("blob_limit", "budget_exceeded"),
        ("scan_limit", "budget_exceeded"),
        ("not_connected", "unavailable"),
        ("scan_incomplete", "unavailable"),
        ("ambiguous_uri", "ambiguous_uri"),
        ("secret_match", "secret_match"),
    ],
)
def test_r8_reason_mapping(r8: str, skills: str) -> None:
    from pmcp.resource_routing import RESOURCE_REFUSAL_REASONS

    assert r8 in RESOURCE_REFUSAL_REASONS
    assert map_r8_refusal(r8) == skills


def test_r8_frozen_constants_unchanged() -> None:
    """IF-0-SKILLS-1: the R8 limits and refusal types the contract binds."""
    from pmcp import resource_routing as r8

    assert (
        r8.MAX_RESOURCE_CONTENT_ITEMS,
        r8.MAX_RESOURCE_BLOB_ENCODED_BYTES,
        r8.MAX_RESOURCE_BLOB_DECODED_BYTES,
        r8.MAX_RESOURCE_BLOB_SCAN_WORK_BYTES,
        r8.MAX_RESOURCE_SECRET_FORMS,
        r8.MAX_RESOURCE_SECRET_FORM_BYTES,
    ) == (64, 8388608, 6291456, 67108864, 4096, 1048576)
    assert r8.RESOURCE_REFUSAL_REASONS == frozenset(upstream.R8_REASON_MAP)


# --- URI classification (reservation) -------------------------------------------

_W = "pmcp://resource/"


def _wrap(inner: str) -> str:
    from pmcp.resource_routing import qualify_resource_uri

    return qualify_resource_uri("peer", inner)


@pytest.mark.parametrize(
    ("uri", "claimed", "canonical"),
    [
        ("skill://pmcp/demo/SKILL.md", True, True),
        ("skill://PMCP/demo/SKILL.md", True, False),
        ("SKILL://pmcp/demo/SKILL.md", True, False),
        ("skill://user@pmcp/demo/SKILL.md", True, False),
        ("skill://pmcp:80/demo/SKILL.md", True, False),
        ("skill://pm%63p/demo/SKILL.md", True, False),
        ("skill://pmcp\\demo/SKILL.md", True, False),
        ("skill:///pmcp/x", True, False),
        ("skill://pm\tcp/demo/SKILL.md", True, False),
        ("skill://pmcp/de\nmo/SKILL.md", True, False),
        ("skill://pmcp/demo/SKILL.md\r", True, False),
        (" skill://pmcp/demo/SKILL.md", True, False),
        ("\x00skill://pmcp/demo/SKILL.md\x20", True, False),
        ("skill://pmcp/demo/%53KILL.md", True, False),
        ("skill://pmcp/demo/./SKILL.md", True, False),
        ("skill://pmcp/demo//SKILL.md", True, False),
        ("skill://pmcp/demo/SKILL.md?q", True, False),
        ("skill://pmcp/demo/SKILL.md#f", True, False),
        ("skill:/pmcp/x", False, False),
        ("skill:pmcp/x", False, False),
        ("skill://other/demo/SKILL.md", False, False),
        ("skill://pmcpx/demo/SKILL.md", False, False),
        ("file:///pmcp/x", False, False),
    ],
)
def test_classification_bare(uri: str, claimed: bool, canonical: bool) -> None:
    claim = classify_skill_uri(uri)
    assert (claim is not None) is claimed
    if claim is not None:
        assert claim.canonical is canonical and not claim.wrapped


@pytest.mark.parametrize(
    ("inner", "claimed", "canonical"),
    [
        ("skill://pmcp/demo/SKILL.md", True, True),
        ("skill://PMCP/demo/SKILL.md", True, False),
        ("skill://u@pmcp/demo/SKILL.md", True, False),
        ("skill:///pmcp/x", True, False),
        ("\tskill://pmcp/demo/SKILL.md", True, False),
        ("skill:/pmcp/x", False, False),
        ("skill://other/x/SKILL.md", False, False),
    ],
)
def test_classification_wrapped(inner: str, claimed: bool, canonical: bool) -> None:
    # Only the exact wrapper spelling can be canonical; an ignored character
    # or a folded prefix makes the wrapper itself noncanonical.
    for spelling, exact in (
        (_wrap(inner), True),
        ("\t" + _wrap(inner), False),
        (_wrap(inner).replace(_W, "PMCP://RESOURCE/"), False),
    ):
        claim = classify_skill_uri(spelling)
        assert (claim is not None) is claimed, spelling
        if claim is not None:
            assert claim.wrapped and claim.inner == inner
            assert claim.canonical is (canonical and exact)


def test_reserved_server_names() -> None:
    for name in ("pmcp", "PMCP", "Pmcp", "pMcP"):
        assert upstream.is_reserved_server_name(name)
    for name in ("pmcp-2", "pmcpx", "other", ""):
        assert not upstream.is_reserved_server_name(name)


# --- production limits (Skills-heavy: -m slow on the designated host) -----------


@pytest.mark.slow
@pytest.mark.parametrize(("count", "withheld"), [(512, None), (513, "budget_exceeded")])
def test_production_files_per_skill(
    tmp_path: Path, count: int, withheld: str | None
) -> None:
    assert _withheld(tmp_path, _many(tmp_path, count)) == withheld


@pytest.mark.slow
@pytest.mark.parametrize(("extra", "withheld"), [(0, None), (1, "budget_exceeded")])
def test_production_total_bytes_per_skill(
    tmp_path: Path, extra: int, withheld: str | None
) -> None:
    head = ENTRY_TEXT.encode()
    six = 6 * 1024 * 1024
    files = {"SKILL.md": head, "a.md": b"a" * six, "b.md": b"b" * six}
    files["c.md"] = b"c" * (16 * 1024 * 1024 - 2 * six - len(head) + extra)
    entry = skill_entry(tmp_path, "demo", files, frontmatter=dict(ENTRY_FM))
    assert _withheld(tmp_path, entry) == withheld


@pytest.mark.slow
@pytest.mark.parametrize(("extra", "reason"), [(0, None), (1, "budget_exceeded")])
async def test_production_file_bytes(
    tmp_path: Path, extra: int, reason: str | None
) -> None:
    data = b"a" * (6 * 1024 * 1024 + extra)
    entry = skill_entry(
        tmp_path,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "big.md": data},
        frontmatter=dict(ENTRY_FM),
        rows={"big.md": {"size": min(len(data), 6 * 1024 * 1024)}},
    )
    pin = write_manifest(tmp_path, [entry])
    uri = "skill://pmcp/demo/big.md"
    if reason is None:
        verified = await _verify(tmp_path, pin, uri)
        assert len(verified.text) == len(data)
    else:
        assert await _refused(tmp_path, pin, uri) == reason


@pytest.mark.slow
@pytest.mark.parametrize(("depth", "ok"), [(64, True), (65, False)])
def test_production_yaml_depth(depth: int, ok: bool) -> None:
    # The document's top mapping is depth zero.
    text = "a: " + "[" * depth + "]" * depth
    if ok:
        load_yaml_core12(text)
    else:
        with pytest.raises(UnsafeYaml):
            load_yaml_core12(text)


@pytest.mark.slow
@pytest.mark.parametrize(("count", "reason"), [(128, None), (129, "budget_exceeded")])
def test_production_candidates(tmp_path: Path, count: int, reason: str | None) -> None:
    entries = [
        skill_entry(tmp_path, f"s{i}", {"SKILL.md": entry_text(f"s{i}")})
        for i in range(count)
    ]
    pin = write_manifest(tmp_path, entries)
    assert _load(tmp_path, pin).catalog_reason == reason


def test_defaults_are_the_contract_limits() -> None:
    limits = DEFAULT_LIMITS
    assert (
        limits.max_files_per_skill,
        limits.max_skill_bytes,
        limits.max_file_bytes,
        limits.max_blob_encoded_bytes,
        limits.max_depth,
        limits.max_entry_json_bytes,
        limits.max_page_bytes,
        limits.max_candidates,
        limits.scan_work_bytes,
        limits.max_secret_forms,
        limits.max_secret_form_bytes,
    ) == (
        512,
        16 * 1024 * 1024,
        6 * 1024 * 1024,
        8 * 1024 * 1024,
        64,
        1024 * 1024,
        4 * 1024 * 1024,
        128,
        64 * 1024 * 1024,
        4096,
        1024 * 1024,
    )


# --- entry/page and scan-budget bounds through the route ------------------------


class _QualifiedCtx:
    protocol_version = upstream.QUALIFIED_PROTOCOL_VERSION
    request = object()
    params: dict[str, Any] = {}


def _route(root: Path, pin: str, limits: SkillsLimits) -> upstream.FirstPartyRoute:
    return upstream.FirstPartyRoute(
        pin=pin,
        is_resource_allowed=lambda _resource_id: True,
        require_audit=lambda: None,
        root=root,
        version=upstream.installed_version(),
        limits=limits,
    )


def _padded(root: Path, name: str, pad: int) -> dict[str, Any]:
    return skill_entry(
        root,
        name,
        {"SKILL.md": entry_text(name)},
        frontmatter={
            "name": name,
            "description": f"The {name} skill.",
            "metadata": {"pad": "x" * pad},
        },
    )


async def _list_count(root: Path, pads: list[int], limits: SkillsLimits) -> Any:
    pin = write_manifest(
        root, [_padded(root, f"s{i}", pad) for i, pad in enumerate(pads)]
    )
    route = _route(root, pin, limits)
    try:
        result = await route.handle_list(_QualifiedCtx(), None)
    except Exception as error:  # the wire refusal
        return error.data["reason"]  # type: ignore[attr-defined]
    return len(result["skills"])


def _wire_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


async def _entry_bound(root: Path, limit: int, over: int) -> Any:
    """One entry whose wire JSON is exactly ``limit + over`` bytes."""
    loose = SkillsLimits(max_entry_json_bytes=10**9, max_page_bytes=10**9)
    pin = write_manifest(root, [_padded(root, "s0", 0)])
    base = _wire_size(next(iter(_load(root, pin, loose).entries.values())).wire())
    return await _list_count(
        root,
        [limit - base + over],
        SkillsLimits(max_entry_json_bytes=limit, max_page_bytes=10**9),
    )


async def _page_bound(root: Path, limit: int, over: int, entries: int) -> Any:
    """``entries`` entries whose one-page result is exactly ``limit + over``."""
    loose = SkillsLimits(max_entry_json_bytes=10**9, max_page_bytes=10**9)
    pads = [0] * entries
    pin = write_manifest(root, [_padded(root, f"s{i}", 0) for i in range(entries)])
    page = await _route(root, pin, loose).handle_list(_QualifiedCtx(), None)
    spare = limit - _wire_size(page) + over
    share = spare // entries
    pads = [share] * entries
    pads[-1] += spare - share * entries
    per_entry = max(pads) + 4096
    return await _list_count(
        root, pads, SkillsLimits(max_entry_json_bytes=per_entry, max_page_bytes=limit)
    )


@pytest.mark.parametrize(("over", "expected"), [(0, 1), (1, 0)])
async def test_entry_json_bound_injected(
    tmp_path: Path, over: int, expected: int
) -> None:
    assert await _entry_bound(tmp_path, 2048, over) == expected


@pytest.mark.parametrize(("over", "expected"), [(0, 3), (1, "budget_exceeded")])
async def test_page_bound_injected(tmp_path: Path, over: int, expected: Any) -> None:
    assert await _page_bound(tmp_path, 8192, over, 3) == expected


@pytest.mark.slow
@pytest.mark.parametrize(("over", "expected"), [(0, 1), (1, 0)])
async def test_production_entry_json_bound(
    tmp_path: Path, over: int, expected: int
) -> None:
    assert await _entry_bound(tmp_path, 1024 * 1024, over) == expected


@pytest.mark.slow
@pytest.mark.parametrize(("over", "expected"), [(0, 5), (1, "budget_exceeded")])
async def test_production_page_bound(tmp_path: Path, over: int, expected: Any) -> None:
    assert await _page_bound(tmp_path, 4 * 1024 * 1024, over, 5) == expected


def _inject(forms: set[str]) -> None:
    from tests.test_mcp_resource_fidelity import _inject_forms

    _inject_forms(forms)


@pytest.mark.slow
@pytest.mark.parametrize(("count", "reason"), [(4096, None), (4097, "budget_exceeded")])
async def test_production_secret_forms(
    tmp_path: Path, count: int, reason: str | None
) -> None:
    pin = demo_package(tmp_path)
    _inject({f"synthetic-form-{i:06d}" for i in range(count)})
    try:
        uri = "skill://pmcp/demo/notes/a.md"
        if reason is None:
            assert (await _verify(tmp_path, pin, uri)).text == "supporting\n"
        else:
            assert await _refused(tmp_path, pin, uri) == reason
    finally:
        secret_registry.reset_registered_secrets()


@pytest.mark.slow
@pytest.mark.parametrize(("extra", "reason"), [(0, None), (1, "budget_exceeded")])
async def test_production_secret_pattern_bytes(
    tmp_path: Path, extra: int, reason: str | None
) -> None:
    pin = demo_package(tmp_path)
    _inject({"p" * (1024 * 1024 + extra)})
    try:
        uri = "skill://pmcp/demo/notes/a.md"
        if reason is None:
            assert (await _verify(tmp_path, pin, uri)).text == "supporting\n"
        else:
            assert await _refused(tmp_path, pin, uri) == reason
    finally:
        secret_registry.reset_registered_secrets()
