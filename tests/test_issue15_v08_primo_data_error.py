"""Regression tests for Issue #15 V-08 nested Primo ``data`` error envelopes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _classify_primo_error
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="v08-primo-session",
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
    ("payload", "expected"),
    [
        (
            {"data": {"status": "unauthorized", "errorMessage": "Session expired"}},
            (True, "", "unauthorized"),
        ),
        (
            {
                "status": "ok",
                "data": {"errors": [{"errorCode": "401", "errorMessage": "Not authenticated"}]},
            },
            (True, "401", "Not authenticated"),
        ),
        (
            {"status": "ok", "data": {"error": "Session expired"}},
            (True, "", "Session expired"),
        ),
        (
            {"status": "ok", "data": {"statusCode": 500}},
            (True, "500", ""),
        ),
        (
            {
                "status": "ok",
                "data": {
                    "status": "FAILED",
                    "reply-code": "9998",
                    "reply-text": "Nested refusal",
                },
            },
            (True, "9998", "Nested refusal"),
        ),
        (
            {
                "status": "ok",
                "data": {"error": {"errorCode": "4003", "errorMessage": "Session expired"}},
            },
            (True, "4003", "Session expired"),
        ),
        (
            {"status": "ok", "data": {"ok": 0}},
            (True, "", ""),
        ),
    ],
)
def test_issue15_v08_classifier_detects_nested_data_error_envelopes(
    payload: dict[str, Any],
    expected: tuple[bool, str, str],
) -> None:
    assert _classify_primo_error(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        {
            "status": "ok",
            "data": {
                "loans": {
                    "loan": [
                        {
                            "loanId": "L1",
                            "title": "Book",
                            "status": 500,
                            "code": 401,
                            "errorCode": 401,
                            "error": "boom",
                        }
                    ]
                },
                "status": 500,
                "statusCode": 401,
                "code": 401,
                "error": {"errorCode": "401"},
            },
        },
        {
            "status": "ok",
            "data": {
                "fines": {"fine": [{"fineId": "F1", "fineSum": "10.00", "status": 500}]},
                "status": 500,
                "statusCode": 401,
                "error": {"errorCode": "401"},
            },
        },
        {
            "status": "ok",
            "data": {
                "loans": 0,
                "requests": 0,
                "fines": 0,
                "status": 500,
                "statusCode": 401,
                "code": 401,
                "error": {"errorCode": "401"},
            },
        },
    ],
)
def test_issue15_v08_normal_business_data_numeric_values_are_not_errors(
    payload: dict[str, Any],
) -> None:
    assert _classify_primo_error(payload) == (False, "", "")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "status": "ok",
                "data": {
                    "loans": {"loan": []},
                    "errors": [{"errorCode": "401", "errorMessage": "Not authenticated"}],
                },
            },
            (True, "401", "Not authenticated"),
        ),
        (
            {
                "status": "ok",
                "data": {"loans": {"loan": []}, "error": "Session expired"},
            },
            (True, "", "Session expired"),
        ),
        (
            {
                "status": "ok",
                "data": {"fines": {"fine": []}, "status": "unauthorized"},
            },
            (True, "", "unauthorized"),
        ),
        (
            {
                "status": "ok",
                "data": {"fines": {"fine": []}, "errorMessage": "Maintenance"},
            },
            (True, "", "Maintenance"),
        ),
        (
            {
                "status": "ok",
                "data": {
                    "loans": {"loan": []},
                    "error": {"errorCode": "401", "errorMessage": "Token expired"},
                },
            },
            (True, "401", "Token expired"),
        ),
    ],
)
def test_issue15_v08_explicit_errors_inside_resource_data_are_detected(
    payload: dict[str, Any],
    expected: tuple[bool, str, str],
) -> None:
    assert _classify_primo_error(payload) == expected


def test_issue15_v08_top_level_error_priority_is_preserved() -> None:
    payload = {
        "status": "FAILED",
        "reply-code": "9998",
        "reply-text": "Top-level refusal",
        "data": {"status": "unauthorized", "errorMessage": "Session expired"},
    }
    assert _classify_primo_error(payload) == (True, "9998", "Top-level refusal")
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
    assert exc_info.value.message == "Top-level refusal"

    generic_top_level = {
        "ok": 0,
        "data": {"status": "unauthorized", "errorMessage": "Session expired"},
    }
    assert _classify_primo_error(generic_top_level) == (True, "", "")
    client = _client_with_payload(generic_top_level)
    with pytest.raises(AppError) as exc_info:
        client.get_fines()
    assert exc_info.value.code == "library_request_failed"


@pytest.mark.parametrize(
    "payload",
    [
        {"data": {"status": "unauthorized", "errorMessage": "Session expired"}},
        {
            "status": "ok",
            "data": {"errors": [{"errorCode": "401", "errorMessage": "Not authenticated"}]},
        },
        {"status": "ok", "data": {"error": "Session expired"}},
    ],
)
def test_issue15_v08_client_nested_auth_errors_require_login(
    payload: dict[str, Any],
) -> None:
    client = _client_with_payload(payload)
    for fetch in (client.get_loans, client.get_fines):
        with pytest.raises(AppError) as exc_info:
            fetch()
        assert exc_info.value.code == "library_login_required"
        assert "login-library" in exc_info.value.hint


def test_issue15_v08_client_nested_non_auth_error_is_request_failure() -> None:
    payload = {
        "status": "ok",
        "data": {
            "errors": [
                {
                    "errorCode": "9998",
                    "errorMessage": "Patron has reached maximum renewal limit",
                }
            ]
        },
    }
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
    assert exc_info.value.message == "Patron has reached maximum renewal limit"


def test_issue15_v08_client_keeps_real_loans_and_fines_with_numeric_codes() -> None:
    payload = {
        "status": "ok",
        "data": {
            "loans": {
                "loan": [
                    {
                        "loanId": "L1",
                        "title": "Book",
                        "status": 500,
                        "code": 401,
                        "canRenew": "Y",
                    }
                ]
            },
            "fines": {
                "fine": [
                    {
                        "fineId": "F1",
                        "fineSum": "12.50",
                        "status": 500,
                        "code": 401,
                    }
                ]
            },
            "status": 500,
            "statusCode": 401,
            "code": 401,
            "error": {"errorCode": "401"},
        },
    }
    client = _client_with_payload(payload)
    loans = client.get_loans()
    assert loans["ok"] is True
    assert loans["count"] == 1
    assert loans["loans"][0]["loan_id"] == "L1"

    fines = client.get_fines()
    assert fines["ok"] is True
    assert fines["count"] == 1
    assert fines["total_fines"] == 12.5


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "data": {"errors": []}},
        {"status": "ok", "data": {"errors": "0000", "error": False, "errorCode": "0000"}},
        {
            "status": "ok",
            "data": {"loans": {"loan": []}, "errors": False, "error": 0},
        },
        {"status": "ok", "data": []},
        {"status": "ok", "data": "oops"},
    ],
)
def test_issue15_v08_empty_or_non_dict_nested_data_is_not_an_error(
    payload: dict[str, Any],
) -> None:
    assert _classify_primo_error(payload) == (False, "", "")
