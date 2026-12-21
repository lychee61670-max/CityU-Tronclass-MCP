"""Regression tests for Issue #15 V-04 four-part release versions."""

from __future__ import annotations

import httpx

from cityu_tronclass_mcp import __version__, diagnostics


def test_semver_re_accepts_additional_numeric_release_segments() -> None:
    for version in ("0.9.4", "v0.9.4.1", "V0.9.4.2", "0.9.4.1.7", "0.9.4.1-rc.1"):
        assert diagnostics.SEMVER_RE.fullmatch(version) is not None

    assert diagnostics.SEMVER_RE.fullmatch("0.9") is None
    assert diagnostics.SEMVER_RE.fullmatch("release-2026.12.20-v0.9.0") is None


def test_parse_semver_preserves_three_parts_and_parses_four_or_more() -> None:
    assert diagnostics.parse_semver("0.9.4") == (0, 9, 4)
    assert diagnostics.parse_semver("v0.9.2rc1") == (0, 9, 2)
    assert diagnostics.parse_semver("0.9.4.1") == (0, 9, 4, 1)
    assert diagnostics.parse_semver("V0.9.4.2-rc.1") == (0, 9, 4, 2)
    assert diagnostics.parse_semver("0.9.4.1.5") == (0, 9, 4, 1, 5)
    assert diagnostics.parse_semver("0.9.4.1+build.9") == (0, 9, 4, 1)
    assert diagnostics.parse_semver("release-2026.12.20-v0.9.0") == (0, 0, 0)
    assert diagnostics.parse_semver(__version__) == tuple(int(part) for part in __version__.split("."))


def test_semver_sort_key_orders_three_four_and_longer_release_segments() -> None:
    ordered = [
        "0.9.4",
        "0.9.4.1",
        "0.9.4.2",
        "0.9.4.2.1",
        "0.9.5",
        "0.9.9.9",
        "0.10.0",
    ]
    keys = [diagnostics._semver_sort_key(version) for version in ordered]

    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)
    assert diagnostics._semver_sort_key("0.9.4") == diagnostics._semver_sort_key("0.9.4.0")
    assert diagnostics._semver_sort_key("0.9.4.1") == diagnostics._semver_sort_key("0.9.4.1.0")


def test_semver_sort_key_preserves_prerelease_ordering_with_four_parts() -> None:
    ordered = [
        "0.9.4-rc.1",
        "0.9.4.1-dev.1",
        "0.9.4.1-alpha.1",
        "0.9.4.1-beta.1",
        "0.9.4.1-rc.1",
        "0.9.4.1",
        "0.9.4.1.post1",
        "0.9.4.2-rc.1",
    ]
    keys = [diagnostics._semver_sort_key(version) for version in ordered]

    assert keys == sorted(keys)
    assert diagnostics._semver_sort_key("0.9.4.1rc1") == diagnostics._semver_sort_key(
        "0.9.4.1-rc.1"
    )
    assert diagnostics._semver_sort_key("0.9.4.1-alpha.1+build.9") == diagnostics._semver_sort_key(
        "0.9.4.1-alpha.1"
    )


def test_check_latest_release_with_four_part_current_version() -> None:
    results: dict[str, bool] = {}
    for tag in ("v0.9.4", "v0.9.4.1", "v0.9.4.2", "v0.9.5"):
        result = diagnostics.check_latest_release(
            current_version="0.9.4.1",
            transport=httpx.MockTransport(
                lambda _request, tag=tag: httpx.Response(200, json={"tag_name": tag})
            ),
        )
        results[tag] = result["update_available"]

    assert results == {
        "v0.9.4": False,
        "v0.9.4.1": False,
        "v0.9.4.2": True,
        "v0.9.5": True,
    }

    older_current = diagnostics.check_latest_release(
        current_version="0.9.4",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(200, json={"tag_name": "v0.9.4.1"})
        ),
    )
    assert older_current["update_available"] is True
