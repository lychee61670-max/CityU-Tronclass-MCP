"""Independent offline checks for Issue #13 P1-07 browser login completion.

No real browser is launched and no network request leaves the process: CDP
helpers are faked and HTTP verification uses ``httpx.MockTransport``.
"""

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


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"{config.BASE_URL}/user/index", True),
        (f"{config.BASE_URL}/user/profile?tab=courses", True),
        (f"{config.BASE_URL}/USER/INDEX#/home", True),
        (f"{config.BASE_URL}/user/login", False),
        (f"{config.BASE_URL}/user/login?next=/user/index", False),
        (f"{config.BASE_URL}/user/login/step2", False),
        (f"{config.BASE_URL}/USER/LOGIN/", False),
        (f"{config.BASE_URL}/user/logout", False),
        (f"{config.BASE_URL}/user/logout?next=/", False),
        (f"{config.BASE_URL}/user/logout/confirm", False),
        (f"{config.BASE_URL}/User/LogOut/", False),
        (f"https://{config.IDENTITY_HOST}/user/index", False),
        ("http://tronclass.cityu.edu.mo/user/index", False),
        ("https://tronclass.cityu.edu.mo.evil.example/user/index", False),
        ("https://evil.example/tronclass.cityu.edu.mo/user/index", False),
        ("", False),
    ],
)
def test_p107_completion_predicate_excludes_login_and_logout(
    url: str, expected: bool
) -> None:
    assert browser_login._is_login_complete_tronclass_url(url) is expected


class _FakeClock:
    def __init__(self, monotonic_values: list[float]) -> None:
        self._monotonic_values = iter(monotonic_values)

    def monotonic(self) -> float:
        return next(self._monotonic_values, 10_000.0)

    def sleep(self, _seconds: float) -> None:
        return None

    def time(self) -> float:
        return 2_000_000_000.0


class _FakeProc:
    pid = 990001

    def __init__(self) -> None:
        self.poll_calls = 0

    def poll(self) -> int | None:
        self.poll_calls += 1
        return None


def _patch_browser_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    page_batches: list[list[dict[str, Any]]],
    *,
    monotonic_values: list[float],
) -> dict[str, Any]:
    """Patch all browser/CDP side effects with in-memory fakes."""
    proc = _FakeProc()
    seen: dict[str, Any] = {
        "proc": proc,
        "close_calls": [],
        "terminate_calls": [],
        "list_calls": 0,
    }
    real_pages = page_batches[-1]
    list_calls = {"count": 0}

    def fake_list_pages(_port: int) -> list[dict[str, Any]]:
        index = min(list_calls["count"], len(page_batches) - 1)
        list_calls["count"] += 1
        seen["list_calls"] = list_calls["count"]
        return [dict(item) for item in page_batches[index]]

    monkeypatch.setattr(
        browser_login, "find_system_browser", lambda *_a, **_k: tmp_path / "fake-browser"
    )
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: 9556)
    monkeypatch.setattr(
        browser_login,
        "_prepare_browser_profile",
        lambda **_kwargs: (tmp_path / "profile", True),
    )
    monkeypatch.setattr(browser_login.subprocess, "Popen", lambda *_a, **_k: proc)
    monkeypatch.setattr(browser_login, "_list_cdp_pages", fake_list_pages)
    monkeypatch.setattr(browser_login, "time", _FakeClock(monotonic_values))
    monkeypatch.setattr(
        browser_login, "_get_cdp_browser_ws", lambda _port: "ws://127.0.0.1:9556/browser"
    )
    monkeypatch.setattr(
        browser_login,
        "_cdp_close_browser",
        lambda *args, **_kwargs: seen["close_calls"].append(args),
    )
    monkeypatch.setattr(
        browser_login,
        "_terminate_browser_tree",
        lambda *args, **_kwargs: seen["terminate_calls"].append(args),
    )
    seen["real_pages"] = real_pages
    return seen


