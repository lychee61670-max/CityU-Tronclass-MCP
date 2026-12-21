"""Residual regression tests for P2-08 (blank Location), P2-17 (ticket ties), P2-25 (short AJAX page)."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    stream_download_verified,
)
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_base import (
    JS_REDIRECT_STUB_MAX_CHARS,
    UrpBaseClient,
    looks_like_login_html,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST),
                StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST),
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _session_cookies() -> httpx.Cookies:
    record = SessionRecord(
        cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
        auth_method="browser_sso",
    )
    return build_valid_cookies(record, allowed_hosts=[config.TRONCLASS_HOST])


def test_p2_08_whitespace_location_counts_as_missing_for_get_raw_and_urp() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(302, headers={"Location": "   "})

    client = TronClassHttpClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    response = client.get_raw("/cached-page", max_hops=3)
    assert response.status_code == 302
    assert response.url.path == "/cached-page"
    assert requested == ["/cached-page"]

    requested.clear()
    urp_client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with urp_client._session_client() as http, pytest.raises(AppError) as err:
        urp_client._follow_urp_url(http, f"https://{config.URP_HOST}/cached-page", max_hops=3)

    assert err.value.code == "urp_fetch_failed"
    assert requested == ["/cached-page"]


def test_p2_08_whitespace_location_in_stream_download_raises_fetch_error(
    tmp_path: Path,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "   "})

    destination = tmp_path / "course-file.bin"
    with pytest.raises(AppError) as err:
        stream_download_verified(
            f"https://{config.TRONCLASS_HOST}/file",
            destination,
            allowed_hosts={config.TRONCLASS_HOST},
            max_bytes=1024,
            cookies=_session_cookies(),
            transport=httpx.MockTransport(handler),
            fetch_error_code="custom_download_error",
            expect_pdf=False,
        )

    assert err.value.code == "custom_download_error"
    assert not destination.exists()
    assert not list(tmp_path.glob("*.part"))


def _make_broker(
    vault: SessionVault,
    tmp_path: Path,
    *,
    max_pending: int,
    now: list[float],
) -> DownloadLinkBroker:
    http_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    return DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        max_pending=max_pending,
        ttl_seconds=15,
        clock=lambda: now[0],
    )


def test_p2_17_equal_expiry_duplicate_overflow_keeps_newest_tickets(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = _seed_vault()
    now = [1000.0]
    broker = _make_broker(vault, tmp_path, max_pending=2, now=now)
    try:
        tokens: list[str] = []
        for _ in range(4):
            issued = broker.issue(upload_id=7, course_id=5, filename="slides.pdf")
            tokens.append(urlparse(issued["download_url"]).path.rsplit("/", 1)[-1])

        for stale_token in tokens[:2]:
            with pytest.raises(AppError) as exc_info:
                broker.consume(stale_token)
            assert exc_info.value.code == "download_ticket_invalid"

        assert broker.consume(tokens[2]).upload_id == 7
        assert broker.consume(tokens[3]).upload_id == 7
    finally:
        broker.close()


def test_p2_17_equal_expiry_compaction_keeps_newest_duplicate_for_other_resource(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = _seed_vault()
    now = [1000.0]
    broker = _make_broker(vault, tmp_path, max_pending=3, now=now)
    try:
        duplicate_tokens: list[str] = []
        for _ in range(4):
            issued = broker.issue(upload_id=7, course_id=5, filename="slides.pdf")
            duplicate_tokens.append(urlparse(issued["download_url"]).path.rsplit("/", 1)[-1])
        other = broker.issue(upload_id=8, course_id=5, filename="notes.pdf")
        other_token = urlparse(other["download_url"]).path.rsplit("/", 1)[-1]

        for stale_token in duplicate_tokens[:3]:
            with pytest.raises(AppError) as exc_info:
                broker.consume(stale_token)
            assert exc_info.value.code == "download_ticket_invalid"

        assert broker.consume(duplicate_tokens[3]).upload_id == 7
        assert broker.consume(other_token).upload_id == 8
    finally:
        broker.close()


def test_p2_25_short_ajax_401_error_handler_page_is_not_login() -> None:
    html = (
        "<html><head><title>URP Services</title><script>"
        "function handleAjaxError(xhr) {"
        "  if (xhr.status === 401) {"
        "    window.location.href = "
        "'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
        "  }"
        "}"
        "</script></head><body><h1>My Applications</h1></body></html>"
    )
    assert len(html) < JS_REDIRECT_STUB_MAX_CHARS
    assert looks_like_login_html(html, "https://urp.cityu.edu.mo/ican/workflow/my") is False

    response = httpx.Response(
        200,
        text=html,
        request=httpx.Request("GET", "https://urp.cityu.edu.mo/ican/workflow/my"),
    )
    assert UrpBaseClient._looks_like_login_response(response) is False


def test_p2_25_short_top_level_script_redirect_still_detected() -> None:
    html = (
        "<html><head><script>"
        "window.location.href = "
        "'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
        "</script></head><body>Redirecting...</body></html>"
    )
    assert len(html) < JS_REDIRECT_STUB_MAX_CHARS
    assert looks_like_login_html(html, "https://urp.cityu.edu.mo/ican/workflow/my") is True
