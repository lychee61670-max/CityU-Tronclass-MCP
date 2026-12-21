"""Regression tests for Issue #14 BUG-40: browser verify network errors.

All HTTP traffic is intercepted by ``httpx.MockTransport``; no real network
requests are made.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import browser_login, config
from cityu_tronclass_mcp.browser_login import _verify_and_find_timetable_url
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import StoredCookie

_REAL_HTTPX_CLIENT = httpx.Client


def _patch_browser_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(browser_login.httpx, "Client", factory)


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda request: httpx.ReadTimeout("read timed out", request=request),
        lambda request: httpx.ConnectTimeout("connect timed out", request=request),
        lambda request: httpx.ConnectError("connection refused", request=request),
        lambda request: httpx.RemoteProtocolError("peer closed", request=request),
    ],
    ids=["read-timeout", "connect-timeout", "connect-error", "remote-protocol-error"],
)
def test_bug40_semester_lookup_http_error_becomes_network_error(
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        raise exc_factory(request)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(name="session", value="abc123", domain=config.TRONCLASS_HOST)
    ]

    with pytest.raises(AppError) as exc_info:
        _verify_and_find_timetable_url(cookies)

    err = exc_info.value
    assert err.code == "network_error"
    assert isinstance(err.__cause__, httpx.HTTPError)
    assert type(err.__cause__).__name__ in err.message
    assert requested_paths == ["/api/my-semesters"]


def test_bug40_valid_semester_response_still_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"semesters": []})
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'B22091234')")
        if request.url.path == "/api/users/B22091234/permissions":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(name="session", value="abc123", domain=config.TRONCLASS_HOST)
    ]

    hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)

    assert hint == "B22****34"
    assert timetable_url is None
    assert account_key != ""
    assert requested_paths[0] == "/api/my-semesters"


def test_bug40_http_status_error_message_still_auth_verify_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(504)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(name="session", value="abc123", domain=config.TRONCLASS_HOST)
    ]

    with pytest.raises(AppError) as exc_info:
        _verify_and_find_timetable_url(cookies)

    assert exc_info.value.code == "auth_verify_failed"
