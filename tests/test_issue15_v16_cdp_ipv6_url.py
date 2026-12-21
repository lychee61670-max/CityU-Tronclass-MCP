"""Regression tests for Issue #15 V-16: malformed IPv6 CDP URL handling."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp import browser_login, config
from cityu_tronclass_mcp.errors import AppError

_MALFORMED_IPV6_URLS = [
    "https://[bad]/x",
    "https://[bad]:443/x",
    "https://[invalid-ipv6]/login",
    "https://[::zz]/x",
    "https://[bad",
]


@pytest.mark.parametrize("url", _MALFORMED_IPV6_URLS)
def test_v16_malformed_ipv6_urls_return_false_from_cdp_predicates(url: str) -> None:
    assert browser_login._is_expected_auth_or_app_page(url) is False
    assert browser_login._is_login_complete_tronclass_url(url) is False
    assert browser_login._is_allowed_cdp_tab_url(url) is False


@pytest.mark.parametrize("url", _MALFORMED_IPV6_URLS)
def test_v16_validate_cdp_pages_reports_unexpected_target_with_url_fallback(
    url: str,
) -> None:
    with pytest.raises(AppError) as exc_info:
        browser_login._validate_cdp_pages([{"url": url}])

    err = exc_info.value
    assert err.code == "unexpected_browser_target"
    assert err.message == f"偵測到登入瀏覽器開啟非預期頁面（{url}），為保護會話已中止。"


def test_v16_hostname_value_error_is_handled_with_url_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BadHostnameParsedURL:
        scheme = "https"
        netloc = "[bad]"
        path = "/x"

        @property
        def hostname(self) -> str:
            raise ValueError("invalid IPv6 host")

    monkeypatch.setattr(browser_login, "urlparse", lambda _url: _BadHostnameParsedURL())

    url = "https://[bad]/x"
    assert browser_login._is_expected_auth_or_app_page(url) is False
    assert browser_login._is_allowed_cdp_tab_url(url) is False
    with pytest.raises(AppError) as exc_info:
        browser_login._validate_cdp_pages([{"url": url}])
    assert exc_info.value.code == "unexpected_browser_target"
    assert f"（{url}）" in exc_info.value.message


def test_v16_only_value_error_is_suppressed(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_urlparse(_url: str) -> object:
        raise RuntimeError("unexpected parser failure")

    monkeypatch.setattr(browser_login, "urlparse", broken_urlparse)

    url = f"{config.BASE_URL}/user/index"
    with pytest.raises(RuntimeError, match="unexpected parser failure"):
        browser_login._is_expected_auth_or_app_page(url)
    with pytest.raises(RuntimeError, match="unexpected parser failure"):
        browser_login._is_login_complete_tronclass_url(url)
    with pytest.raises(RuntimeError, match="unexpected parser failure"):
        browser_login._is_allowed_cdp_tab_url(url)


def test_v16_existing_cdp_whitelist_and_completion_semantics_preserved() -> None:
    for url in (
        "about:blank",
        "brave://settings",
        "chrome-extension://abc/popup.html",
        f"https://{config.PRIMO_HOST}/discovery/account",
        f"https://{config.LIBRARY_CAS_HOST}/cas/login",
        "https://cityu.edu.mo/",
        "https://www.cityu.edu.mo/",
        f"https://{config.TRONCLASS_HOST}/user/index",
        f"https://{config.IDENTITY_HOST}/auth/realms/cityu",
        "https://login.microsoftonline.com/common/oauth2/authorize",
        "https://login.live.com/oauth20_authorize.srf",
    ):
        assert browser_login._is_allowed_cdp_tab_url(url) is True

    assert browser_login._is_allowed_cdp_tab_url("https://evil.example/steal") is False
    assert browser_login._is_expected_auth_or_app_page(f"https://{config.URP_HOST}/") is True
    assert browser_login._is_expected_auth_or_app_page("https://evil.example/") is False
    assert browser_login._is_login_complete_tronclass_url(f"{config.BASE_URL}/user/index") is True
    assert (
        browser_login._is_login_complete_tronclass_url(
            f"{config.BASE_URL}/user/profile?tab=courses"
        )
        is True
    )
    assert browser_login._is_login_complete_tronclass_url(f"{config.BASE_URL}/user/login") is False
    assert browser_login._is_login_complete_tronclass_url(f"{config.BASE_URL}/user/logout") is False
