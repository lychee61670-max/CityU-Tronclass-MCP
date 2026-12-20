"""Regression tests for Issue #13 P2-05 public URL authority validation."""

from __future__ import annotations

from typing import Any

import pytest

from cityu_tronclass_mcp import cli, http_server
from cityu_tronclass_mcp.download_links import (
    _validate_public_base_url,
    validate_public_base_url,
)
from cityu_tronclass_mcp.errors import AppError

HTTP_TOKEN = "p2-05-public-url-test-token-123456"

INVALID_PUBLIC_URLS = (
    "https://bad_host.example.com",
    "https://*.example.com",
    "https://-bad.example.com",
    "https://bad-.example.com",
    "https://bad..example.com",
    "https://example.com.",
    "https://mcp.example.com:0",
    "https://mcp.example.com:65536",
    "https://mcp.example.com:abc",
    "https://mcp.example.com:",
    "https://user:pass@mcp.example.com",
    "https://@mcp.example.com",
    "https://mcp.example.com/path",
    "https://mcp.example.com//",
    "https://mcp.example.com?x=1",
    "https://mcp.example.com#frag",
    "https://mcp.example.com?",
    "https://mcp.example.com#",
    "https://mcp.example.com/;params",
    "https://mcp.example.com%2f.evil.com",
    "https://mcp.example.com\\@evil.com",
    "https://例子.测试",
    "ftp://mcp.example.com",
    "https://",
    "https:///mcp.example.com",
    "mcp.example.com",
    "//mcp.example.com",
)


@pytest.mark.parametrize("bad_url", INVALID_PUBLIC_URLS)
def test_p2_05_download_and_http_validators_reject_same_invalid_authority(
    bad_url: str,
) -> None:
    with pytest.raises(AppError) as download_error:
        validate_public_base_url(bad_url)
    assert download_error.value.code == "invalid_download_public_url"

    with pytest.raises(AppError) as internal_download_error:
        _validate_public_base_url(bad_url)
    assert internal_download_error.value.code == "invalid_download_public_url"

    with pytest.raises(AppError) as http_error:
        http_server._parse_public_url(bad_url, allow_insecure_http=False)
    assert http_error.value.code == "invalid_public_url"


@pytest.mark.parametrize(
    "plain_http_url",
    (
        "http://mcp.example.com",
        "http://mcp.example.com:8080",
        "http://192.168.1.10:8765",
    ),
)
def test_p2_05_non_loopback_http_requires_explicit_insecure_flag(
    plain_http_url: str,
) -> None:
    with pytest.raises(AppError) as download_error:
        validate_public_base_url(plain_http_url)
    assert download_error.value.code == "insecure_download_public_url"

    with pytest.raises(AppError) as http_error:
        http_server._parse_public_url(plain_http_url, allow_insecure_http=False)
    assert http_error.value.code == "insecure_public_url"

    assert validate_public_base_url(plain_http_url, allow_insecure_http=True) == plain_http_url
    parsed = http_server._parse_public_url(
        plain_http_url,
        allow_insecure_http=True,
    )
    assert parsed is not None
    assert f"{parsed[0]}://{parsed[1]}" + (f":{parsed[2]}" if parsed[2] is not None else "") == plain_http_url


