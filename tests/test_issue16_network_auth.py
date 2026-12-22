"""Offline regression tests for Issue #16 network and authentication fixes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import websocket

from cityu_tronclass_mcp import auth, browser_login, config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    _login_heuristic_filename_suffix,
    ensure_allowed_url,
    stream_download_verified,
)

_REAL_HTTPX_CLIENT = httpx.Client
_ASCII_CONTROL_CODES = (*range(0x00, 0x20), 0x7F)


def _patch_client_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(browser_login.httpx, "Client", factory)


# ---------------------------------------------------------------------------
# NET-01: ensure_allowed_url URL validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        f" https://{config.TRONCLASS_HOST}/user/index",
        f"https://{config.TRONCLASS_HOST}/user/index ",
        f"\thttps://{config.TRONCLASS_HOST}/user/index",
        f"https://{config.TRONCLASS_HOST}/user/index\n",
        f"https://{config.TRONCLASS_HOST}/user/index\r",
        f"\u00a0https://{config.TRONCLASS_HOST}/user/index",
    ],
)
def test_net01_ensure_allowed_url_rejects_surrounding_whitespace(url: str) -> None:
    with pytest.raises(AppError) as exc_info:
        ensure_allowed_url(url, allowed_hosts=config.ALLOWED_AUTH_HOSTS)
    assert exc_info.value.code == "disallowed_host"


@pytest.mark.parametrize("code", _ASCII_CONTROL_CODES)
def test_net01_ensure_allowed_url_rejects_all_ascii_control_characters(code: int) -> None:
    url = f"https://{config.TRONCLASS_HOST}/user/index{chr(code)}tail"
    with pytest.raises(AppError) as exc_info:
        ensure_allowed_url(url, allowed_hosts=config.ALLOWED_AUTH_HOSTS)
    assert exc_info.value.code == "disallowed_host"


@pytest.mark.parametrize(
    "url",
    [
        "https://[bad]/x",
        "https://[bad]:443/x",
        "https://[::zz]/x",
        "https://[bad",
        f"https://{config.TRONCLASS_HOST}:abc/x",
        f"https://{config.TRONCLASS_HOST}:65536/x",
        f"https://{config.TRONCLASS_HOST}:99999/x",
        f"https://{config.TRONCLASS_HOST}＠evil.example/",
    ],
)
def test_net01_ensure_allowed_url_wraps_invalid_url_and_port_errors(url: str) -> None:
    with pytest.raises(AppError) as exc_info:
        ensure_allowed_url(
            url,
            allowed_hosts=config.ALLOWED_AUTH_HOSTS,
            error_code="custom_url_error",
        )
    assert exc_info.value.code == "custom_url_error"
    assert not isinstance(exc_info.value, (httpx.InvalidURL, ValueError))


def test_net01_ensure_allowed_url_rejects_non_string_and_keeps_valid_rules() -> None:
    with pytest.raises(AppError) as exc_info:
        ensure_allowed_url(None, allowed_hosts=config.ALLOWED_AUTH_HOSTS)  # type: ignore[arg-type]
    assert exc_info.value.code == "disallowed_host"

    ensure_allowed_url(
        f"https://{config.TRONCLASS_HOST}/user/index",
        allowed_hosts=config.ALLOWED_AUTH_HOSTS,
    )
    ensure_allowed_url(
        f"https://{config.TRONCLASS_HOST}:443/api",
        allowed_hosts=config.ALLOWED_AUTH_HOSTS,
    )
    ensure_allowed_url(
        f"https://{config.TRONCLASS_HOST}:8082/api",
        allowed_hosts=config.ALLOWED_AUTH_HOSTS,
        allow_8082_for_tronclass=True,
    )
    ensure_allowed_url("https://[::1]/login", allowed_hosts=["::1"])

    for denied in (
        f"http://{config.TRONCLASS_HOST}/user/index",
        f"https://{config.TRONCLASS_HOST}:8082/api",
        f"https://user:pass@{config.TRONCLASS_HOST}/user/index",
        "https://evil.example/user/index",
    ):
        with pytest.raises(AppError) as denied_info:
            ensure_allowed_url(denied, allowed_hosts=config.ALLOWED_AUTH_HOSTS)
        assert denied_info.value.code == "disallowed_host"


# ---------------------------------------------------------------------------
# NET-02: malformed bracketed filename hint handling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("https://[bad/file.pdf", ".pdf"),
        ("https://[bad]/file.pdf", ".pdf"),
        ("https://[bad/no-extension", ""),
        ("https://example.com/course/[weird.pdf", ".pdf"),
        ("https://example.com/course/Notes.PDF", ".pdf"),
        ("plain.txt", ".txt"),
    ],
)
def test_net02_filename_suffix_falls_back_on_malformed_url(
    name: str,
    expected: str,
) -> None:
    assert _login_heuristic_filename_suffix(name) == expected


def test_net02_download_with_malformed_bracket_filename_hint_still_succeeds(
    tmp_path: Path,
) -> None:
    body = b"%PDF-1.7\nbracket filename hint"
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            content=body,
            headers={"Content-Type": "application/pdf"},
        )
    )
    dest = tmp_path / "bracket.pdf"

    path, _headers, _final_url = stream_download_verified(
        f"https://{config.TRONCLASS_HOST}/download/token",
        dest,
        allowed_hosts=config.ALLOWED_AUTH_HOSTS,
        max_bytes=4096,
        transport=transport,
        expect_pdf=True,
        filename_hint="https://[bad/file.pdf",
    )

    assert path == dest
    assert dest.read_bytes() == body


# ---------------------------------------------------------------------------
# NET-03: signed integers, HTTP 2xx reason text, and negated error phrases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("-1", True),
        ("-200", True),
        ("+0", True),
        ("+200", False),
        ("200", False),
        ("204", False),
        ("200 OK", False),
        ("201 Created", False),
        ("204 No Content", False),
        ("299 Custom Reason", False),
        ("200 error", True),
        ("401 Unauthorized", True),
        ("500 Internal Server Error", True),
        ("no error", False),
        ("no errors", False),
        ("NO ERRORS", False),
        ("no_error", False),
        ("no errors occurred", False),
        ("not an error", False),
        ("error-free", False),
        ("without errors", False),
        ("no errors: unauthorized", True),
        ("error", True),
        ("maintenance", True),
    ],
)
def test_net03_status_code_indicates_error(value: str, expected: bool) -> None:
    assert auth._status_code_indicates_error(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("-1", True),
        ("+200", False),
        ("200 OK", False),
        ("204 No Content", False),
        ("no error", False),
        ("no errors", False),
        ("no errors found", False),
        ("error", True),
        ("session expired", True),
        ("not authenticated", True),
        ("unexpired", False),
    ],
)
def test_net03_status_text_indicates_error(value: str, expected: bool) -> None:
    assert auth._status_text_indicates_error(value) is expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"code": "-1", "username": "B22000011"}, True),
        ({"code": "+200", "username": "B22000011"}, False),
        ({"code": "200 OK", "username": "B22000011"}, False),
        ({"code": "no errors", "username": "B22000011"}, False),
        ({"code": "0", "username": "B22000011"}, False),
        ({"code": "200", "username": "B22000011"}, False),
        ({"code": "600", "username": "B22000011"}, True),
        ({"status": "-1"}, True),
        ({"status": "+200"}, False),
        ({"status": "200 OK"}, False),
        ({"status": "no error"}, False),
        ({"status": "no errors"}, False),
        ({"status": "no errors: unauthorized"}, True),
        ({"statusCode": "-1"}, True),
        ({"statusCode": "200 OK"}, False),
        ({"statusCode": "204 No Content"}, False),
        ({"statusCode": "no errors"}, False),
        ({"statusCode": "maintenance"}, True),
        ({"error": "no error"}, False),
        ({"error": "no errors"}, False),
        ({"error": "NO ERRORS"}, False),
        ({"error": "no error, unauthorized"}, True),
        ({"errors": "no errors occurred"}, False),
        ({"user": {"code": "20220001", "username": "B22000011"}}, False),
    ],
)
def test_net03_payload_error_detection(payload: dict[str, Any], expected: bool) -> None:
    assert auth._payload_indicates_error(payload) is expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"semesters": []}, True),
        ({"semesters": [{"id": 1}]}, True),
        ({"code": "+200", "semesters": []}, True),
        ({"code": "200 OK", "semesters": []}, True),
        ({"status": "no errors", "semesters": []}, True),
        ({"code": "-1", "semesters": []}, False),
        ({"status": "-1", "semesters": []}, False),
        ({"statusCode": "-1", "semesters": []}, False),
        ({"error": "session expired", "semesters": []}, False),
    ],
)
def test_net03_probe_confirms_only_valid_sessions(
    payload: dict[str, Any],
    expected: bool,
) -> None:
    probe = httpx.Response(200, json=payload)
    assert TronClassHttpClient._probe_confirms_session(probe) is expected


def test_xm01_auth_non_ascii_digits_never_raise_value_error() -> None:
    for value in ("²", "１２３", "١٢٣"):
        assert isinstance(auth._status_code_indicates_error(value), bool)
        assert isinstance(auth._status_text_indicates_error(value), bool)
        assert isinstance(auth._payload_indicates_error({"code": value}), bool)
        assert isinstance(auth._payload_indicates_error({"status": value}), bool)
    assert auth._payload_indicates_error({"code": "²", "username": "B22000011"}) is False


# ---------------------------------------------------------------------------
# NET-05: logout paths never count as a completed TronClass login
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/logout",
        "/logout/index",
        "/signout",
        "/signout/index",
        "/sign-out",
        "/sign-out/index",
        "/log-out",
        "/log-out/index",
        "/user/logout",
        "/user/logout/index",
        "/user/signout",
        "/user/sign-out",
        "/user/log-out",
        "/user/index/logout",
        "/user/sign-out/confirm",
        "/User/LogOut/",
    ],
)
def test_net05_logout_paths_are_not_login_complete(path: str) -> None:
    url = f"https://{config.TRONCLASS_HOST}{path}"
    assert browser_login._is_login_complete_tronclass_url(url) is False


def test_net05_normal_user_page_and_login_rules_preserved() -> None:
    assert (
        browser_login._is_login_complete_tronclass_url(
            f"https://{config.TRONCLASS_HOST}/user/index"
        )
        is True
    )
    assert (
        browser_login._is_login_complete_tronclass_url(
            f"https://{config.TRONCLASS_HOST}/user/profile?tab=courses"
        )
        is True
    )
    assert (
        browser_login._is_login_complete_tronclass_url(
            f"https://{config.TRONCLASS_HOST}/user/login"
        )
        is False
    )
    assert (
        browser_login._is_login_complete_tronclass_url(
            f"https://{config.TRONCLASS_HOST}/user/login/step2"
        )
        is False
    )
    assert browser_login._is_login_complete_tronclass_url("https://[bad]/user/index") is False


# ---------------------------------------------------------------------------
# NET-06: CDP target validation, monotonic deadline, and dynamic timeout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ws_url",
    [
        "ws://[bad/devtools/page/1",
        "ws://[bad]:9222/devtools/page/1",
        "ws://127.0.0.1:abc/devtools/page/1",
        "ws://127.0.0.1:99999/devtools/page/1",
        "ws://127.0.0.1:0/devtools/page/1",
        "ws://127.0.0.1/devtools/page/1",
        "http://127.0.0.1:9222/devtools/page/1",
        "ws://evil.example:9222/devtools/page/1",
        None,
    ],
)
def test_net06_cdp_invalid_targets_raise_app_error_without_connecting(
    monkeypatch: pytest.MonkeyPatch,
    ws_url: Any,
) -> None:
    connect_calls: list[Any] = []
    monkeypatch.setattr(
        browser_login.socket,
        "create_connection",
        lambda *args, **kwargs: connect_calls.append((args, kwargs)),
    )

    with pytest.raises(AppError) as exc_info:
        browser_login._cdp_call(ws_url, "Storage.getCookies")

    assert exc_info.value.code == "invalid_cdp_target"
    assert connect_calls == []


class _Clock:
    def __init__(self, values: list[float]) -> None:
        self._values = iter(values)
        self._last = values[-1]

    def monotonic(self) -> float:
        next_value = next(self._values, None)
        if next_value is not None:
            self._last = next_value
        return self._last


class _FakeCdpWs:
    def __init__(self, messages: list[str]) -> None:
        self.messages = list(messages)
        self.timeouts: list[float] = []
        self.sent: list[str] = []
        self.closed = False

    def settimeout(self, timeout: float) -> None:
        self.timeouts.append(timeout)

    def send(self, raw: str) -> None:
        self.sent.append(raw)

    def recv(self) -> str:
        if not self.messages:
            raise websocket.WebSocketConnectionClosedException("closed")
        return self.messages.pop(0)

    def close(self) -> None:
        self.closed = True


class _DummySocket:
    def close(self) -> None:
        pass


def test_net06_cdp_skips_unrelated_events_with_dynamic_remaining_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = _FakeCdpWs(
        [
            json.dumps({"method": "Page.loadEventFired", "params": {}}),
            json.dumps({"method": "Runtime.consoleAPICalled", "params": {}}),
            json.dumps({"id": 7, "result": {"ok": True}}),
        ]
    )
    clock = _Clock([100.0, 100.5, 101.0, 102.0, 103.5, 104.0, 105.0])
    monkeypatch.setattr(browser_login, "time", clock)
    monkeypatch.setattr(
        browser_login.socket,
        "create_connection",
        lambda *_args, **_kwargs: _DummySocket(),
    )
    monkeypatch.setattr(
        browser_login.websocket,
        "create_connection",
        lambda *_args, **_kwargs: ws,
    )

    result = browser_login._cdp_call(
        "ws://127.0.0.1:9222/devtools/page/1",
        "Storage.getCookies",
        {"x": 1},
        msg_id=7,
    )

    assert result == {"id": 7, "result": {"ok": True}}
    assert ws.closed is True
    assert len(ws.timeouts) >= 4
    assert all(timeout > 0 for timeout in ws.timeouts)
    assert ws.timeouts == sorted(ws.timeouts, reverse=True)
    sent = json.loads(ws.sent[0])
    assert sent == {"id": 7, "method": "Storage.getCookies", "params": {"x": 1}}


def test_net06_cdp_continuous_unrelated_events_hit_monotonic_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _AdvancingWs:
        def __init__(self) -> None:
            self.now = 1000.0
            self.timeouts: list[float] = []
            self.recv_calls = 0
            self.closed = False

        def monotonic(self) -> float:
            return self.now

        def settimeout(self, timeout: float) -> None:
            self.timeouts.append(timeout)

        def send(self, _raw: str) -> None:
            pass

        def recv(self) -> str:
            self.recv_calls += 1
            self.now += 3.0
            return json.dumps({"method": "Runtime.consoleAPICalled", "params": {}})

        def close(self) -> None:
            self.closed = True

    ws = _AdvancingWs()
    monkeypatch.setattr(browser_login, "time", ws)
    monkeypatch.setattr(
        browser_login.socket,
        "create_connection",
        lambda *_args, **_kwargs: _DummySocket(),
    )
    monkeypatch.setattr(
        browser_login.websocket,
        "create_connection",
        lambda *_args, **_kwargs: ws,
    )

    with pytest.raises(AppError) as exc_info:
        browser_login._cdp_call(
            "ws://localhost:9222/devtools/page/1",
            "Storage.getCookies",
        )

    assert exc_info.value.code == "cdp_error"
    assert ws.closed is True
    assert 0 < ws.recv_calls < 10
    assert all(timeout > 0 for timeout in ws.timeouts)


def test_net06_cdp_timeout_exceptions_convert_to_cdp_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _TimeoutWs:
        def settimeout(self, _timeout: float) -> None:
            pass

        def send(self, _raw: str) -> None:
            pass

        def recv(self) -> str:
            raise websocket.WebSocketTimeoutException("timed out")

        def close(self) -> None:
            pass

    monkeypatch.setattr(browser_login, "time", _Clock([100.0]))
    monkeypatch.setattr(
        browser_login.socket,
        "create_connection",
        lambda *_args, **_kwargs: _DummySocket(),
    )
    monkeypatch.setattr(
        browser_login.websocket,
        "create_connection",
        lambda *_args, **_kwargs: _TimeoutWs(),
    )

    with pytest.raises(AppError) as exc_info:
        browser_login._cdp_call(
            "ws://127.0.0.1:9222/devtools/page/1",
            "Storage.getCookies",
        )
    assert exc_info.value.code == "cdp_error"


def test_net06_cdp_event_cap_prevents_unbounded_busy_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _InfiniteEventsWs(_FakeCdpWs):
        def recv(self) -> str:
            return json.dumps({"method": "Runtime.consoleAPICalled", "params": {}})

    ws = _InfiniteEventsWs([])
    monkeypatch.setattr(browser_login, "_CDP_MAX_MESSAGES", 8)
    monkeypatch.setattr(browser_login, "time", _Clock([100.0]))
    monkeypatch.setattr(
        browser_login.socket,
        "create_connection",
        lambda *_args, **_kwargs: _DummySocket(),
    )
    monkeypatch.setattr(
        browser_login.websocket,
        "create_connection",
        lambda *_args, **_kwargs: ws,
    )

    with pytest.raises(AppError) as exc_info:
        browser_login._cdp_call(
            "ws://127.0.0.1:9222/devtools/page/1",
            "Storage.getCookies",
        )
    assert exc_info.value.code == "cdp_error"
    assert ws.closed is True


# ---------------------------------------------------------------------------
# NET-07: _list_cdp_pages handles malformed /json/version and /json/list
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "version_body",
    [
        b"null",
        b"[]",
        b"not-json",
        b"123",
        b'"text"',
        b"{}",
        b'{"User-Agent": null}',
    ],
)
def test_net07_list_cdp_pages_handles_malformed_version(
    monkeypatch: pytest.MonkeyPatch,
    version_body: bytes,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/json/version"
        return httpx.Response(
            200,
            content=version_body,
            headers={"Content-Type": "application/json"},
        )

    _patch_client_transport(monkeypatch, handler)
    assert browser_login._list_cdp_pages(9222) == []


@pytest.mark.parametrize(
    "list_body",
    [
        b"null",
        b"{}",
        b"not-json",
        b"123",
        b'"text"',
    ],
)
def test_net07_list_cdp_pages_handles_malformed_list(
    monkeypatch: pytest.MonkeyPatch,
    list_body: bytes,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/json/version":
            return httpx.Response(200, json={"User-Agent": "Chrome/120.0"})
        assert request.url.path == "/json/list"
        return httpx.Response(
            200,
            content=list_body,
            headers={"Content-Type": "application/json"},
        )

    _patch_client_transport(monkeypatch, handler)
    assert browser_login._list_cdp_pages(9222) == []


def test_net07_list_cdp_pages_filters_pages_and_preserves_valid_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page = {
        "type": "page",
        "url": f"https://{config.TRONCLASS_HOST}/user/index",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/json/version":
            return httpx.Response(200, json={"User-Agent": "Edg/120.0"})
        assert request.url.path == "/json/list"
        return httpx.Response(
            200,
            json=[page, {"type": "background_page"}, {"type": "page"}, 42, None],
        )

    _patch_client_transport(monkeypatch, handler)
    assert browser_login._list_cdp_pages(9222) == [page, {"type": "page"}]


def test_net07_list_cdp_pages_non_200_responses_return_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_client_transport(
        monkeypatch,
        lambda _request: httpx.Response(503, content=b"unavailable"),
    )
    assert browser_login._list_cdp_pages(9222) == []


# ---------------------------------------------------------------------------
# XM-01: non-ASCII digits in content-length must not reach int()
# ---------------------------------------------------------------------------


def test_xm01_content_length_non_ascii_digits_do_not_raise(tmp_path: Path) -> None:
    body = b"%PDF-1.7\nnon-ascii content length"
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            content=body,
            headers={
                b"Content-Type": b"application/pdf",
                b"Content-Length": "²".encode("latin-1"),
            },
        )
    )
    dest = tmp_path / "nonascii-length.pdf"

    path, _headers, _final_url = stream_download_verified(
        f"https://{config.TRONCLASS_HOST}/download/token",
        dest,
        allowed_hosts=config.ALLOWED_AUTH_HOSTS,
        max_bytes=4096,
        transport=transport,
        expect_pdf=True,
    )

    assert path == dest
    assert dest.read_bytes() == body
