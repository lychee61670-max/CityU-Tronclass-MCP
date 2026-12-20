"""Acceptance tests for Primo authentication-expiry classification."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _classify_primo_error,
    _primo_auth_failure,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="acceptance-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


@pytest.mark.parametrize(
    "message",
    [
        "Your session has timed out",
        "Session has timed out due to inactivity",
        "Session is timed out",
        "Session timed out",
        "Login expired",
        "Your login has expired",
        "Login is expired",
        "Login timed out",
        "Authentication timeout",
        "Authentication timed out",
        "Authentication has timed out",
        "Authentication has expired",
        "Token has timed out",
        "Please log in again",
        "Please sign in again",
        "Re-authentication required",
    ],
)
def test_acceptance_primo_auth_expiry_phrases_without_auth_code(message: str) -> None:
    payload = {
        "status": "FAILED",
        "errors": [{"errorCode": "9999", "errorMessage": message}],
    }
    failed, code, classified_message = _classify_primo_error(payload)
    assert failed is True
    assert code == "9999"
    assert classified_message == message
    assert _primo_auth_failure(code, classified_message) is True


def test_acceptance_primo_auth_expiry_matching_is_case_and_whitespace_normalized() -> None:
    assert _primo_auth_failure("9999", "  YOUR   SESSION HAS TIMED OUT  ") is True
    assert _primo_auth_failure("9999", "LOGIN\nEXPIRED") is True


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "FAILED",
            "reply-code": "9999",
            "reply-text": "Your session has timed out",
        },
        {
            "status": "FAILED",
            "reply-code": "9999",
            "reply-text": "Login expired",
        },
        {
            "status": "FAILED",
            "reply-code": "9999",
            "reply-text": "Authentication timeout",
        },
        {
            "errors": [
                {
                    "errorCode": "9998",
                    "errorMessage": "Session has timed out",
                }
            ]
        },
        {
            "errors": [
                {
                    "errorCode": "9998",
                    "errorMessage": "Please log in again",
                }
            ]
        },
        {
            "errors": [
                {
                    "errorCode": "9998",
                    "errorMessage": "Authentication has expired",
                }
            ]
        },
    ],
)
def test_acceptance_primo_client_requires_login_for_expiry_messages(
    payload: dict[str, Any],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "login-library" in exc_info.value.hint


@pytest.mark.parametrize(
    ("payload", "expected_message"),
    [
        (
            {
                "status": "FAILED",
                "reply-code": "9998",
                "reply-text": "Patron has reached maximum renewal limit",
            },
            "Patron has reached maximum renewal limit",
        ),
        (
            {
                "status": "FAILED",
                "reply-code": "9998",
                "reply-text": "Loan renewal period has expired",
            },
            "Loan renewal period has expired",
        ),
        (
            {
                "errors": [
                    {
                        "errorCode": "9998",
                        "errorMessage": "Patron has reached maximum renewal limit",
                    }
                ]
            },
            "Patron has reached maximum renewal limit",
        ),
        (
            {
                "errors": [
                    {
                        "errorCode": "9998",
                        "errorMessage": "Loan renewal period has expired",
                    }
                ]
            },
            "Loan renewal period has expired",
        ),
    ],
)
def test_acceptance_primo_business_rejections_remain_process_failures(
    payload: dict[str, Any],
    expected_message: str,
) -> None:
    assert _primo_auth_failure("9998", expected_message) is False

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
    assert exc_info.value.message == expected_message


@pytest.mark.parametrize("errors_value", [False, 0, 0.0, "false", "0", None, []])
def test_acceptance_primo_false_or_zero_errors_remain_non_errors(errors_value: Any) -> None:
    assert _classify_primo_error({"status": "ok", "errors": errors_value}) == (False, "", "")


@pytest.mark.parametrize("errors_value", [False, 0, "false", "0"])
def test_acceptance_primo_client_accepts_false_or_zero_errors(errors_value: Any) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "errors": errors_value,
                "data": {"loans": 3, "requests": 0, "fines": 0},
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    result = client.get_counters()
    assert result["ok"] is True
    assert result["counters"]["loans"] == 3


@pytest.mark.parametrize("error_code", ["401", "403", "0002", "0003", "0004"])
def test_acceptance_primo_existing_auth_codes_still_require_login(error_code: str) -> None:
    payload = {
        "status": "FAILED",
        "errors": [{"errorCode": error_code, "errorMessage": "Opaque upstream detail"}],
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
