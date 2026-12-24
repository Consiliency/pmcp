"""npm snapshot versions longer than 50 characters stay usable.

semver 3.1.3 rejects any version string over 50 characters; 3.0.4 had no limit
and 3.2.0 allows 255. npm publishes snapshot versions of 60-70 characters, so
the lower limit would refuse packages and hide updates.
"""

from __future__ import annotations

import pytest

from pmcp.manifest.package_identity import _resolve_version
from pmcp.manifest.version_checker import compare_versions

_OLD = "8.0.0-alpha-20261107070224-353564921c6fb29ae991a95a0be6545a3e42a536"
_NEW = "8.0.1-alpha-20261107070224-353564921c6fb29ae991a95a0be6545a3e42a536"


def test_fixture_is_longer_than_the_3_1_3_limit() -> None:
    assert len(_OLD) > 50


def test_exact_long_version_resolves() -> None:
    assert _resolve_version(_OLD, {"versions": {_OLD: {}}}) == _OLD


def test_dist_tag_pointing_at_a_long_version_resolves() -> None:
    packument = {"dist-tags": {"alpha": _OLD}, "versions": {_OLD: {}}}
    assert _resolve_version("alpha", packument) == _OLD


@pytest.mark.parametrize(
    ("current", "latest", "expected"),
    [(_OLD, _NEW, "newer"), (_NEW, _OLD, "not_newer"), (_OLD, _OLD, "not_newer")],
)
def test_long_versions_compare(current: str, latest: str, expected: str) -> None:
    assert compare_versions(current, latest, "npm") == expected
