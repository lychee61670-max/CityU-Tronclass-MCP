"""Regression tests for Issue #13 P2-08 redirect and download auth handling."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    stream_download_verified,
)
from cityu_tronclass_mcp.urp_base import UrpBaseClient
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


@pytest.mark.parametrize("status_code", [300, 304])
def test_p2_08_get_raw_returns_3xx_without_location_as_final_response(
    status_code: int,
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(status_code, headers={"X-Terminal-Response": "yes"})

    client = TronClassHttpClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    response = client.get_raw("/cached-page", max_hops=3)

    assert response.status_code == status_code
    assert response.headers["x-terminal-response"] == "yes"
    assert response.url.path == "/cached-page"
    assert len(requested) == 1


def test_p2_08_get_raw_still_reports_too_many_redirects_for_real_redirect_chain() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(302, headers={"Location": f"/hop{len(requested)}"})

    client = TronClassHttpClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(AppError) as err:
        client.get_raw("/start", max_hops=2)

    assert err.value.code == "too_many_redirects"
    assert requested == ["/start", "/hop1"]


@pytest.mark.parametrize("status_code", [300, 304])
def test_p2_08_follow_urp_url_reports_fetch_failed_for_3xx_without_location(
    status_code: int,
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(status_code)

    client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._follow_urp_url(http, f"https://{config.URP_HOST}/cached-page")

    assert err.value.code == "urp_fetch_failed"
    assert requested == ["/cached-page"]


def test_p2_08_follow_urp_url_still_reports_too_many_redirects_for_redirect_loop() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(302, headers={"Location": f"/loop{len(requested)}"})

    client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._follow_urp_url(http, f"https://{config.URP_HOST}/start", max_hops=2)

    assert err.value.code == "too_many_redirects"
    assert requested == ["/start", "/loop1"]


@pytest.mark.parametrize("status_code", [401, 403])
def test_p2_08_stream_download_with_cookies_maps_401_403_to_not_authenticated(
    tmp_path: Path,
    status_code: int,
) -> None:
    seen_cookie_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookie_headers.append(request.headers.get("cookie"))
        return httpx.Response(status_code, text="session expired")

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

    assert err.value.code == "not_authenticated"
    assert seen_cookie_headers and seen_cookie_headers[0] is not None
    assert "session=tc" in seen_cookie_headers[0]
    assert not destination.exists()
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("status_code", [401, 403])
@pytest.mark.parametrize("cookies", [None, httpx.Cookies()])
def test_p2_08_stream_download_without_cookies_keeps_fetch_error_semantics(
    tmp_path: Path,
    status_code: int,
    cookies: httpx.Cookies | None,
) -> None:
    requested_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_cookies.append(request.headers.get("cookie"))
        return httpx.Response(status_code, text="object storage denied")

    destination = tmp_path / "object.bin"
    with pytest.raises(AppError) as err:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/object",
            destination,
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024,
            cookies=cookies,
            transport=httpx.MockTransport(handler),
            fetch_error_code="download_failed",
            expect_pdf=False,
        )

    assert err.value.code == "download_failed"
    assert requested_cookies == [None]
    assert not destination.exists()
    assert not list(tmp_path.glob("*.part"))


def test_p2_08_stream_download_with_cookies_keeps_other_fetch_errors(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="missing")

    destination = tmp_path / "missing.bin"
    with pytest.raises(AppError) as err:
        stream_download_verified(
            f"https://{config.TRONCLASS_HOST}/missing",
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
