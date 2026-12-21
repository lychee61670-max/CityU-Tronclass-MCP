"""Acceptance regressions for deterministic CDP cookie merging."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from cityu_tronclass_mcp import browser_login, config, library_login
from cityu_tronclass_mcp.http_client import build_valid_cookies
from cityu_tronclass_mcp.vault import SessionRecord

HOST = config.TRONCLASS_HOST


def _host_and_domain_cookies(host: str, name: str) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "value": "HOST-ONLY",
            "domain": host,
            "hostOnly": True,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "session": True,
        },
        {
            "name": name,
            "value": "DOMAIN-SCOPED",
            "domain": f".{host}",
            "hostOnly": False,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "session": True,
        },
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_filter_allowed_cdp_cookies_dedups_host_and_domain_in_both_orders(
    reverse: bool,
) -> None:
    raw = _host_and_domain_cookies(HOST, "session")
    if reverse:
        raw.reverse()

    filtered = browser_login.filter_allowed_cdp_cookies(raw)

    assert len(filtered) == 1
    assert filtered[0].name == "session"
    assert filtered[0].value == "HOST-ONLY"
    assert filtered[0].domain == HOST

    jar_cookie = next(
        iter(build_valid_cookies(SessionRecord(cookies=filtered, auth_method="browser_sso")).jar)
    )
    assert jar_cookie.domain == HOST
    assert jar_cookie.domain_specified is False
    assert jar_cookie.domain_initial_dot is False


@pytest.mark.parametrize("reverse", [False, True])
def test_filter_allowed_cdp_cookies_filters_expired_duplicates_and_preserves_domain_scope(
    reverse: bool,
) -> None:
    now = int(time.time())
    raw = [
        {
            "name": "session",
            "value": "expired-host",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "expires": now - 10,
        },
        {
            "name": "session",
            "value": "fresh-domain",
            "domain": f".{HOST}",
            "hostOnly": False,
            "path": "/",
            "expires": now + 1000,
        },
        {
            "name": "session",
            "value": "tombstone",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "expires": 0,
            "session": False,
        },
    ]
    if reverse:
        raw.reverse()

    filtered = browser_login.filter_allowed_cdp_cookies(raw)

    assert [(cookie.value, cookie.domain) for cookie in filtered] == [("fresh-domain", f".{HOST}")]
    jar_cookie = next(
        iter(build_valid_cookies(SessionRecord(cookies=filtered, auth_method="browser_sso")).jar)
    )
    assert jar_cookie.domain_specified is True
    assert jar_cookie.domain_initial_dot is True


@pytest.mark.parametrize("reverse", [False, True])
def test_filter_allowed_cdp_cookies_uses_security_and_expiry_deterministically(
    reverse: bool,
) -> None:
    now = int(time.time())
    raw = [
        {
            "name": "session",
            "value": "weak",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "secure": False,
            "httpOnly": False,
            "expires": now + 100,
        },
        {
            "name": "session",
            "value": "strong",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "expires": now + 100,
        },
    ]
    if reverse:
        raw.reverse()
    assert [cookie.value for cookie in browser_login.filter_allowed_cdp_cookies(raw)] == ["strong"]

    expiry_raw = [
        {
            "name": "session",
            "value": "sooner",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "session": False,
            "expires": now + 100,
        },
        {
            "name": "session",
            "value": "later",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "session": False,
            "expires": now + 1000,
        },
    ]
    if reverse:
        expiry_raw.reverse()
    assert [cookie.value for cookie in browser_login.filter_allowed_cdp_cookies(expiry_raw)] == ["later"]


class _FakeProc:
    pid = 987654

    def __init__(self) -> None:
        self.args: list[str] = []
        self._returncode: int | None = None

    def poll(self) -> int | None:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        return self._returncode if self._returncode is not None else 0

    def communicate(
        self,
        input: bytes | None = None,
        timeout: float | None = None,
    ) -> tuple[bytes, bytes]:
        self._returncode = 0
        return b"", b""

    def kill(self) -> None:
        return None

    def terminate(self) -> None:
        return None

    def __enter__(self) -> _FakeProc:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: Any,
    ) -> None:
        return None


@pytest.mark.parametrize("reverse", [False, True])
def test_browser_login_uses_deterministic_cdp_cookie_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reverse: bool,
) -> None:
    page = {
        "url": f"{config.BASE_URL}/user/index",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9555/devtools/page/tronclass",
    }
    raw = _host_and_domain_cookies(HOST, "session")
    if reverse:
        raw.reverse()
    verified: list[list[Any]] = []

    monkeypatch.setattr(browser_login, "find_system_browser", lambda *_a, **_k: tmp_path / "browser")
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: 9555)
    monkeypatch.setattr(
        browser_login,
        "_prepare_browser_profile",
        lambda **_kwargs: (tmp_path / "profile", True),
    )
    monkeypatch.setattr(browser_login.subprocess, "Popen", lambda *_a, **_k: _FakeProc())
    monkeypatch.setattr(browser_login, "_list_cdp_pages", lambda _port: [page])
    monkeypatch.setattr(browser_login, "_get_cdp_browser_ws", lambda _port: "")
    monkeypatch.setattr(browser_login, "_cdp_get_cookies", lambda _ws: raw)
    monkeypatch.setattr(browser_login, "_cdp_close_browser", lambda *_a, **_k: None)
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", lambda *_a, **_k: None)
    monkeypatch.setattr(browser_login, "_cleanup_temp_dir", lambda _path: None)
    monkeypatch.setattr(
        browser_login,
        "_verify_and_find_timetable_url",
        lambda cookies: (
            verified.append(cookies) or "B22****34",
            None,
            "account-key",
        ),
    )

    record = browser_login.login_via_browser(
        timeout_seconds=30,
        include_urp_sso=False,
        ephemeral=True,
    )

    assert len(record.cookies) == 1
    assert (record.cookies[0].value, record.cookies[0].domain) == ("HOST-ONLY", HOST)
    assert verified and len(verified[0]) == 1
    assert verified[0][0].value == "HOST-ONLY"


@pytest.mark.parametrize("reverse", [False, True])
def test_library_login_uses_deterministic_cdp_cookie_merge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reverse: bool,
) -> None:
    page = {
        "url": f"https://{config.PRIMO_HOST}/discovery/account?vid=VID",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9556/devtools/page/primo",
    }
    raw = _host_and_domain_cookies(config.PRIMO_HOST, "JSESSIONID")
    if reverse:
        raw.reverse()
    verified: list[list[Any]] = []

    monkeypatch.setattr(library_login, "find_system_browser", lambda *_a, **_k: tmp_path / "browser")
    monkeypatch.setattr(library_login, "_pick_free_port", lambda: 9556)
    monkeypatch.setattr(
        library_login,
        "_prepare_browser_profile",
        lambda **_kwargs: (tmp_path / "profile", True),
    )
    monkeypatch.setattr(library_login.subprocess, "Popen", lambda *_a, **_k: _FakeProc())
    monkeypatch.setattr(library_login, "_list_cdp_pages", lambda _port: [page])
    monkeypatch.setattr(library_login, "_get_cdp_browser_ws", lambda _port: "")
    monkeypatch.setattr(library_login, "_cdp_get_cookies", lambda _ws: raw)
    monkeypatch.setattr(library_login, "_cdp_close_browser", lambda *_a, **_k: None)
    monkeypatch.setattr(library_login, "_terminate_browser_tree", lambda *_a, **_k: None)
    monkeypatch.setattr(library_login, "_cleanup_temp_dir", lambda _path: None)
    monkeypatch.setattr(
        library_login,
        "_verify_primo_cookies",
        lambda cookies: verified.append(cookies) or True,
    )
    monkeypatch.setattr(library_login, "_cached_primo_identity", lambda _cookies: "library-key")

    record = library_login.login_library_via_browser(
        timeout_seconds=30,
        ephemeral=True,
    )

    assert len(record.cookies) == 1
    assert (record.cookies[0].value, record.cookies[0].domain) == (
        "HOST-ONLY",
        config.PRIMO_HOST,
    )
    assert verified and len(verified[0]) == 1
    assert verified[0][0].value == "HOST-ONLY"
