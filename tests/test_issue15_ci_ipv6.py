"""Regression tests for Issue #15 CI: cross-version IPv4-mapped IPv6 formatting."""

from __future__ import annotations

import ipaddress
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from cityu_tronclass_mcp import http_server
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionVault

TOKEN = "issue15-mapped-loopback-http-token-123456"
INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1.0"},
    },
}


def _mapped_loopback_headers(host_header: str, origin: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Host": host_header,
        "Origin": origin,
    }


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


@pytest.mark.parametrize(
    "host",
    (
        "localhost",
        "127.0.0.1",
        "127.0.0.2",
        "127.255.255.254",
        "::1",
        "[::1]",
        "::ffff:127.0.0.1",
        "[::ffff:127.0.0.1]",
        " [::ffff:127.0.0.1] ",
        "::ffff:7f00:1",
        "[::ffff:7f00:1]",
        "::FFFF:7F00:0001",
        "::ffff:127.0.0.2",
        "::ffff:7f01:0101",
    ),
)
def test_is_loopback_host_accepts_loopback_and_ipv4_mapped_loopback(host: str) -> None:
    assert http_server.is_loopback_host(host) is True


@pytest.mark.parametrize(
    "host",
    (
        "192.0.2.1",
        "8.8.8.8",
        "10.0.0.1",
        "::ffff:192.0.2.1",
        "[::ffff:192.0.2.1]",
        " [::ffff:192.0.2.1] ",
        "::ffff:c000:0201",
        "::ffff:8.8.8.8",
        "2001:db8::1",
        "2001:4860:4860::8888",
        "[2001:db8::1]",
        "",
        "not-an-ip",
    ),
)
def test_is_loopback_host_rejects_public_and_invalid_hosts(host: str) -> None:
    assert http_server.is_loopback_host(host) is False


@pytest.mark.parametrize(
    ("host", "expected"),
    (
        ("0.0.0.0", True),
        ("::", True),
        ("[::]", True),
        ("::ffff:0.0.0.0", True),
        ("[::ffff:0.0.0.0]", True),
        ("::ffff:0:0", True),
        ("127.0.0.1", False),
        ("::1", False),
        ("::ffff:127.0.0.1", False),
        ("::ffff:192.0.2.1", False),
        ("192.0.2.1", False),
    ),
)
def test_is_unspecified_host_handles_ipv4_mapped_consistently(host: str, expected: bool) -> None:
    assert http_server._is_unspecified_host(host) is expected


@pytest.mark.parametrize(
    ("bind_host", "host_header", "origin"),
    (
        (
            "::ffff:127.0.0.1",
            "[::ffff:127.0.0.1]:8765",
            "http://[::ffff:127.0.0.1]:8765",
        ),
        (
            " [::ffff:127.0.0.1] ",
            "[::ffff:7f00:1]:8765",
            "http://[::ffff:7f00:1]:8765",
        ),
    ),
)
def test_mapped_loopback_bind_is_not_rejected_as_remote_http(
    isolated_env: Path,
    bind_host: str,
    host_header: str,
    origin: str,
) -> None:
    paths = resolve_paths()
    srv = build_server(paths=paths, vault=SessionVault(paths))
    app = http_server.build_authenticated_http_app(
        srv,
        host=bind_host,
        auth_token=TOKEN,
    )
    headers = _mapped_loopback_headers(host_header, origin)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.post("/mcp", headers=headers, json=INIT_BODY)
        assert response.status_code == 200


@pytest.mark.parametrize("bind_host", ("::ffff:192.0.2.1", "[::ffff:c000:0201]", "2001:db8::1"))
def test_mapped_public_bind_is_still_rejected(isolated_env: Path, bind_host: str) -> None:
    paths = resolve_paths()
    srv = build_server(paths=paths, vault=SessionVault(paths))
    with pytest.raises(AppError) as exc_info:
        http_server.build_authenticated_http_app(srv, host=bind_host, auth_token=TOKEN)
    assert exc_info.value.code == "remote_http_forbidden"
