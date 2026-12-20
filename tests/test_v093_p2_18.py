"""Regression tests for Issue #13 P2-18 semver ordering and short HTML limits."""

from __future__ import annotations

import httpx

from cityu_tronclass_mcp import diagnostics, privacy


def test_semver_prerelease_labels_use_consistent_ranking() -> None:
    alpha = diagnostics._semver_sort_key("1.0.0-alpha.1.2")
    rc = diagnostics._semver_sort_key("1.0.0-rc.1")
    assert alpha < rc

    ordered = [
        "1.0.0-dev.1",
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.1.2",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
        "1.0.0.post1",
    ]
    keys = [diagnostics._semver_sort_key(version) for version in ordered]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)

    # PEP-style compact labels and hyphenated SemVer labels share the same ranking.
    assert diagnostics._semver_sort_key("0.9.2rc1") == diagnostics._semver_sort_key("0.9.2-rc.1")
    assert (
        diagnostics._semver_sort_key("0.9.2rc1")
        < diagnostics._semver_sort_key("0.9.2rc2")
        < diagnostics._semver_sort_key("0.9.2")
    )
    assert (
        diagnostics._semver_sort_key("1.0.0-dev0")
        < diagnostics._semver_sort_key("1.0.0a1")
        < diagnostics._semver_sort_key("1.0.0beta2")
        < diagnostics._semver_sort_key("1.0.0rc1")
        < diagnostics._semver_sort_key("1.0.0")
        < diagnostics._semver_sort_key("1.0.0.post1")
    )

    # Numeric identifiers sort numerically and before non-numeric identifiers.
    assert diagnostics._semver_sort_key("1.0.0-alpha.2") < diagnostics._semver_sort_key("1.0.0-alpha.10")
    assert diagnostics._semver_sort_key("1.0.0-alpha.1") < diagnostics._semver_sort_key("1.0.0-alpha.alpha")
    assert diagnostics._semver_sort_key("1.0.0-aaa") < diagnostics._semver_sort_key("1.0.0-bbb")
    assert diagnostics._semver_sort_key("1.0.0-RC.1") == diagnostics._semver_sort_key("1.0.0-rc.1")
    assert diagnostics._semver_sort_key("1.0.0-alpha.1+build.9") == diagnostics._semver_sort_key(
        "1.0.0-alpha.1"
    )


def test_release_update_check_orders_alpha_before_rc() -> None:
    result = diagnostics.check_latest_release(
        current_version="1.0.0-alpha.1.2",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "tag_name": "v1.0.0-rc.1",
                    "html_url": "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases/tag/v1.0.0-rc.1",
                },
            )
        ),
    )
    assert result["update_available"] is True


def test_html_to_plain_text_short_and_non_positive_max_chars() -> None:
    html = "<p>Hello <b>world</b></p>"
    assert privacy.html_to_plain_text(html, max_chars=1) == "H"
    assert privacy.html_to_plain_text(html, max_chars=2) == "He"
    assert privacy.html_to_plain_text(html, max_chars=3) == "Hel"
    assert privacy.html_to_plain_text(html, max_chars=4) == "H..."
    assert privacy.html_to_plain_text(html, max_chars=8) == "Hello..."
    assert privacy.html_to_plain_text(html, max_chars=11) == "Hello world"

    # Non-positive values retain the existing "no truncation" contract.
    assert privacy.html_to_plain_text(html, max_chars=0) == "Hello world"
    assert privacy.html_to_plain_text(html, max_chars=-1) == "Hello world"
    assert privacy.html_to_plain_text(html, max_chars=-100) == "Hello world"
    assert privacy.html_to_plain_text("short", max_chars=2) == "sh"
