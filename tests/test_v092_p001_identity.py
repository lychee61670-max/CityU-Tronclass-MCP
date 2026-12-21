"""P0-01 regression tests: identity extraction and session verification isolation."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import browser_login, config, library_login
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
from cityu_tronclass_mcp.library_login import (
    _extract_primo_reader_id,
    _fetch_primo_reader_id,
    _verify_primo_cookies,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    StoredCookie,
    account_key_from_identifier,
)

_REAL_HTTPX_CLIENT = httpx.Client


def _placeholder_keys() -> tuple[str, ...]:
    return tuple(
        account_key_from_identifier(value)
        for value in ("None", "none", "null", "undefined")
    )


def _patch_library_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)


def _patch_browser_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(browser_login.httpx, "Client", factory)


# ---------------------------------------------------------------------------
# library_login._extract_primo_reader_id
# ---------------------------------------------------------------------------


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
            {
                "data": {
                    "personalSettings": {
                        "userName": "undefined",
                        "patronId": "B22000022",
                    }
                }
            },
            "B22000022",
        ),
        (
            {"data": {"personalSettings": {"userName": False, "patronId": "B22000022"}}},
            "B22000022",
        ),
        ({"data": {"personalSettings": {"userName": None}}}, ""),
        ({"user": {"user_no": "None", "username": "null"}}, ""),
        ({"user": {"user_no": "undefined", "username": " undefined "}}, ""),
    ],
)
def test_p001_primo_ignores_null_and_placeholder_values(
    payload: object, expected: str
) -> None:
    result = _extract_primo_reader_id(payload)
    assert result == expected
    assert account_key_from_identifier(result) not in _placeholder_keys()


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
        ({"user": {"profile": {"id": "B22000011"}}}, "B22000011"),
        ({"user": {"language": {"code": "zh_TW"}, "id": "B22000011"}}, "B22000011"),
        ({"user": {"code": "20220001"}}, "20220001"),
        ({"data": {"personalSettings": {"code": "20220001"}}}, "20220001"),
        ({"data": {"user": {"id": "853CUM_INST"}, "patronId": "20220001"}}, "20220001"),
    ],
)
def test_p001_primo_scopes_code_and_id_to_identity_containers(
    payload: object, expected: str
) -> None:
    assert _extract_primo_reader_id(payload) == expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "studentno": "20220001",
                "userName": "B22000011",
                "language": {"code": "zh_TW"},
            },
            "20220001",
        ),
        (
            {"user": {"id": "853CUM_INST"}, "patronId": "20220001"},
            "20220001",
        ),
        ({"patronId": "20220001", "userName": "B22000011"}, "B22000011"),
        ({"patronId": "20220001"}, "20220001"),
    ],
)
def test_p001_primo_identity_key_priority_is_authoritative(
    payload: object, expected: str
) -> None:
    assert _extract_primo_reader_id(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "FAILED", "patronId": "B22000011"},
        {"status": "ERROR", "data": {"patronId": "B22000011"}},
        {"errors": [{"errorCode": "401"}], "patronId": "B22000011"},
        {"error": "not_authenticated", "patronId": "B22000011"},
        {"code": 401, "patronId": "B22000011"},
        {"statusCode": 500, "data": {"patronId": "B22000011"}},
    ],
)
def test_p001_primo_error_envelopes_never_yield_identity(payload: object) -> None:
    assert _extract_primo_reader_id(payload) == ""


def test_p001_primo_extracts_normal_identifiers() -> None:
    assert _extract_primo_reader_id({"data": {"personalSettings": {"patronId": "20220001"}}}) == "20220001"
    assert (
        _extract_primo_reader_id(
            {"data": {"personalSettings": {"userName": "B22000011", "patronId": "20220001"}}}
        )
        == "B22000011"
    )
    assert _extract_primo_reader_id({"userName": "B22000011"}) == "B22000011"


# ---------------------------------------------------------------------------
# library_login._fetch_primo_reader_id / _verify_primo_cookies
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "FAILED", "patronId": "B22000011"},
        {
            "error": "not_authenticated",
            "data": {"personalSettings": {"patronId": "B22000011"}},
        },
        {
            "code": 401,
            "data": {"personalSettings": {"patronId": "B22000011"}},
        },
        {
            "status": "ok",
            "errors": [{"errorCode": "401"}],
            "data": {"personalSettings": {"patronId": "B22000011"}},
        },
    ],
)
def test_p001_fetch_primo_reader_id_rejects_error_json(payload: dict[str, Any]) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert _fetch_primo_reader_id(client) == ""


@pytest.mark.parametrize(
    "counters_payload",
    [
        {"code": 401, "message": "Unauthorized", "data": {"loans": 1}},
        {"error": "not_authenticated", "data": {}},
        {"status": "error", "data": {"loans": 1}},
        {"status": 401, "data": {"loans": 1}},
        {"statusCode": 401, "data": {"loans": 1}},
        {"success": False, "data": {"loans": 1}},
        {"data": {"code": 401}},
        {"data": {"error": "not_authenticated"}},
    ],
)
def test_p001_verify_primo_cookies_rejects_error_json(
    monkeypatch: pytest.MonkeyPatch, counters_payload: dict[str, Any]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json=counters_payload)
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {"personalSettings": {"patronId": "B22000011"}},
            },
        )

    _patch_library_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value=f"p001-counters-error-{hash(str(counters_payload))}",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is False


def test_p001_verify_primo_cookies_caches_real_identity_not_none(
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

    _patch_library_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value="p001-primo-null-username",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is True
    cached = library_login._cached_primo_identity(cookies)
    assert cached == account_key_from_identifier("B22000022")
    assert cached not in _placeholder_keys()


def test_p001_verify_primo_cookies_normal_compatibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(
                200,
                json={"status": "ok", "errors": False, "data": {"loans": 0}},
            )
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {"personalSettings": {"patronId": "B22000011"}},
                },
            )
        return httpx.Response(404)

    _patch_library_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value="p001-primo-normal",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is True
    assert library_login._cached_primo_identity(cookies) == account_key_from_identifier(
        "B22000011"
    )


# ---------------------------------------------------------------------------
# auth._extract_account_identifier
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"data": {"user": {"username": None, "user_no": "B22000011"}}}, "B22000011"),
        ({"username": "None", "user_no": None}, ""),
        ({"username": "null", "user_no": " None "}, ""),
        ({"username": "undefined", "user_no": None}, ""),
        ({"code": 401}, ""),
        ({"code": "401"}, ""),
        ({"code": "B22000011"}, ""),
        ({"language": {"code": "zh_TW"}}, ""),
        ({"data": {"user": {"code": "B22000011"}}}, "B22000011"),
        ({"user": {"code": "B22000011"}}, "B22000011"),
        ({"profile": {"code": "B22000011"}}, "B22000011"),
        ({"data": {"user": {"code": "20220001"}}}, "20220001"),
        ({"data": {"user": {"username": "None", "user_no": "B22000011"}}}, "B22000011"),
        ({"data": {"user": {"user_no": None, "username": False}}}, ""),
        ({"username": "B22091234"}, "B22091234"),
        ({"user_no": "B22091234"}, "B22091234"),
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
        {"code": 401, "username": "B22000011"},
        {"code": "invalid_token", "username": "B22000011"},
        {"error": "not_authenticated", "username": "B22000011"},
        {"errors": [{"errorCode": "401"}], "username": "B22000011"},
        {"data": {"code": 401}, "username": "B22000011"},
        {"status": "error", "username": "B22000011"},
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
        {"ok": False, "data": {"user_no": "B22000011"}},
        {"success": False, "username": "B22000011"},
        {"success": "false", "username": "B22000011"},
        {"code": 403, "username": "B22000011"},
        {"code": "invalid_token", "username": "B22000011"},
        {"status": "not_authorized", "username": "B22000011"},
        {"status": 302, "username": "B22000011"},
        {"statusCode": 401, "data": {"user": {"user_no": "B22000011"}}},
        {"statusCode": "500", "data": {"user": {"user_no": "B22000011"}}},
        {"httpStatus": 500, "data": {"user": {"user_no": "B22000011"}}},
        {"httpCode": "403", "username": "B22000011"},
        {"statusCode": 302, "username": "B22000011"},
        {"data": {"code": 401}, "username": "B22000011"},
        {"data": {"error": "not_authenticated"}, "user_no": "B22000011"},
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
        lambda _request: httpx.Response(401, json={"user_no": "B22000011"}),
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
            return httpx.Response(200, json={"data": {"user": {"user_no": "B22091234"}}})
        return httpx.Response(404)

    profile_auth = KeycloakCasAuth(transport=httpx.MockTransport(profile_handler))
    profile_record = profile_auth.import_cookie_header("session=tc-cookie")
    assert profile_record.account_key == account_key_from_identifier("B22091234")
    assert profile_record.account_hint == "B22****34"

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
        return httpx.Response(200, json={"errors": False, "user_no": "B22095678"})

    errors_false_auth = KeycloakCasAuth(
        transport=httpx.MockTransport(errors_false_handler)
    )
    errors_false_record = errors_false_auth.import_cookie_header("session=tc-cookie")
    assert errors_false_record.account_key == account_key_from_identifier("B22095678")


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
        {"statusCode": 200, "data": {"user": {"user_no": "B22091234"}}},
        {"statusCode": "200", "data": {"user": {"user_no": "B22091234"}}},
        {"httpStatus": 200, "data": {"user": {"user_no": "B22091234"}}},
        {"httpCode": "200", "data": {"user": {"user_no": "B22091234"}}},
    ):

        def handler(_request: httpx.Request, body: dict[str, Any] = payload) -> httpx.Response:
            return httpx.Response(200, json=body)

        auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
        record = auth.import_cookie_header("session=tc-cookie")
        assert record.account_key == account_key_from_identifier("B22091234")


def test_p001_nested_error_helper_detects_wrapped_errors() -> None:
    assert _payload_indicates_error({"data": {"code": 401}, "username": "B22000011"})
    assert _payload_indicates_error({"result": {"error": "not_authenticated"}})
    assert not _payload_indicates_error({"errors": False, "user_no": "B22095678"})


# ---------------------------------------------------------------------------
# browser_login identity extraction and verification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"user": {"user_no": None, "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": "None", "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": "null", "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": "undefined", "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": False, "username": "B22000011"}}, "B22000011"),
        ({"user": {"user_no": "None", "username": "null"}}, ""),
        ({"data": {"user": {"user_no": None, "username": "B22000011"}}}, "B22000011"),
        ({"data": [{"user": {"username": "B22000011"}}]}, "B22000011"),
        ({"error": "not_authenticated", "username": "B22000011"}, ""),
        ({"user": {"error": "not_authenticated", "username": "B22000011"}}, ""),
        ({"user": None}, ""),
        ([], ""),
        ({"username": "B22000011"}, "B22000011"),
        ({"user": {"username": "B22000011"}}, "B22000011"),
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
                json={"error": "not_authenticated", "username": "B22000011"},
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
                json={"user": {"user_no": None, "username": "B22000011"}},
            )
        if request.url.path == "/api/users/B22000011/permissions":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]
    hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)
    assert hint == "B22****11"
    assert timetable_url is None
    assert account_key == account_key_from_identifier("B22000011")


def test_p001_browser_verify_normal_loadapps_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"errors": False, "semesters": []})
        if request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'B22091234')")
        if request.url.path == "/api/users/B22091234/permissions":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    _patch_browser_transport(monkeypatch, handler)
    cookies = [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]
    hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)
    assert hint == "B22****34"
    assert timetable_url is None
    assert account_key == account_key_from_identifier("B22091234")


# ---------------------------------------------------------------------------
# Cross-account isolation preserves real sessions and never aliases placeholders
# ---------------------------------------------------------------------------


def test_p001_real_identity_preserves_session_but_placeholder_does_not_alias() -> None:
    account_a = account_key_from_identifier("B22000011")
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST),
            StoredCookie(name="ASP.NET_SessionId", value="urp-a", domain=config.URP_HOST),
            StoredCookie(name="JSESSIONID", value="primo-old", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_hint="B22****11",
        account_key=account_a,
        tronclass_lineage_id="tc-lineage-a",
        library_account_key=account_a,
    )
    new_primo = [
        StoredCookie(name="JSESSIONID", value="primo-b", domain=config.PRIMO_HOST)
    ]

    real_reader = _extract_primo_reader_id(
        {"data": {"personalSettings": {"userName": None, "patronId": "B22000011"}}}
    )
    real_merged = library_login.merge_library_cookies(
        existing,
        new_primo,
        library_account_key=account_key_from_identifier(real_reader),
    )
    assert {c.domain for c in real_merged.cookies} == {
        config.TRONCLASS_HOST,
        config.URP_HOST,
        config.PRIMO_HOST,
    }
    assert real_merged.account_key == account_a
    assert real_merged.library_account_key == account_a

    placeholder_reader = _extract_primo_reader_id(
        {"data": {"personalSettings": {"userName": "None", "patronId": None}}}
    )
    assert placeholder_reader == ""
    placeholder_merged = library_login.merge_library_cookies(
        existing,
        new_primo,
        library_account_key=account_key_from_identifier(placeholder_reader),
    )
    assert placeholder_merged.library_account_key == ""
    assert placeholder_merged.library_account_key not in _placeholder_keys()
    assert placeholder_merged.account_key not in _placeholder_keys()
