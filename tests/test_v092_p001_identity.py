"""P0-01 regression tests: identity extraction and session verification isolation."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import browser_login, config
from cityu_tronclass_mcp.auth import (
    KeycloakCasAuth,
    _extract_account_identifier,
    _payload_indicates_error,
)
from cityu_tronclass_mcp.browser_login import (
    _account_identifier_from_user_payload,
    _verify_and_find_timetable_url,
)
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import (
    StoredCookie,
    account_key_from_identifier,
)

_REAL_HTTPX_CLIENT = httpx.Client


def _placeholder_keys() -> tuple[str, ...]:
    return tuple(
        account_key_from_identifier(value)
        for value in ("None", "none", "null", "undefined")
    )


def _patch_browser_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(browser_login.httpx, "Client", factory)



# ---------------------------------------------------------------------------
# auth._extract_account_identifier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"data": {"user": {"username": None, "user_no": "B00000153"}}}, "B00000153"),
        ({"username": "None", "user_no": None}, ""),
        ({"username": "null", "user_no": " None "}, ""),
        ({"username": "undefined", "user_no": None}, ""),
        ({"code": 401}, ""),
        ({"code": "401"}, ""),
        ({"code": "B00000153"}, ""),
        ({"language": {"code": "zh_TW"}}, ""),
        ({"data": {"user": {"code": "B00000153"}}}, "B00000153"),
        ({"user": {"code": "B00000153"}}, "B00000153"),
        ({"profile": {"code": "B00000153"}}, "B00000153"),
        ({"data": {"user": {"code": "20220001"}}}, "20220001"),
        ({"data": {"user": {"username": "None", "user_no": "B00000153"}}}, "B00000153"),
        ({"data": {"user": {"user_no": None, "username": False}}}, ""),
        ({"username": "B00000154"}, "B00000154"),
        ({"user_no": "B00000154"}, "B00000154"),
    ],
)
def test_p001_auth_extractor_placeholders_scoping_and_normal_paths(
    payload: object, expected: str
) -> None:
    result = _extract_account_identifier(payload)
    assert result == expected
    assert account_key_from_identifier(result) not in _placeholder_keys()


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 401, "username": "B00000153"},
        {"code": "invalid_token", "username": "B00000153"},
        {"error": "not_authenticated", "username": "B00000153"},
        {"errors": [{"errorCode": "401"}], "username": "B00000153"},
        {"data": {"code": 401}, "username": "B00000153"},
        {"status": "error", "username": "B00000153"},
    ],
)
def test_p001_auth_extractor_rejects_error_envelopes(payload: object) -> None:
    assert _extract_account_identifier(payload) == ""


# ---------------------------------------------------------------------------
# auth.KeycloakCasAuth._verify_session / import_cookie_header
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 401, "message": "Unauthorized"},
        {"code": "401", "message": "Unauthorized"},
        {"error": "not_authenticated"},
        {"errors": [{"errorCode": "401"}]},
        {"ok": False, "data": {"user_no": "B00000153"}},
        {"success": False, "username": "B00000153"},
        {"success": "false", "username": "B00000153"},
        {"code": 403, "username": "B00000153"},
        {"code": "invalid_token", "username": "B00000153"},
        {"status": "not_authorized", "username": "B00000153"},
        {"status": 302, "username": "B00000153"},
        {"statusCode": 401, "data": {"user": {"user_no": "B00000153"}}},
        {"statusCode": "500", "data": {"user": {"user_no": "B00000153"}}},
        {"httpStatus": 500, "data": {"user": {"user_no": "B00000153"}}},
        {"httpCode": "403", "username": "B00000153"},
        {"statusCode": 302, "username": "B00000153"},
        {"data": {"code": 401}, "username": "B00000153"},
        {"data": {"error": "not_authenticated"}, "user_no": "B00000153"},
        {},
        {"success": True},
        {"status": "ok"},
        {"data": {}},
        {"user": {"user_no": None, "username": "None"}},
        {"semesters": None},
    ],
)
def test_p001_auth_verify_session_rejects_error_and_empty_shells(
    payload: dict[str, Any],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        auth.import_cookie_header("session=EXPIRED")
    assert exc_info.value.code == "auth_verify_failed"


@pytest.mark.parametrize(
    "response",
    [
        lambda _request: httpx.Response(200, json=[]),
        lambda _request: httpx.Response(200, json="ok"),
        lambda _request: httpx.Response(200, text="<html>login</html>"),
        lambda _request: httpx.Response(401, json={"user_no": "B00000153"}),
    ],
)
def test_p001_auth_verify_session_rejects_non_object_or_http_errors(
    response: Any,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return response(request)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        auth.import_cookie_header("session=EXPIRED")
    assert exc_info.value.code == "auth_verify_failed"


def test_p001_auth_verify_session_accepts_valid_profile_or_semesters() -> None:
    def profile_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(200, json={"code": 401, "message": "Unauthorized"})
        if request.url.path == "/api/users/me":
            return httpx.Response(200, json={"data": {"user": {"user_no": "B00000154"}}})
        return httpx.Response(404)

    profile_auth = KeycloakCasAuth(transport=httpx.MockTransport(profile_handler))
    profile_record = profile_auth.import_cookie_header("session=tc-cookie")
    assert profile_record.account_key == account_key_from_identifier("B00000154")
    assert profile_record.account_hint == "B00****54"

    def semesters_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(200, json={"code": 401, "message": "Unauthorized"})
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"statusCode": 200, "semesters": []})
        return httpx.Response(404)

    semesters_auth = KeycloakCasAuth(transport=httpx.MockTransport(semesters_handler))
    semesters_record = semesters_auth.import_cookie_header("session=tc-cookie")
    assert semesters_record.auth_method == "cookie_import"
    assert semesters_record.account_key == ""

    def errors_false_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errors": False, "user_no": "B00000070"})

    errors_false_auth = KeycloakCasAuth(
        transport=httpx.MockTransport(errors_false_handler)
    )
    errors_false_record = errors_false_auth.import_cookie_header("session=tc-cookie")
    assert errors_false_record.account_key == account_key_from_identifier("B00000070")


def test_p001_auth_verify_session_never_hashes_placeholder_identity() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": 42,
                "name": "Test Student",
                "username": None,
                "user_no": "None",
            },
        )

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=tc-cookie")
    assert record.account_key == ""
    assert record.account_hint == ""
    assert record.account_key not in _placeholder_keys()


def test_p001_auth_verify_session_accepts_2xx_status_codes() -> None:
    for payload in (
        {"statusCode": 200, "data": {"user": {"user_no": "B00000154"}}},
        {"statusCode": "200", "data": {"user": {"user_no": "B00000154"}}},
        {"httpStatus": 200, "data": {"user": {"user_no": "B00000154"}}},
        {"httpCode": "200", "data": {"user": {"user_no": "B00000154"}}},
    ):

        def handler(_request: httpx.Request, body: dict[str, Any] = payload) -> httpx.Response:
            return httpx.Response(200, json=body)

        auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
        record = auth.import_cookie_header("session=tc-cookie")
        assert record.account_key == account_key_from_identifier("B00000154")


def test_p001_nested_error_helper_detects_wrapped_errors() -> None:
    assert _payload_indicates_error({"data": {"code": 401}, "username": "B00000153"})
    assert _payload_indicates_error({"result": {"error": "not_authenticated"}})
    assert not _payload_indicates_error({"errors": False, "user_no": "B00000070"})


# ---------------------------------------------------------------------------
# browser_login identity extraction and verification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"user": {"user_no": None, "username": "B00000153"}}, "B00000153"),
        ({"user": {"user_no": "None", "username": "B00000153"}}, "B00000153"),
        ({"user": {"user_no": "null", "username": "B00000153"}}, "B00000153"),
        ({"user": {"user_no": "undefined", "username": "B00000153"}}, "B00000153"),
        ({"user": {"user_no": False, "username": "B00000153"}}, "B00000153"),
        ({"user": {"user_no": "None", "username": "null"}}, ""),
        ({"data": {"user": {"user_no": None, "username": "B00000153"}}}, "B00000153"),
        ({"data": [{"user": {"username": "B00000153"}}]}, "B00000153"),
        ({"error": "not_authenticated", "username": "B00000153"}, ""),
        ({"user": {"error": "not_authenticated", "username": "B00000153"}}, ""),
        ({"user": None}, ""),
        ([], ""),
        ({"username": "B00000153"}, "B00000153"),
        ({"user": {"username": "B00000153"}}, "B00000153"),
    ],
)
def test_p001_browser_extractor_placeholders_errors_and_normal_paths(
    payload: object, expected: str
) -> None:
    result = _account_identifier_from_user_payload(payload)
    assert result == expected
    assert account_key_from_identifier(result) not in _placeholder_keys()


def test_p001_browser_verify_rejects_error_semesters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for payload in (
        {"data": {"code": 401}, "semesters": []},
        {"error": "not_authenticated", "semesters": []},
        {"code": 401, "message": "Unauthorized"},
        {},
        {"semesters": None},
    ):

        def handler(_request: httpx.Request, body: dict[str, Any] = payload) -> httpx.Response:
            return httpx.Response(200, json=body)

        _patch_browser_transport(monkeypatch, handler)
        cookies = [
            StoredCookie(name="session", value="EXPIRED", domain=config.TRONCLASS_HOST)
        ]
        with pytest.raises(AppError) as exc_info:
            _verify_and_find_timetable_url(cookies)
        assert exc_info.value.code == "auth_verify_failed"


def test_p001_browser_verify_ignores_placeholder_loadapps_uid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"semesters": []})
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'None')")
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                json={"error": "not_authenticated", "username": "B00000153"},
            )
        return httpx.Response(404)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]
    hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)
    assert hint == ""
    assert timetable_url is None
    assert account_key == ""
    assert account_key not in _placeholder_keys()
    assert "/api/user" in paths


def test_p001_browser_verify_falls_back_to_clean_api_user_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"statusCode": 200, "semesters": []})
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'None')")
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                json={"user": {"user_no": None, "username": "B00000153"}},
            )
        if request.url.path == "/api/users/B00000153/permissions":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]
    hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)
    assert hint == "B00****53"
    assert timetable_url is None
    assert account_key == account_key_from_identifier("B00000153")


def test_p001_browser_verify_normal_loadapps_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"errors": False, "semesters": []})
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'B00000154')")
        if request.url.path == "/api/users/B00000154/permissions":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]
    hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)
    assert hint == "B00****54"
    assert timetable_url is None
    assert account_key == account_key_from_identifier("B00000154")
