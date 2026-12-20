"""Regression tests for Issue #13 P1-07 (browser login completion verification)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import browser_login, config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import (
    StoredCookie,
    account_key_from_identifier,
    mask_account,
)

_REAL_HTTPX_CLIENT = httpx.Client


def _install_login_harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    pages: list[dict[str, Any]],
    *,
    monotonic_values: list[float] | None = None,
) -> None:
    class FakeProc:
        pid = 880001

        def poll(self) -> int | None:
            return None

    class FakeTime:
        def __init__(self) -> None:
            self._values = iter(monotonic_values or [0.0, 0.0])

        def monotonic(self) -> float:
            return next(self._values, 1000.0)

        def sleep(self, _seconds: float) -> None:
            return None

        def time(self) -> float:
            return 2_000_000_000.0

    monkeypatch.setattr(browser_login, "find_system_browser", lambda *_a, **_k: tmp_path / "fake-browser")
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: 9555)
    monkeypatch.setattr(
        browser_login,
        "_prepare_browser_profile",
        lambda **_kwargs: (tmp_path / "profile", True),
    )
    monkeypatch.setattr(browser_login.subprocess, "Popen", lambda *_a, **_k: FakeProc())
    monkeypatch.setattr(browser_login, "_list_cdp_pages", lambda _port: pages)
    monkeypatch.setattr(browser_login, "time", FakeTime())
    monkeypatch.setattr(browser_login, "_get_cdp_browser_ws", lambda _port: "ws://127.0.0.1:9555/browser")
    monkeypatch.setattr(browser_login, "_cdp_close_browser", lambda *_a, **_k: None)
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", lambda *_a, **_k: None)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{config.BASE_URL}/user/index", True),
        (f"{config.BASE_URL}/USER/INDEX?from=sso", True),
        (f"{config.BASE_URL}/user/profile", True),
        (f"{config.BASE_URL}/user/login", False),
        (f"{config.BASE_URL}/USER/LOGIN/", False),
        (f"{config.BASE_URL}/user/logout", False),
        (f"{config.BASE_URL}/User/LogOut/?next=/", False),
        (f"{config.BASE_URL}/login?next=/user/index", False),
        (f"https://{config.IDENTITY_HOST}/user/index", False),
        ("http://tronclass.cityu.edu.mo/user/index", False),
        (f"{config.BASE_URL}/user", False),
        ("https://evil.example/user/index", False),
    ],
)
def test_p1_07_login_completion_url_predicate(url: str, expected: bool) -> None:
    assert browser_login._is_login_complete_tronclass_url(url) is expected


@pytest.mark.parametrize(
    "candidate_url",
    [
        f"{config.BASE_URL}/user/login",
        f"{config.BASE_URL}/USER/LOGIN?next=/user/index",
        f"{config.BASE_URL}/user/logout",
        f"{config.BASE_URL}/USER/LOGOUT/",
    ],
)
def test_p1_07_login_via_browser_does_not_finish_on_login_or_logout_page(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    candidate_url: str,
) -> None:
    pages = [
        {
            "url": candidate_url,
            "webSocketDebuggerUrl": "ws://127.0.0.1:9555/devtools/page/login",
        }
    ]
    _install_login_harness(
        monkeypatch,
        tmp_path,
        pages,
        monotonic_values=[0.0, 0.0, 1000.0],
    )
    monkeypatch.setattr(browser_login, "_cdp_get_cookies", lambda _ws: pytest.fail("must not read cookies"))

    with pytest.raises(AppError) as exc_info:
        browser_login.login_via_browser(timeout_seconds=30, include_urp_sso=False, ephemeral=True)
    assert exc_info.value.code == "login_timeout"


def test_p1_07_login_via_browser_waits_for_real_tronclass_page_then_completes(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    login_ws = "ws://127.0.0.1:9555/devtools/page/login"
    index_ws = "ws://127.0.0.1:9555/devtools/page/index"
    pages = [
        {
            "url": f"{config.BASE_URL}/user/login",
            "webSocketDebuggerUrl": login_ws,
        },
        {
            "url": f"{config.BASE_URL}/user/index",
            "webSocketDebuggerUrl": index_ws,
        },
    ]
    _install_login_harness(monkeypatch, tmp_path, pages)
    cookie_ws_calls: list[str] = []

    def fake_get_cookies(ws_url: str) -> list[dict[str, Any]]:
        cookie_ws_calls.append(ws_url)
        return [
            {
                "name": "session",
                "value": "tc-cookie",
                "domain": config.TRONCLASS_HOST,
                "path": "/",
                "hostOnly": True,
            }
        ]

    monkeypatch.setattr(browser_login, "_cdp_get_cookies", fake_get_cookies)
    account_key = account_key_from_identifier("B22091234")
    monkeypatch.setattr(
        browser_login,
        "_verify_and_find_timetable_url",
        lambda _cookies: (mask_account("B22091234"), None, account_key),
    )

    record = browser_login.login_via_browser(
        timeout_seconds=30,
        include_urp_sso=False,
        ephemeral=True,
    )

    assert cookie_ws_calls == [index_ws]
    assert [(c.name, c.value, c.domain) for c in record.cookies] == [
        ("session", "tc-cookie", config.TRONCLASS_HOST)
    ]
    assert record.account_hint == mask_account("B22091234")
    assert record.account_key == account_key


def _install_mock_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(browser_login.httpx, "Client", factory)


@pytest.mark.parametrize(
    "response_factory",
    [
        lambda _request: httpx.Response(
            200,
            text="<!doctype html><html><body>CityU login</body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        ),
        lambda _request: httpx.Response(
            200,
            json={"statusCode": 401, "message": "Unauthorized", "semesters": []},
        ),
        lambda _request: httpx.Response(200, json={}),
        lambda _request: httpx.Response(
            200,
            json={"statusCode": 200, "success": True, "semesters": None},
        ),
    ],
    ids=["html-login-page", "statuscode-error", "empty-shell", "semesters-null"],
)
def test_p1_07_verify_rejects_invalid_semester_response(
    monkeypatch: pytest.MonkeyPatch,
    response_factory: Any,
) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return response_factory(request)

    _install_mock_transport(monkeypatch, handler)
    cookies = [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]

    with pytest.raises(AppError) as exc_info:
        browser_login._verify_and_find_timetable_url(cookies)
    assert exc_info.value.code == "auth_verify_failed"
    assert paths == ["/api/my-semesters"]


def test_p1_07_verify_accepts_valid_semester_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/api/my-semesters":
            return httpx.Response(
                200,
                json={"statusCode": 200, "errors": False, "semesters": []},
            )
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'B22091234')")
        if request.url.path == "/api/users/B22091234/permissions":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    _install_mock_transport(monkeypatch, handler)
    cookies = [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]

    hint, timetable_url, account_key = browser_login._verify_and_find_timetable_url(cookies)

    assert hint == mask_account("B22091234")
    assert timetable_url is None
    assert account_key == account_key_from_identifier("B22091234")
    assert paths == [
        "/api/my-semesters",
        "/user/index",
        "/api/users/B22091234/permissions",
    ]
