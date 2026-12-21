"""Regression tests for Issue #14 BUG-17 Primo HTTP-200 error envelopes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _classify_primo_error,
    _primo_errors_present,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="bug17-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client_with_payload(payload: dict[str, Any]) -> LibraryAccountClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    ("payload", "expected_code", "expected_message"),
    [
        ({"status": "unauthorized", "data": {}}, "", "unauthorized"),
        ({"status": "expired", "data": {}}, "", "expired"),
        ({"status": "session_expired", "data": {}}, "", "session_expired"),
        ({"status": 401, "data": {}}, "401", ""),
        ({"status": 500, "data": {}}, "500", ""),
        ({"errorCode": "401", "data": {}}, "401", ""),
        ({"error_code": 500, "data": {}}, "500", ""),
        ({"ERROR_CODE": "500", "data": {}}, "500", ""),
        ({"errorMessage": "Session expired", "data": {}}, "", "Session expired"),
        ({"error_message": "Unauthorized", "data": {}}, "", "Unauthorized"),
        ({"error": "unauthorized", "data": {}}, "", "unauthorized"),
        (
            {"error": {"errorCode": "401", "errorMessage": "Token expired"}},
            "401",
            "Token expired",
        ),
        ({"error": True, "data": {}}, "", ""),
        ({"ok": 0, "data": {}}, "", ""),
        ({"ok": 0.0, "data": {}}, "", ""),
        ({"ok": "0", "data": {}}, "", ""),
        ({"ok": False, "data": {}}, "", ""),
        ({"success": 0, "data": {}}, "", ""),
    ],
)
def test_bug17_classifier_detects_http_200_error_envelopes(
    payload: dict[str, Any],
    expected_code: str,
    expected_message: str,
) -> None:
    assert _classify_primo_error(payload) == (True, expected_code, expected_message)


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "errors": False},
        {"status": "ok", "errors": 0},
        {"status": "ok", "errors": ""},
        {"status": "ok", "errors": []},
        {"status": "ok", "errors": {}},
        {"status": "ok", "errors": None},
        {"status": "ok", "errors": "0000"},
        {"status": "ok", "errors": "00.00"},
        {"status": "ok", "error": False},
        {"status": "ok", "error": 0},
        {"status": "ok", "error": 0.0},
        {"status": "ok", "error": ""},
        {"status": "ok", "error": None},
        {"status": "ok", "error": []},
        {"status": "ok", "error": {}},
        {"status": "ok", "errorCode": "0000"},
        {"status": "ok", "error_code": 0},
        {"status": "ok", "errorCode": ""},
        {"status": "ok", "errorMessage": ""},
        {"status": "ok", "errorMessage": None},
        {"status": "ok", "errorMessage": False},
        {"status": "ok", "errorMessage": 0},
        {"status": "ok", "ok": 1},
        {"status": "ok", "ok": True},
        {"status": "ok", "ok": "true"},
        {"status": "ok", "success": True},
        {"status": 200},
        {"status": 204},
        {"status": 0},
        {"status": "200"},
        {"status": 200, "statusCode": 200},
        {"status": "ok", "code": "0000"},
        {"status": "ok", "code": 200},
    ],
)
def test_bug17_classifier_accepts_false_zero_empty_and_success_envelopes(
    payload: dict[str, Any],
) -> None:
    assert _classify_primo_error(payload) == (False, "", "")


@pytest.mark.parametrize(
    ("payload", "expected_code", "expected_message"),
    [
        ({"STATUS": "OK", "ERROR_CODE": "401"}, "401", ""),
        ({"status": "ok", "Error_Code": 500}, "500", ""),
        ({"status": "ok", "Error_Message": "Unauthorized"}, "", "Unauthorized"),
        ({"status": "ok", "ERROR": "Session expired"}, "", "Session expired"),
        ({"Status": "Expired"}, "", "expired"),
        ({"status": "ok", "Ok": 0}, "", ""),
    ],
)
def test_bug17_classifier_is_case_and_underscore_insensitive(
    payload: dict[str, Any],
    expected_code: str,
    expected_message: str,
) -> None:
    assert _classify_primo_error(payload) == (True, expected_code, expected_message)


def test_bug17_existing_p1_20_error_details_are_preserved() -> None:
    assert _classify_primo_error(
        {
            "status": "FAILED",
            "reply-code": "9998",
            "reply-text": "Patron has reached maximum renewal limit",
        }
    ) == (True, "9998", "Patron has reached maximum renewal limit")
    assert _classify_primo_error(
        {"errors": [{"errorCode": "401", "errorMessage": "JWT expired"}]}
    ) == (True, "401", "JWT expired")


@pytest.mark.parametrize("value", ["0000", "00", "0.0", "0000.00", 0, 0.0, False, None, ""])
def test_bug17_zero_success_codes_are_not_errors(value: object) -> None:
    assert _primo_errors_present(value) is False


@pytest.mark.parametrize("value", ["401", "0002", "1", 1, True])
def test_bug17_nonzero_error_codes_remain_errors(value: object) -> None:
    assert _primo_errors_present(value) is True


def test_bug17_normal_data_numeric_values_are_not_scanned() -> None:
    payload = {
        "status": "ok",
        "ok": 1,
        "data": {
            "loans": {
                "loan": [
                    {
                        "loanId": "L1",
                        "title": "Book",
                        "status": 500,
                        "code": 401,
                        "ok": 0,
                        "errorCode": 401,
                        "error": "boom",
                    }
                ]
            },
            "fines": 0,
            "requests": 0,
            "status": 500,
            "statusCode": 401,
            "error": {"errorCode": "401"},
        },
    }
    assert _classify_primo_error(payload) == (False, "", "")

    loans = _client_with_payload(payload).get_loans()
    assert loans["ok"] is True
    assert loans["count"] == 1


def test_bug17_normal_data_zero_counts_are_not_misread_as_ok_zero() -> None:
    payload = {"status": "ok", "data": {"loans": 0, "requests": 0, "fines": 0}}
    assert _classify_primo_error(payload) == (False, "", "")

    result = _client_with_payload(payload).get_counters()
    assert result["ok"] is True
    assert result["counters"] == {"loans": 0, "requests": 0, "fines": 0}


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "ok",
            "errors": "0000",
            "error": False,
            "errorCode": "0000",
            "ok": 1,
            "data": {"loans": {"loan": []}},
        },
        {
            "status": "ok",
            "error": 0,
            "data": {"loans": {"loan": []}},
        },
        {
            "status": "ok",
            "error": "",
            "data": {"loans": {"loan": []}},
        },
        {
            "status": "ok",
            "ok": True,
            "data": {"loans": {"loan": []}},
        },
    ],
)
def test_bug17_client_accepts_false_zero_and_success_code_envelopes(
    payload: dict[str, Any],
) -> None:
    result = _client_with_payload(payload).get_loans()
    assert result["ok"] is True
    assert result["count"] == 0
    assert result["loans"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "unauthorized", "data": {}},
        {"status": "expired", "data": {}},
        {"status": 401, "data": {}},
        {"status": 403, "data": {}},
        {"errorCode": "401", "data": {}},
        {"error_code": 403, "data": {}},
        {"errorMessage": "Unauthorized", "data": {}},
        {"errorMessage": "expired", "data": {}},
        {"error": "unauthorized", "data": {}},
        {"error": {"errorCode": "0002", "errorMessage": "Opaque"}},
        {"ok": 0, "message": "Session expired", "data": {}},
        {"ok": 0, "errorMessage": "Token expired", "data": {}},
    ],
)
def test_bug17_auth_errors_require_library_login(payload: dict[str, Any]) -> None:
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "login-library" in exc_info.value.hint


@pytest.mark.parametrize(
    ("payload", "expected_message"),
    [
        ({"status": "error", "data": {}}, "圖書館系統拒絕了本次操作。"),
        ({"status": 500, "data": {}}, "圖書館系統拒絕了本次操作。"),
        ({"statusCode": 500, "data": {}}, "圖書館系統拒絕了本次操作。"),
        ({"code": 500, "data": {}}, "圖書館系統拒絕了本次操作。"),
        (
            {
                "errorCode": "9998",
                "errorMessage": "Patron has reached maximum renewal limit",
            },
            "Patron has reached maximum renewal limit",
        ),
        (
            {"errorMessage": "Loan renewal period has expired"},
            "Loan renewal period has expired",
        ),
        ({"error": "boom", "data": {}}, "boom"),
        ({"errorMessage": "Internal failure", "data": {}}, "Internal failure"),
        ({"ok": 0, "data": {}}, "圖書館系統拒絕了本次操作。"),
        ({"ok": False, "data": {}}, "圖書館系統拒絕了本次操作。"),
        ({"ok": 0, "errorCode": "500", "data": {}}, "圖書館系統拒絕了本次操作。"),
        (
            {
                "status": "FAILED",
                "reply-code": "9998",
                "reply-text": "Patron has reached maximum renewal limit",
            },
            "Patron has reached maximum renewal limit",
        ),
    ],
)
def test_bug17_non_auth_errors_are_request_failures(
    payload: dict[str, Any],
    expected_message: str,
) -> None:
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
    assert exc_info.value.message == expected_message
