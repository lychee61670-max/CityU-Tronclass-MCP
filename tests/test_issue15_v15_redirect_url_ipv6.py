"""Regression tests for Issue #15 V-15: malformed IPv6 redirect URL handling."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp import http_client
from cityu_tronclass_mcp.http_client import is_login_redirect_url, is_logout_redirect_url


@pytest.mark.parametrize(
    "url",
    [
        "https://[invalid-ipv6]/login",
        "https://[invalid-ipv6]/logout",
        "https://[bad]/x",
        "https://[your-host]:8080/api",
        "https://[not-an-ip]/user/login",
        "https://[::zz]/login",
    ],
)
def test_v15_malformed_ipv6_redirect_urls_return_false(url: str) -> None:
    assert is_login_redirect_url(url) is False
    assert is_logout_redirect_url(url) is False


def test_v15_valid_ipv6_login_path_is_still_login_redirect() -> None:
    assert is_login_redirect_url("https://[::1]/login") is True
    assert is_logout_redirect_url("https://[::1]/login") is False


@pytest.mark.parametrize(
    ("url", "expected_login", "expected_logout"),
    [
        (
            "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/logout",
            False,
            True,
        ),
        (
            "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/openid-connect/logout"
            "?post_logout_redirect_uri=https%3A%2F%2Furp.cityu.edu.mo%2Flogin",
            False,
            True,
        ),
        ("https://tcidentity.cityu.edu.mo/auth/realms/cityu", True, False),
        (
            "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login"
            "?service=https%3A%2F%2Furp.cityu.edu.mo%2F",
            True,
            False,
        ),
        ("https://tronclass.cityu.edu.mo/login?next=%2Fuser%2Findex", True, False),
        ("https://login.microsoftonline.com/common/oauth2/authorize", True, False),
        ("https://login.microsoftonline.com/common/oauth2/v2.0/logout", False, True),
        ("https://tcmedia.cityu.edu.mo/files/login_system_design.pdf", False, False),
        ("https://tcmedia.cityu.edu.mo/login", True, False),
        ("https://tronclass.cityu.edu.mo/api/docs?from=login", False, False),
    ],
)
def test_v15_existing_redirect_url_behaviour_preserved(
    url: str,
    expected_login: bool,
    expected_logout: bool,
) -> None:
    assert is_login_redirect_url(url) is expected_login
    assert is_logout_redirect_url(url) is expected_logout


def test_v15_only_value_error_is_suppressed(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_urlparse(_url: str):
        raise RuntimeError("unexpected parser failure")

    monkeypatch.setattr(http_client, "urlparse", broken_urlparse)

    with pytest.raises(RuntimeError, match="unexpected parser failure"):
        is_logout_redirect_url("https://tronclass.cityu.edu.mo/login")
    with pytest.raises(RuntimeError, match="unexpected parser failure"):
        is_login_redirect_url("https://tronclass.cityu.edu.mo/login")


def test_v15_browser_login_composition_gets_boolean_false() -> None:
    # browser_login._is_login_complete_tronclass_url returns `not is_login_redirect_url(...)`.
    result = not is_login_redirect_url("https://[invalid-ipv6]/login")
    assert result is True
