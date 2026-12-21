"""Regression tests for Issue #15 CI: cross-version IPv4-mapped IPv6 formatting."""

from __future__ import annotations

import ipaddress

import pytest

from cityu_tronclass_mcp import http_server


@pytest.mark.parametrize(
    ("raw", "expected"),
    (
        ("::ffff:127.0.0.1", "::ffff:127.0.0.1"),
        ("::ffff:7f00:1", "::ffff:127.0.0.1"),
        ("::ffff:192.0.2.128", "::ffff:192.0.2.128"),
        ("::ffff:c000:0280", "::ffff:192.0.2.128"),
        ("2001:0db8:0:0:0:0:0:1", "2001:db8::1"),
        ("::1", "::1"),
        ("::", "::"),
        ("2001:db8:0:0:1:0:0:1", "2001:db8::1:0:0:1"),
    ),
)
def test_format_ipv6_address_is_stable_for_mapped_and_regular_addresses(
    raw: str,
    expected: str,
) -> None:
    assert http_server._format_ipv6_address(ipaddress.IPv6Address(raw)) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    (
        ("::ffff:7f00:1", "[::ffff:127.0.0.1]"),
        ("[::ffff:127.0.0.1]", "[::ffff:127.0.0.1]"),
        ("2001:0db8:0:0:0:0:0:1", "[2001:db8::1]"),
        ("[::1]", "[::1]"),
    ),
)
def test_canonical_host_literal_uses_cross_version_ipv6_formatter(
    raw: str,
    expected: str,
) -> None:
    assert http_server._canonical_host_literal(raw) == expected


@pytest.mark.parametrize(
    ("raw_authority", "expected_host", "expected_port"),
    (
        ("[::ffff:127.0.0.1]:8765", "[::ffff:127.0.0.1]", 8765),
        ("[::ffff:7f00:1]:8765", "[::ffff:127.0.0.1]", 8765),
        ("[::ffff:7f00:1]", "[::ffff:127.0.0.1]", None),
        ("[2001:0DB8:0:0:0:0:0:1]:8443", "[2001:db8::1]", 8443),
    ),
)
def test_parse_host_authority_uses_cross_version_ipv6_formatter(
    raw_authority: str,
    expected_host: str,
    expected_port: int | None,
) -> None:
    assert http_server._parse_host_authority(raw_authority) == (expected_host, expected_port)


def test_public_url_and_allowed_hosts_share_canonical_mapped_ipv6_form() -> None:
    parsed = http_server.parse_public_url("https://[::ffff:7f00:1]:8765")
    assert parsed is not None
    assert parsed.base_url == "https://[::ffff:127.0.0.1]:8765"

    bracketed = http_server._expand_host_patterns("[::ffff:7f00:1]:8765")
    assert len(bracketed) == 1
    assert bracketed[0].host == "[::ffff:127.0.0.1]"
    assert bracketed[0].port == 8765

    bare = http_server._expand_host_patterns("::ffff:7f00:1")
    assert len(bare) == 1
    assert bare[0].host == "[::ffff:127.0.0.1]"
    assert bare[0].port is None
