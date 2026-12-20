"""Regression tests for v0.9.3 audit finding P0-01 (identity verification)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.auth import KeycloakCasAuth, _extract_account_identifier
from cityu_tronclass_mcp.browser_login import _account_identifier_from_user_payload
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_login import _extract_primo_reader_id
from cityu_tronclass_mcp.vault import StoredCookie, account_key_from_identifier

_REAL_HTTPX_CLIENT = httpx.Client


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"data": {"personalSettings": {"userName": None, "patronId": "B22000022"}}},
            "B22000022",
        ),
        (
            {"data": {"personalSettings": {"userName": "None", "patronId": "B22000022"}}},
            "B22000022",
        ),
        (
            {"data": {"personalSettings": {"userName": " null ", "patronId": "B22000022"}}},
            "B22000022",
        ),
        (
            {"data": {"personalSettings": {"userName": False, "patronId": "B22000022"}}},
            "B22000022",
        ),
        ({"data": {"personalSettings": {"userName": None}}}, ""),
        ({"user": {"user_no": "None", "username": "null"}}, ""),
    ],
)
def test_p0_01_primo_identity_ignores_null_and_placeholder_values(
    payload: object,
    expected: str,
) -> None:
    assert _extract_primo_reader_id(payload) == expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "patronId": "20220001",
                "language": {"code": "zh_TW"},
                "institution": {"id": "853CUM_INST"},
            },
            "20220001",
        ),
        ({"patronId": "20220001", "language": {"code": "zh_TW"}}, "20220001"),
        ({"patronId": "20220001", "institution": {"id": "853CUM_INST"}}, "20220001"),
        ({"code": 200, "id": 401}, ""),
        ({"data": {"language": {"code": "zh_TW"}, "patronId": "20220001"}}, "20220001"),
        ({"data": {"personalSettings": {"id": "B22000011"}}}, "B22000011"),
        ({"user": {"id": "B22000011"}}, "B22000011"),
        ({"patronId": "20220001", "userName": "B22000011"}, "B22000011"),
        ({"patronId": "20220001", "code": "zh_TW"}, "20220001"),
    ],
)
def test_p0_01_primo_identity_scopes_code_and_id_to_identity_containers(
    payload: object,
    expected: str,
) -> None:
    assert _extract_primo_reader_id(payload) == expected


def test_p0_01_primo_verify_does_not_cache_none_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json={"status": "ok", "data": {"loans": 1}})
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "personalSettings": {
                            "userName": None,
                            "patronId": "B22000022",
                        }
                    },
                },
            )
        return httpx.Response(404)

    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value="primo-null-username-p0-01",
            domain=config.PRIMO_HOST,
        )
    ]
    assert library_login._verify_primo_cookies(cookies) is True
    cached = library_login._cached_primo_identity(cookies)
    assert cached == account_key_from_identifier("B22000022")
    assert cached != account_key_from_identifier("None")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"data": {"user": {"username": None, "user_no": "B22000011"}}}, "B22000011"),
        ({"username": "None", "user_no": None}, ""),
        ({"username": "null", "user_no": " None "}, ""),
        ({"code": 401}, ""),
        ({"code": "401"}, ""),
        ({"code": "B22000011"}, ""),
        ({"language": {"code": "zh_TW"}}, ""),
        ({"data": {"user": {"code": "B22000011"}}}, "B22000011"),
        ({"user": {"code": "B22000011"}}, "B22000011"),
        ({"profile": {"code": "B22000011"}}, "B22000011"),
        ({"data": {"user": {"username": "None", "user_no": "B22000011"}}}, "B22000011"),
    ],
)
def test_p0_01_auth_identity_ignores_placeholders_and_scopes_code(
    payload: object,
    expected: str,
) -> None:
    assert _extract_account_identifier(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 401, "message": "Unauthorized"},
        {"code": "401", "message": "Unauthorized"},
        {"error": "not_authenticated"},
        {"errors": [{"errorCode": "401"}]},
        {"ok": False, "data": {"user_no": "B22000011"}},
        {"success": False, "username": "B22000011"},
        {"code": 403, "username": "B22000011"},
        {"statusCode": 401, "data": {"user": {"user_no": "B22000011"}}},
        {"statusCode": "500", "data": {"user": {"user_no": "B22000011"}}},
        {"httpStatus": 500, "data": {"user": {"user_no": "B22000011"}}},
        {"httpCode": "403", "username": "B22000011"},
        {"statusCode": 302, "username": "B22000011"},
        {},
        {"success": True},
        {"status": "ok"},
        {"data": {}},
        {"user": {"user_no": None, "username": "None"}},
        {"semesters": None},
    ],
)
def test_p0_01_auth_verify_session_rejects_error_and_empty_shells(
    payload: dict[str, Any],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        auth.import_cookie_header("session=EXPIRED")
    assert exc_info.value.code == "auth_verify_failed"


def test_p0_01_auth_verify_session_accepts_valid_semesters_or_profile() -> None:
    def semesters_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(200, json={"code": 401, "message": "Unauthorized"})
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"semesters": []})
        return httpx.Response(404)

    semesters_auth = KeycloakCasAuth(transport=httpx.MockTransport(semesters_handler))
    semesters_record = semesters_auth.import_cookie_header("session=tc-cookie")
    assert semesters_record.auth_method == "cookie_import"
    assert semesters_record.account_key == ""

    def me_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(200, json={"error": "not_authenticated"})
        if request.url.path == "/api/users/me":
            return httpx.Response(200, json={"data": {"user": {"user_no": "B22091234"}}})
        return httpx.Response(404)

    me_auth = KeycloakCasAuth(transport=httpx.MockTransport(me_handler))
    me_record = me_auth.import_cookie_header("session=tc-cookie")
    assert me_record.account_key == account_key_from_identifier("B22091234")
    assert me_record.account_hint == "B22****34"

    def errors_false_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"errors": False, "user_no": "B22095678"})

    errors_false_auth = KeycloakCasAuth(transport=httpx.MockTransport(errors_false_handler))
    errors_false_record = errors_false_auth.import_cookie_header("session=tc-cookie")
    assert errors_false_record.account_key == account_key_from_identifier("B22095678")


def test_p0_01_auth_verify_session_does_not_hash_placeholder_identity() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"id": 42, "name": "Test Student", "username": None, "user_no": "None"},
        )

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=tc-cookie")
    assert record.account_key == ""
    assert record.account_hint == ""
    assert record.account_key != account_key_from_identifier("None")
    assert record.account_key != account_key_from_identifier("none")


@pytest.mark.parametrize(
    ("payload", "expected_identifier"),
    [
        ({"statusCode": 200, "data": {"user": {"user_no": "B22091234"}}}, "B22091234"),
        ({"statusCode": "200", "data": {"user": {"user_no": "B22091234"}}}, "B22091234"),
        ({"httpStatus": 200, "data": {"user": {"user_no": "B22091234"}}}, "B22091234"),
        ({"httpCode": "200", "data": {"user": {"user_no": "B22091234"}}}, "B22091234"),
        ({"statusCode": 204, "user_no": "B22091234"}, "B22091234"),
        ({"httpStatus": 299, "username": "B22091234"}, "B22091234"),
    ],
)
def test_p0_01_auth_verify_session_treats_2xx_status_codes_as_success(
    payload: dict[str, Any],
    expected_identifier: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=tc-cookie")
    assert record.account_key == account_key_from_identifier(expected_identifier)


def test_p0_01_auth_verify_session_accepts_2xx_semesters_envelope() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"statusCode": 200, "semesters": []})
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=tc-cookie")
    assert record.auth_method == "cookie_import"
    assert record.account_key == ""


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"user": {"user_no": None, "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": "None", "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": "null", "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": False, "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": "None", "username": "null"}}, ""),
        ({"data": {"user": {"user_no": None, "username": "B22000011"}}}, "B22000011"),
        ({"user": None}, ""),
        ([], ""),
    ],
)
def test_p0_01_browser_identity_ignores_null_and_placeholder_values(
    payload: object,
    expected: str,
) -> None:
    assert _account_identifier_from_user_payload(payload) == expected
