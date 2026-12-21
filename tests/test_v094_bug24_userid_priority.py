"""Regression tests for Issue #14 BUG-24: student/login ids outrank internal userid."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import browser_login, config, library_login
from cityu_tronclass_mcp.auth import (
    _ACCOUNT_ID_KEYS,
    KeycloakCasAuth,
    _extract_account_identifier,
)
from cityu_tronclass_mcp.browser_login import (
    _account_identifier_from_user_payload,
    _verify_and_find_timetable_url,
)
from cityu_tronclass_mcp.library_login import _extract_primo_reader_id
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    StoredCookie,
    account_key_from_identifier,
    mask_account,
)

_REAL_HTTPX_CLIENT = httpx.Client
_STUDENT_ID = "B22091234"
_INTERNAL_USER_ID = 85584
_USER_ID_TEXT = str(_INTERNAL_USER_ID)


def test_bug24_auth_account_id_keys_place_userid_after_explicit_identifiers() -> None:
    userid_index = _ACCOUNT_ID_KEYS.index("userid")
    for explicit_key in (
        "userno",
        "username",
        "loginname",
        "loginid",
        "studentid",
        "studentno",
        "studentnumber",
        "staffno",
        "preferredusername",
        "upn",
    ):
        assert userid_index > _ACCOUNT_ID_KEYS.index(explicit_key)


@pytest.mark.parametrize(
    "payload",
    [
        {"user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID},
        {"userId": _INTERNAL_USER_ID, "studentId": _STUDENT_ID},
        {"userid": _USER_ID_TEXT, "studentno": _STUDENT_ID},
        {"user_id": _USER_ID_TEXT, "student_number": _STUDENT_ID},
        {"data": {"user": {"user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID}}},
        {"data": [{"user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID}]},
    ],
)
def test_bug24_student_identifiers_outrank_userid_in_both_chains(payload: object) -> None:
    assert _extract_account_identifier(payload) == _STUDENT_ID
    assert _account_identifier_from_user_payload(payload) == _STUDENT_ID
    assert _extract_primo_reader_id(payload) == _STUDENT_ID


@pytest.mark.parametrize(
    "identifier_key",
    [
        "user_no",
        "username",
        "loginname",
        "student_id",
        "student_no",
        "student_number",
    ],
)
def test_bug24_shared_explicit_identifier_fields_outrank_userid(identifier_key: str) -> None:
    payload = {"user_id": _INTERNAL_USER_ID, identifier_key: _STUDENT_ID}
    assert _extract_account_identifier(payload) == _STUDENT_ID
    assert _account_identifier_from_user_payload(payload) == _STUDENT_ID


@pytest.mark.parametrize(
    "identifier_key",
    ["login_id", "staff_no", "preferred_username", "upn"],
)
def test_bug24_auth_explicit_identifier_fields_outrank_userid(identifier_key: str) -> None:
    payload = {"user_id": _INTERNAL_USER_ID, identifier_key: _STUDENT_ID}
    assert _extract_account_identifier(payload) == _STUDENT_ID


@pytest.mark.parametrize("identifier_key", ["account", "login"])
def test_bug24_browser_login_fields_outrank_userid(identifier_key: str) -> None:
    payload = {"user_id": _INTERNAL_USER_ID, identifier_key: _STUDENT_ID}
    assert _account_identifier_from_user_payload(payload) == _STUDENT_ID


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"user_id": _INTERNAL_USER_ID}, _USER_ID_TEXT),
        ({"userId": _USER_ID_TEXT}, _USER_ID_TEXT),
        ({"data": {"user": {"user_id": _INTERNAL_USER_ID}}}, _USER_ID_TEXT),
        ({"user_id": _INTERNAL_USER_ID, "student_no": "None"}, _USER_ID_TEXT),
        ({"user_id": _INTERNAL_USER_ID, "student_no": "null"}, _USER_ID_TEXT),
        ({"user_id": _INTERNAL_USER_ID, "student_no": None}, _USER_ID_TEXT),
        ({"user_id": _INTERNAL_USER_ID, "student_no": False}, _USER_ID_TEXT),
        ({"user_id": _INTERNAL_USER_ID, "student_no": "   "}, _USER_ID_TEXT),
    ],
)
def test_bug24_userid_remains_fallback_when_it_is_the_only_usable_id(
    payload: object,
    expected: str,
) -> None:
    assert _extract_account_identifier(payload) == expected
    assert _account_identifier_from_user_payload(payload) == expected


@pytest.mark.parametrize("value", [None, False, "", "  ", "None", "none", "null", "undefined"])
def test_bug24_placeholder_userid_is_still_rejected(value: object) -> None:
    payload = {"user_id": value}
    assert _extract_account_identifier(payload) == ""
    assert _account_identifier_from_user_payload(payload) == ""


@pytest.mark.parametrize(
    "payload",
    [
        {"error": "not_authenticated", "user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID},
        {
            "errors": [{"errorCode": "401"}],
            "user_id": _INTERNAL_USER_ID,
            "student_no": _STUDENT_ID,
        },
        {"code": 401, "user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID},
        {"ok": False, "user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID},
        {"statusCode": 500, "user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID},
    ],
)
def test_bug24_error_envelopes_still_reject_identities(payload: dict[str, Any]) -> None:
    assert _extract_account_identifier(payload) == ""
    assert _account_identifier_from_user_payload(payload) == ""


def test_bug24_auth_import_uses_student_number_not_internal_userid() -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                json={"user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID},
            )
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=tc-cookie")
    assert requested_paths == ["/api/user"]
    assert record.account_key == account_key_from_identifier(_STUDENT_ID)
    assert record.account_key != account_key_from_identifier(_USER_ID_TEXT)
    assert record.account_hint == mask_account(_STUDENT_ID)


def test_bug24_browser_verify_uses_student_number_for_permissions_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"semesters": []})
        if request.url.path == "/user/index":
            return httpx.Response(200, text="<html><body>no app loader</body></html>")
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                json={"user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID},
            )
        if request.url.path == f"/api/users/{_STUDENT_ID}/permissions":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(browser_login.httpx, "Client", factory)
    cookies = [StoredCookie(name="session", value="abc123", domain=config.TRONCLASS_HOST)]
    hint, timetable_url, account_key = _verify_and_find_timetable_url(cookies)
    assert hint == mask_account(_STUDENT_ID)
    assert timetable_url is None
    assert account_key == account_key_from_identifier(_STUDENT_ID)
    assert f"/api/users/{_STUDENT_ID}/permissions" in requested_paths
    assert f"/api/users/{_USER_ID_TEXT}/permissions" not in requested_paths


def test_bug24_same_student_relogin_preserves_library_cookies() -> None:
    student_key = account_key_from_identifier(_STUDENT_ID)
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="old-tc", domain=config.TRONCLASS_HOST),
            StoredCookie(name="JSESSIONID", value="primo-library", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_key=student_key,
        library_account_key=student_key,
    )
    incoming = SessionRecord(
        cookies=[StoredCookie(name="session", value="new-tc", domain=config.TRONCLASS_HOST)],
        auth_method="browser_sso",
        account_key=account_key_from_identifier(
            _extract_account_identifier(
                {"user_id": _INTERNAL_USER_ID, "student_no": _STUDENT_ID}
            )
        ),
    )
    merged = library_login._merge_preserving_existing_library(existing, incoming)
    assert {(cookie.name, cookie.domain) for cookie in merged.cookies} == {
        ("session", config.TRONCLASS_HOST),
        ("JSESSIONID", config.PRIMO_HOST),
    }
    assert merged.library_account_key == student_key


def test_bug24_different_student_relogin_still_clears_library_cookies() -> None:
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="old-tc", domain=config.TRONCLASS_HOST),
            StoredCookie(name="JSESSIONID", value="primo-library", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_key=account_key_from_identifier(_STUDENT_ID),
        library_account_key=account_key_from_identifier(_STUDENT_ID),
    )
    incoming = SessionRecord(
        cookies=[StoredCookie(name="session", value="new-tc", domain=config.TRONCLASS_HOST)],
        auth_method="browser_sso",
        account_key=account_key_from_identifier("B22099999"),
    )
    merged = library_login._merge_preserving_existing_library(existing, incoming)
    assert {(cookie.name, cookie.domain) for cookie in merged.cookies} == {
        ("session", config.TRONCLASS_HOST),
    }
    assert merged.library_account_key == ""