@pytest.mark.parametrize(
    ("raw_url", "expected", "allow_insecure_http"),
    (
        ("https://mcp.example.com", "https://mcp.example.com", False),
        (" https://MCP.Example.COM:8443/ ", "https://mcp.example.com:8443", False),
        ("https://mcp.example.com:0443", "https://mcp.example.com:443", False),
        ("http://127.0.0.1:8765", "http://127.0.0.1:8765", False),
        ("http://localhost:8765/", "http://localhost:8765", False),
        ("http://127.0.0.2:8765", "http://127.0.0.2:8765", False),
        ("http://[::1]:8765", "http://[::1]:8765", False),
        (
            "https://[2001:DB8:0:0:0:0:0:1]:8443",
            "https://[2001:db8::1]:8443",
            False,
        ),
        (
            "https://[::ffff:127.0.0.1]:8765",
            "https://[::ffff:127.0.0.1]:8765",
            False,
        ),
        ("https://192.168.1.10:8443", "https://192.168.1.10:8443", False),
        ("http://192.168.1.10:8765", "http://192.168.1.10:8765", True),
        ("https://xn--bcher-kva.example", "https://xn--bcher-kva.example", False),
        ("https://myhost", "https://myhost", False),
    ),
)
def test_p2_05_valid_hosts_and_local_addresses_still_accepted(
    raw_url: str,
    expected: str,
    allow_insecure_http: bool,
) -> None:
    assert (
        validate_public_base_url(
            raw_url,
            allow_insecure_http=allow_insecure_http,
        )
        == expected
    )
    assert (
        _validate_public_base_url(
            raw_url,
            allow_insecure_http=allow_insecure_http,
        )
        == expected
    )
    parsed = http_server.parse_public_url(
        raw_url,
        allow_insecure_http=allow_insecure_http,
    )
    assert parsed is not None
    assert parsed.base_url == expected


def test_p2_05_empty_public_url_remains_optional() -> None:
    assert validate_public_base_url("") == ""
    assert validate_public_base_url("   ") == ""
    assert http_server.parse_public_url("") is None
    assert http_server._parse_public_url("   ", allow_insecure_http=False) is None


@pytest.mark.parametrize(
    "bad_url",
    (
        "https://bad_host.example.com",
        "https://*.example.com",
        "https://mcp.example.com:0",
        "https://user:pass@mcp.example.com",
        "https://mcp.example.com/path",
    ),
)
def test_p2_05_build_http_app_rejects_invalid_public_url(bad_url: str) -> None:
    with pytest.raises(AppError) as exc:
        http_server.build_authenticated_http_app(
            object(),
            host="127.0.0.1",
            auth_token=HTTP_TOKEN,
            public_url=bad_url,
        )
    assert exc.value.code == "invalid_public_url"


@pytest.mark.parametrize(
    "bad_url",
    (
        "https://bad_host.example.com",
        "https://*.example.com",
        "https://mcp.example.com/path",
        "https://mcp.example.com:0",
        "https://user:pass@mcp.example.com",
    ),
)
def test_p2_05_cli_gracefully_degrades_invalid_public_url_without_crashing(
    bad_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured_build: dict[str, Any] = {}
    captured_http: dict[str, Any] = {}

    monkeypatch.setattr(
        cli,
        "build_server",
        lambda **kwargs: (captured_build.update(kwargs), object())[1],
    )
    monkeypatch.setattr(
        cli,
        "build_authenticated_http_app",
        lambda _server, **kwargs: (captured_http.update(kwargs), object())[1],
    )
    monkeypatch.setattr("uvicorn.run", lambda *_args, **_kwargs: None)

    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--public-url",
            bad_url,
        ]
    )

    assert rc == 0
    assert captured_build["download_base_url"] == ""
    assert captured_http["public_url"] == ""
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "已拒絕 --public-url" in captured.err


def test_p2_05_cli_passes_canonical_valid_public_url_to_both_components(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured_build: dict[str, Any] = {}
    captured_http: dict[str, Any] = {}

    monkeypatch.setattr(
        cli,
        "build_server",
        lambda **kwargs: (captured_build.update(kwargs), object())[1],
    )
    monkeypatch.setattr(
        cli,
        "build_authenticated_http_app",
        lambda _server, **kwargs: (captured_http.update(kwargs), object())[1],
    )
    monkeypatch.setattr("uvicorn.run", lambda *_args, **_kwargs: None)

    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--public-url",
            "https://MCP.Example.COM:8443/",
        ]
    )

    assert rc == 0
    assert captured_build["download_base_url"] == "https://mcp.example.com:8443"
    assert captured_http["public_url"] == "https://mcp.example.com:8443"
    assert capsys.readouterr().err == ""
