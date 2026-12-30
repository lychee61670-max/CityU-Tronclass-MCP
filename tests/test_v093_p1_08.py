"""Regression tests for Issue #13 P1-08 (optional URP SSO warmup failures)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cityu_tronclass_mcp import browser_login, config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import account_key_from_identifier, mask_account

_PORT = 9558
_TARGET_WS = f"ws://127.0.0.1:{_PORT}/devtools/page/tronclass"
_BROWSER_WS = f"ws://127.0.0.1:{_PORT}/devtools/browser/browser-main"
_TIMETABLE_URL = f"{config.BASE_URL}:8082/timetable"


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def time(self) -> float:
        return 2_000_000_000.0


class _FakeProc:
    def __init__(self, poll_results: list[int | None] | None = None) -> None:
        self.pid = 880108
        self._poll_results = list(poll_results or [])
        self.poll_calls = 0

    def poll(self) -> int | None:
        self.poll_calls += 1
        if self._poll_results:
            return self._poll_results.pop(0)
        return None


def _tronclass_cookie(value: str) -> dict[str, Any]:
    return {
        "name": "session",
        "value": value,
        "domain": config.TRONCLASS_HOST,
        "path": "/",
        "hostOnly": True,
    }


def _urp_cookie(value: str) -> dict[str, Any]:
    return {
        "name": "urp_session",
        "value": value,
        "domain": config.URP_HOST,
        "path": "/",
        "hostOnly": True,
    }


def _install_harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    pages_fn: Any,
    proc: _FakeProc | None = None,
    clock: _FakeClock | None = None,
    browser_ws: str = _BROWSER_WS,
) -> tuple[_FakeProc, _FakeClock]:
    fake_proc = proc or _FakeProc()
    fake_clock = clock or _FakeClock()
    monkeypatch.setattr(browser_login, "find_system_browser", lambda *_a, **_k: tmp_path / "fake-browser")
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: _PORT)
    monkeypatch.setattr(
        browser_login,
        "_prepare_browser_profile",
        lambda **_kwargs: (tmp_path / "profile", True),
    )
    monkeypatch.setattr(browser_login.subprocess, "Popen", lambda *_a, **_k: fake_proc)
    monkeypatch.setattr(browser_login, "_list_cdp_pages", pages_fn)
    monkeypatch.setattr(browser_login, "time", fake_clock)
    monkeypatch.setattr(browser_login, "_get_cdp_browser_ws", lambda _port: browser_ws)
    monkeypatch.setattr(browser_login, "_cdp_close_browser", lambda *_a, **_k: None)
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", lambda *_a, **_k: None)
    return fake_proc, fake_clock


def _patch_verified_session(
    monkeypatch: pytest.MonkeyPatch,
    *,
    timetable_url: str | None = _TIMETABLE_URL,
) -> tuple[str, str]:
    account_hint = mask_account("B22091234")
    account_key = account_key_from_identifier("B22091234")
    monkeypatch.setattr(
        browser_login,
        "_verify_and_find_timetable_url",
        lambda _cookies: (account_hint, timetable_url, account_key),
    )
    return account_hint, account_key


def test_p1_08_navigation_cdp_error_degrades_and_preserves_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target_page = {"url": f"{config.BASE_URL}/user/index", "webSocketDebuggerUrl": _TARGET_WS}
    _install_harness(monkeypatch, tmp_path, pages_fn=lambda _port: [target_page])
    account_hint, account_key = _patch_verified_session(monkeypatch)

    navigate_calls: list[tuple[str, str]] = []

    def fail_navigate(ws_url: str, url: str) -> None:
        navigate_calls.append((ws_url, url))
        raise AppError("cdp_error", "CDP channel failed")

    monkeypatch.setattr(browser_login, "_cdp_navigate", fail_navigate)
    monkeypatch.setattr(
        browser_login,
        "_cdp_get_cookies",
        lambda _ws: [_tronclass_cookie("tc-cookie")],
    )

    record = browser_login.login_via_browser(
        timeout_seconds=30,
        include_urp_sso=True,
        ephemeral=True,
    )

    assert navigate_calls == [(_TARGET_WS, _TIMETABLE_URL)]
    assert [(c.name, c.value, c.domain) for c in record.cookies] == [
        ("session", "tc-cookie", config.TRONCLASS_HOST)
    ]
    assert record.account_hint == account_hint
    assert record.account_key == account_key
    assert record.auth_method == "browser_sso"
    assert "cdp_error" in record.urp_warning
    assert "課表／成績" in record.urp_warning


def test_p1_08_post_navigation_cookie_refresh_cdp_error_degrades(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target_page = {"url": f"{config.BASE_URL}/user/index", "webSocketDebuggerUrl": _TARGET_WS}
    urp_page = {
        "url": f"https://{config.URP_HOST}/urp/home",
        "webSocketDebuggerUrl": f"ws://127.0.0.1:{_PORT}/devtools/page/urp",
    }
    responses = iter([[target_page], [target_page], [urp_page], [urp_page]])
    _install_harness(
        monkeypatch,
        tmp_path,
        pages_fn=lambda _port: next(responses, [urp_page]),
    )
    _patch_verified_session(monkeypatch)
    monkeypatch.setattr(browser_login, "_cdp_navigate", lambda _ws, _url: None)

    cookie_calls: list[str] = []

    def fake_get_cookies(ws_url: str) -> list[dict[str, Any]]:
        cookie_calls.append(ws_url)
        if ws_url == _TARGET_WS:
            return [_tronclass_cookie("tc-cookie")]
        raise AppError("cdp_error", "browser websocket unavailable")

    monkeypatch.setattr(browser_login, "_cdp_get_cookies", fake_get_cookies)

    record = browser_login.login_via_browser(
        timeout_seconds=30,
        include_urp_sso=True,
        ephemeral=True,
    )

    assert cookie_calls == [_TARGET_WS, _BROWSER_WS]
    assert [(c.name, c.value) for c in record.cookies] == [("session", "tc-cookie")]
    assert "cdp_error" in record.urp_warning


def test_p1_08_unexpected_browser_target_is_still_raised(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target_page = {"url": f"{config.BASE_URL}/user/index", "webSocketDebuggerUrl": _TARGET_WS}
    evil_page = {
        "url": "https://evil.example/steal",
        "webSocketDebuggerUrl": f"ws://127.0.0.1:{_PORT}/devtools/page/evil",
    }
    responses = iter([[target_page], [target_page], [evil_page]])
    _install_harness(
        monkeypatch,
        tmp_path,
        pages_fn=lambda _port: next(responses, [evil_page]),
    )
    _patch_verified_session(monkeypatch)
    monkeypatch.setattr(browser_login, "_cdp_navigate", lambda _ws, _url: None)
    monkeypatch.setattr(
        browser_login,
        "_cdp_get_cookies",
        lambda _ws: [_tronclass_cookie("tc-cookie")],
    )

    with pytest.raises(AppError) as exc_info:
        browser_login.login_via_browser(
            timeout_seconds=30,
            include_urp_sso=True,
            ephemeral=True,
        )
    assert exc_info.value.code == "unexpected_browser_target"


def test_p1_08_browser_exit_during_warmup_returns_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target_page = {"url": f"{config.BASE_URL}/user/index", "webSocketDebuggerUrl": _TARGET_WS}
    page_calls: list[int] = []

    def fake_list_pages(port: int) -> list[dict[str, Any]]:
        page_calls.append(port)
        return [target_page]

    proc = _FakeProc([None, 1])
    clock = _FakeClock()
    _install_harness(
        monkeypatch,
        tmp_path,
        pages_fn=fake_list_pages,
        proc=proc,
        clock=clock,
    )
    _patch_verified_session(monkeypatch)
    monkeypatch.setattr(browser_login, "_cdp_navigate", lambda _ws, _url: None)
    monkeypatch.setattr(
        browser_login,
        "_cdp_get_cookies",
        lambda _ws: [_tronclass_cookie("tc-cookie")],
    )

    record = browser_login.login_via_browser(
        timeout_seconds=30,
        include_urp_sso=True,
        ephemeral=True,
    )

    assert proc.poll_calls == 2
    assert page_calls == [_PORT, _PORT]
    assert clock.sleeps == []
    assert [(c.name, c.value) for c in record.cookies] == [("session", "tc-cookie")]
    assert "browser_closed" in record.urp_warning


def test_p1_08_refreshes_cookies_via_browser_ws_after_cross_origin_navigation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target_page = {"url": f"{config.BASE_URL}/user/index", "webSocketDebuggerUrl": _TARGET_WS}
    urp_page = {
        "url": f"https://{config.URP_HOST}/urp/home",
        "webSocketDebuggerUrl": f"ws://127.0.0.1:{_PORT}/devtools/page/urp",
    }
    responses = iter([[target_page], [target_page], [urp_page], [urp_page]])
    _install_harness(
        monkeypatch,
        tmp_path,
        pages_fn=lambda _port: next(responses, [urp_page]),
    )
    _patch_verified_session(monkeypatch)

    navigate_calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        browser_login,
        "_cdp_navigate",
        lambda ws_url, url: navigate_calls.append((ws_url, url)),
    )

    cookie_calls: list[str] = []

    def fake_get_cookies(ws_url: str) -> list[dict[str, Any]]:
        cookie_calls.append(ws_url)
        if ws_url == _TARGET_WS:
            return [_tronclass_cookie("tc-before")]
        if ws_url == _BROWSER_WS:
            return [_tronclass_cookie("tc-after"), _urp_cookie("urp-cookie")]
        raise AssertionError(f"unexpected CDP websocket: {ws_url}")

    monkeypatch.setattr(browser_login, "_cdp_get_cookies", fake_get_cookies)

    record = browser_login.login_via_browser(
        timeout_seconds=30,
        include_urp_sso=True,
        ephemeral=True,
    )

    assert navigate_calls == [(_TARGET_WS, _TIMETABLE_URL)]
    assert cookie_calls == [_TARGET_WS, _BROWSER_WS]
    assert [(c.name, c.value, c.domain) for c in record.cookies] == [
        ("session", "tc-after", config.TRONCLASS_HOST),
        ("urp_session", "urp-cookie", config.URP_HOST),
    ]
    assert record.urp_warning == ""


@pytest.mark.parametrize("reached,rotated", [(False, False), (False, True), (True, False)])
def test_persistent_urp_cookie_alone_cannot_prove_warmup(monkeypatch, tmp_path, reached, rotated):
    target = {"url": f"{config.BASE_URL}/user/index", "webSocketDebuggerUrl": _TARGET_WS}
    pages = [target]
    _install_harness(monkeypatch, tmp_path, pages_fn=lambda _port: pages)
    _patch_verified_session(monkeypatch)

    def navigate(*_args):
        if reached:
            pages.append({"url": f"https://{config.URP_HOST}/urp/home", "webSocketDebuggerUrl": _TARGET_WS})

    monkeypatch.setattr(browser_login, "_cdp_navigate", navigate)
    prior = {**_urp_cookie("previous"), "expires": 2_000_001_000, "session": False}
    after = {**prior, "value": "rotated" if rotated else "previous"}
    snapshots = iter([[_tronclass_cookie("tc"), prior], [_tronclass_cookie("tc"), after]])
    monkeypatch.setattr(browser_login, "_cdp_get_cookies", lambda _ws: next(snapshots))

    record = browser_login.login_via_browser(ephemeral=False)
    assert any(c.domain == config.TRONCLASS_HOST for c in record.cookies)
    if reached or rotated:
        assert [c.value for c in record.cookies if c.domain == config.URP_HOST] == [after["value"]]
        assert not record.urp_warning
    else:
        assert not any(c.domain == config.URP_HOST for c in record.cookies)
        assert "login-browser" in record.urp_warning