def test_p107_login_via_browser_waits_past_login_page_until_user_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    login_page = {
        "url": f"{config.BASE_URL}/user/login?next=/user/index",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9556/devtools/page/login",
    }
    logout_page = {
        "url": f"{config.BASE_URL}/user/logout",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9556/devtools/page/logout",
    }
    index_page = {
        "url": f"{config.BASE_URL}/user/index",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9556/devtools/page/index",
    }
    _patch_browser_host(
        monkeypatch,
        tmp_path,
        [[login_page], [logout_page], [index_page]],
        monotonic_values=[0.0, 0.0, 1.0, 2.0, 2.0],
    )

    cookie_reads: list[str] = []
    verify_calls: list[list[StoredCookie]] = []

    def fake_get_cookies(ws_url: str) -> list[dict[str, Any]]:
        cookie_reads.append(ws_url)
        assert ws_url == index_page["webSocketDebuggerUrl"]
        return [
            {
                "name": "session",
                "value": "tc-session",
                "domain": config.TRONCLASS_HOST,
                "path": "/",
                "hostOnly": True,
            }
        ]

    def fake_verify(cookies: list[StoredCookie]) -> tuple[str, str | None, str]:
        verify_calls.append(cookies)
        return mask_account("B22091234"), None, account_key_from_identifier("B22091234")

    monkeypatch.setattr(browser_login, "_cdp_get_cookies", fake_get_cookies)
    monkeypatch.setattr(browser_login, "_verify_and_find_timetable_url", fake_verify)

    record = browser_login.login_via_browser(
        timeout_seconds=30, include_urp_sso=False, ephemeral=True
    )

    assert cookie_reads == [index_page["webSocketDebuggerUrl"]]
    assert len(verify_calls) == 1
    assert [(c.name, c.value, c.domain) for c in record.cookies] == [
        ("session", "tc-session", config.TRONCLASS_HOST)
    ]
    assert record.account_hint == mask_account("B22091234")
    assert record.account_key == account_key_from_identifier("B22091234")


@pytest.mark.parametrize(
    "page_url",
    [
        f"{config.BASE_URL}/user/login",
        f"{config.BASE_URL}/user/logout",
        f"{config.BASE_URL}/user/logout?next=/user/index",
    ],
)
def test_p107_login_via_browser_never_reads_cookies_on_login_or_logout_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, page_url: str
) -> None:
    page = {
        "url": page_url,
        "webSocketDebuggerUrl": "ws://127.0.0.1:9556/devtools/page/not-authenticated",
    }
    _patch_browser_host(
        monkeypatch,
        tmp_path,
        [[page]],
        monotonic_values=[0.0, 0.0, 1000.0],
    )
    monkeypatch.setattr(
        browser_login,
        "_cdp_get_cookies",
        lambda _ws: pytest.fail("must not read cookies before real login completes"),
    )

    with pytest.raises(AppError) as exc_info:
        browser_login.login_via_browser(
            timeout_seconds=30, include_urp_sso=False, ephemeral=True
        )
    assert exc_info.value.code == "login_timeout"


def _patch_mock_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(browser_login.httpx, "Client", factory)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(
            200,
            text=(
                "<!doctype html><html><head><title>CityU Login</title></head>"
                "<body><form action='/login'><input name='password'></form></body></html>"
            ),
            headers={"content-type": "text/html; charset=utf-8"},
        ),
        httpx.Response(200, text="<html><body>not json</body></html>"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={}),
        httpx.Response(200, json={"semesters": None}),
        httpx.Response(
            200,
            json={"statusCode": 401, "message": "Unauthorized", "semesters": []},
        ),
        httpx.Response(
            200,
            json={"code": 401, "message": "Unauthorized", "semesters": []},
        ),
        httpx.Response(
            200, json={"error": "not_authenticated", "semesters": []}
        ),
        httpx.Response(
            200, json={"success": False, "semesters": []}
        ),
        httpx.Response(
            200, json={"data": {"code": 401}, "semesters": []}
        ),
        httpx.Response(302, headers={"location": "/login?next=/user/index"}),
        httpx.Response(500, json={"semesters": []}),
    ],
    ids=[
        "html-login-page",
        "html-not-json",
        "json-list",
        "empty-object",
        "semesters-null",
        "statuscode-401",
        "code-401",
        "error-field",
        "success-false",
        "nested-error",
        "redirect-to-login",
        "http-500",
    ],
)
def test_p107_verify_rejects_login_page_or_error_semester_response(
    monkeypatch: pytest.MonkeyPatch, response: httpx.Response
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        return response

    _patch_mock_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(name="session", value="EXPIRED", domain=config.TRONCLASS_HOST)
    ]

    with pytest.raises(AppError) as exc_info:
        browser_login._verify_and_find_timetable_url(cookies)

    assert exc_info.value.code == "auth_verify_failed"
    assert requested_paths == ["/api/my-semesters"]


@pytest.mark.parametrize(
    "payload",
    [
        {"semesters": []},
        {"statusCode": 200, "errors": False, "semesters": []},
        {
            "statusCode": "200",
            "success": True,
            "semesters": [{"id": 1, "name": "Semester A"}],
        },
    ],
)
def test_p107_verify_accepts_valid_non_error_semester_json(
    monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> None:
    requested_paths: list[str] = []
    seen_cookies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/api/my-semesters":
            seen_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    _patch_mock_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(name="session", value="abc123", domain=config.TRONCLASS_HOST)
    ]

    hint, timetable_url, account_key = browser_login._verify_and_find_timetable_url(
        cookies
    )

    assert (hint, timetable_url, account_key) == ("", None, "")
    assert requested_paths[0] == "/api/my-semesters"
    assert any("session=abc123" in value for value in seen_cookies)
