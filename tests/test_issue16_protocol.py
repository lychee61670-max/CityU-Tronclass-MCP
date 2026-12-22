"""Regression tests for Issue #16 server/protocol findings and Issue #12 P2-1."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import confirmation, diagnostics, http_server
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import _scrub_debug_text, build_server
from cityu_tronclass_mcp.vault import SessionVault

HTTP_TOKEN = "issue16-protocol-test-token-123456"
DEFAULT_RELEASE_URL = (
    "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases"
)


@pytest.mark.parametrize(
    "host",
    (
        "::1%lo0",
        "[::1%lo0]",
        "[::1%25lo0]",
        "fe80::1%eth0",
        "::ffff:127.0.0.1%lo0",
        "[::ffff:127.0.0.1%eth0]",
    ),
)
def test_srv03_is_loopback_host_rejects_ipv6_scope_id(host: str) -> None:
    assert http_server.is_loopback_host(host) is False


@pytest.mark.parametrize(
    "host",
    (
        "::1",
        "[::1]",
        "::ffff:127.0.0.1",
        "[::ffff:127.0.0.1]",
        "127.0.0.1",
        "localhost",
    ),
)
def test_srv03_valid_loopback_hosts_still_pass(host: str) -> None:
    assert http_server.is_loopback_host(host) is True


@pytest.mark.parametrize(
    "entry",
    (
        "[::1%lo0]:8765",
        "::1%lo0",
        "[::ffff:127.0.0.1%lo0]:8765",
        "[::1%25lo0]",
    ),
)
def test_srv03_expand_host_patterns_rejects_ipv6_scope_id(entry: str) -> None:
    with pytest.raises(AppError) as exc:
        http_server._expand_host_patterns(entry)
    assert exc.value.code == "invalid_allowed_hosts"


@pytest.mark.parametrize(
    "authority",
    (
        "[::1%lo0]:8765",
        "::1%lo0",
        "[::ffff:127.0.0.1%lo0]:8765",
    ),
)
def test_srv03_parse_host_authority_rejects_ipv6_scope_id(authority: str) -> None:
    assert http_server._parse_host_authority(authority) is None


def test_srv03_valid_ipv6_authorities_and_public_urls_still_parse() -> None:
    assert http_server._parse_host_authority("[::1]:8765") == ("[::1]", 8765)
    assert http_server._parse_host_authority("[::ffff:127.0.0.1]:8765") == (
        "[::ffff:127.0.0.1]",
        8765,
    )
    parsed_v6 = http_server.parse_public_url("https://[::1]:8765")
    assert parsed_v6 is not None
    assert parsed_v6.base_url == "https://[::1]:8765"
    parsed_mapped = http_server.parse_public_url("http://[::ffff:127.0.0.1]:8765")
    assert parsed_mapped is not None
    assert parsed_mapped.base_url == "http://[::ffff:127.0.0.1]:8765"


@pytest.mark.parametrize(
    "public_url",
    (
        "https://[::1%lo0]:8765",
        "https://[::1%25lo0]:8765",
        "http://[::ffff:127.0.0.1%lo0]:8765",
    ),
)
def test_srv03_public_url_rejects_ipv6_scope_id(public_url: str) -> None:
    with pytest.raises(AppError) as exc:
        http_server.parse_public_url(public_url)
    assert exc.value.code == "invalid_public_url"


@pytest.mark.parametrize("host", ("::1%lo0", "[::1%lo0]", "::ffff:127.0.0.1%lo0"))
def test_srv03_build_http_app_rejects_scoped_bind_host(
    isolated_env: Path,
    host: str,
) -> None:
    paths = resolve_paths()
    srv = build_server(paths=paths, vault=SessionVault(paths))
    with pytest.raises(AppError) as exc:
        http_server.build_authenticated_http_app(srv, host=host, auth_token=HTTP_TOKEN)
    assert exc.value.code == "invalid_host"


@pytest.mark.parametrize("host", ("::1", "::ffff:127.0.0.1"))
def test_srv03_valid_ipv6_loopback_bind_still_builds(
    isolated_env: Path,
    host: str,
) -> None:
    paths = resolve_paths()
    srv = build_server(paths=paths, vault=SessionVault(paths))
    app = http_server.build_authenticated_http_app(srv, host=host, auth_token=HTTP_TOKEN)
    assert app is not None


@pytest.mark.parametrize(
    "html_url",
    (
        "https://[bad/repo",
        "https://github.com:bad/repo",
        "https://github.com:99999/repo",
        "https://github.com:443/repo",
        "http://github.com/lychee61670-max/CityU-Tronclass-MCP/releases",
        "https://evil.example.com/lychee61670-max/CityU-Tronclass-MCP/releases",
        "javascript:alert(1)",
    ),
)
def test_srv04_malformed_or_untrusted_release_url_falls_back(html_url: str) -> None:
    result = diagnostics.check_latest_release(
        current_version="0.9.4.4",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={"tag_name": "v0.9.5", "html_url": html_url},
            )
        ),
    )
    assert result["release_url"] == DEFAULT_RELEASE_URL


def test_srv04_valid_github_release_url_is_preserved() -> None:
    html_url = "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases/tag/v0.9.5"
    result = diagnostics.check_latest_release(
        current_version="0.9.4.4",
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={"tag_name": "v0.9.5", "html_url": html_url},
            )
        ),
    )
    assert result["release_url"] == html_url


def test_srv05_fingerprint_encodes_lone_surrogates() -> None:
    payload = '{"loan_id":"\ud800"}'
    expected = hashlib.sha256(
        f"renew_library_loans\0{payload}".encode("utf-8", errors="surrogatepass")
    ).hexdigest()
    assert confirmation._fingerprint("renew_library_loans", payload) == expected


def test_srv05_confirmation_store_handles_lone_surrogates() -> None:
    store = confirmation.ConfirmationStore()
    payload = '{"loan_id":"\ud800"}'
    issued = store.issue(
        "renew_library_loans",
        payload,
        precheck_payload="ok",
    )
    token = issued["confirmation_token"]
    store.ensure_present(
        token,
        "renew_library_loans",
        precheck_payload="ok",
    )
    with pytest.raises(AppError) as mismatch:
        store.ensure_present(
            token,
            "renew_library_loans",
            precheck_payload='{"loan_id":"\udfff"}',
        )
    assert mismatch.value.code == "confirmation_mismatch"
    store.consume(token, "renew_library_loans", payload)
    with pytest.raises(AppError) as replay:
        store.consume(token, "renew_library_loans", payload)
    assert replay.value.code == "confirmation_invalid"


@pytest.mark.parametrize(
    ("text", "secret"),
    (
        ("{'token': b'secret123'}", "secret123"),
        ('{"token": b"double-secret"}', "double-secret"),
        ("{b'cookie': b'dict-cookie-secret'}", "dict-cookie-secret"),
        ("[(b'cookie', b'session=secret123')]", "session=secret123"),
        ("[(b'authorization', b'Bearer header-secret')]", "header-secret"),
        ("passphrase=mysecret123 passwd=mysecret456", "mysecret123"),
        ("passphrase=mysecret123 passwd=mysecret456", "mysecret456"),
        ("passwd: colon-secret", "colon-secret"),
        ("token=b'unquoted-bytes-secret'", "unquoted-bytes-secret"),
    ),
)
def test_srv08_debug_scrubber_redacts_bytes_tuples_and_passwords(
    text: str,
    secret: str,
) -> None:
    scrubbed = _scrub_debug_text(text)
    assert secret not in scrubbed
    assert "<redacted>" in scrubbed


def test_srv08_debug_scrubber_keeps_ordinary_words_and_existing_coverage() -> None:
    ordinary = "design=keep-visible signal=also-visible pass=keep-visible bypass=keep-visible"
    assert _scrub_debug_text(ordinary) == ordinary

    text = (
        "Authorization: Bearer bearer-secret "
        "{'Cookie': 'session=abc; csrf=xyz'} "
        "https://127.0.0.1:8765/downloads/SECRET-TICKET"
    )
    scrubbed = _scrub_debug_text(text)
    for secret in ("bearer-secret", "session=abc", "csrf=xyz", "SECRET-TICKET"):
        assert secret not in scrubbed


def test_xm01_prerelease_identifier_handles_unicode_digits() -> None:
    assert diagnostics._prerelease_identifier_key("²") == (1, "²")
    assert diagnostics._prerelease_identifier_key("١") == (1, "١")
    assert diagnostics._prerelease_identifier_key("12") == (0, 12)
    assert diagnostics._semver_sort_key("1.0.0-alpha.²") == diagnostics._semver_sort_key(
        "not-a-version"
    )


def test_p2_1_tool_results_omit_structured_content(isolated_env: Path) -> None:
    server = build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))
    tools = asyncio.run(server.list_tools())
    assert all(
        "outputSchema" not in tool.model_dump(by_alias=True, exclude_none=True)
        for tool in tools
    )

    success = asyncio.run(server.call_tool("get_capabilities", {}))
    assert success.is_error is False
    assert success.structured_content is None
    assert len(success.content) == 1
    assert success.content[0].type == "text"
    success_payload = json.loads(success.content[0].text)
    assert success_payload["ok"] is True

    error = asyncio.run(server.call_tool("list_semesters", {}))
    assert error.is_error is True
    assert error.structured_content is None
    assert len(error.content) == 1
    assert error.content[0].type == "text"
    error_payload = json.loads(error.content[0].text)
    assert error_payload["ok"] is False
    assert error_payload["error"]["code"] == "not_authenticated"


def test_p2_1_to_call_result_structured_content_contract() -> None:
    default_result = server_mod._to_call_result({"ok": True}, is_error=False)
    assert default_result.structured_content is None
    assert json.loads(default_result.content[0].text) == {"ok": True}

    structured_result = server_mod._to_call_result(
        {"ok": True},
        is_error=False,
        structured_output=True,
    )
    assert structured_result.structured_content == {"ok": True}

    error_result = server_mod._to_call_result(
        {"ok": False, "error": {"code": "boom"}},
        is_error=True,
        structured_output=True,
    )
    assert error_result.structured_content is None
    assert json.loads(error_result.content[0].text)["error"]["code"] == "boom"


@pytest.mark.parametrize(
    ("raw", "secret_suffix"),
    [
        ('{"password": "foo\\"bar"}', 'bar"}'),
        ('{"token": "sec\\"ret"}', 'ret"}'),
        ("password='a\\'b'", "b'"),
        ('{\\"password\\": \\"foo\\\\\\"bar\\"}', 'bar\\"}'),
    ],
)
def test_srv08_debug_scrub_handles_escaped_quotes(raw: str, secret_suffix: str) -> None:
    scrubbed = _scrub_debug_text(raw)
    assert secret_suffix not in scrubbed
    assert "<redacted>" in scrubbed
