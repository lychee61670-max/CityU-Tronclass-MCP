"""Offline tests for CDP browser login cookie filtering and browser discovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from cityu_tronclass_mcp.browser_login import filter_allowed_cdp_cookies, find_system_browser
from cityu_tronclass_mcp.errors import AppError


def test_filter_allowed_cdp_cookies_drops_microsoft_and_external_domains() -> None:
    raw = [
        {"name": "session", "value": "tc-1", "domain": "tronclass.cityu.edu.mo", "path": "/", "expires": 1900000000},
        {"name": "ASP.NET_SessionId", "value": "urp-1", "domain": "urp.cityu.edu.mo", "path": "/"},
        {"name": "KEYCLOAK_SESSION", "value": "kc-1", "domain": "tcidentity.cityu.edu.mo", "path": "/auth/"},
        {"name": "ESTSAUTH", "value": "ms-secret", "domain": ".login.microsoftonline.com", "path": "/"},
        {"name": "_ga", "value": "ga-1", "domain": ".google-analytics.com", "path": "/"},
        {"name": "empty", "value": "", "domain": "tronclass.cityu.edu.mo", "path": "/"},
    ]
    filtered = filter_allowed_cdp_cookies(raw)
    assert [(c.name, c.domain, c.value) for c in filtered] == [
        ("session", "tronclass.cityu.edu.mo", "tc-1"),
        ("ASP.NET_SessionId", "urp.cityu.edu.mo", "urp-1"),
        ("KEYCLOAK_SESSION", "tcidentity.cityu.edu.mo", "kc-1"),
    ]
    assert filtered[0].expires == 1900000000


def test_find_system_browser_override(tmp_path: Path) -> None:
    fake = tmp_path / "msedge.exe"
    fake.write_bytes(b"")
    assert find_system_browser(str(fake)) == fake

    with pytest.raises(AppError) as exc_info:
        find_system_browser(str(tmp_path / "missing.exe"))
    assert exc_info.value.code == "browser_not_found"
