"""Regression tests for Issue #15 V-09: Primo single-record detail fields."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    _PRIMO_SINGLE_RECORD_KEYS,
    LibraryAccountClient,
    _extract_items,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="v09-primo-session",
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
    "record",
    [
        {"dueDate": "2026-02-01"},
        {"loanDate": "2026-01-01"},
        {"dueTime": "23:59"},
        {"returnDate": "2026-01-15"},
        {"callNumber": "QA76"},
        {"author": "Knuth"},
        {"year": "1997"},
        {"publicationDate": "1997"},
        {"fineDate": "2026-01-01"},
        {"requestDate": "2026-01-05"},
        {"expiryDate": "2026-02-05"},
        {"location": "Main Library"},
        {"library": "Main Library"},
        {"libraryName": "Main Library"},
        {"mainLocation": "Main Library"},
        {"subLocation": "Main Library"},
        {"renew": "Y"},
        {"renewed": "N"},
        {"renewStatus": "RENEWED"},
        {"renewMessage": "Not renewable"},
        {"canRenew": True},
        {"fineComment": "Lost item"},
        {"pickupLocation": "Taipa Library"},
        {"placeInQueue": 2},
        {"queuePosition": 2},
        {"canCancel": True},
        {"holdStatus": "READY"},
    ],
)
def test_issue15_v09_detail_only_single_record_is_kept(record: dict[str, Any]) -> None:
    assert _extract_items({"loans": {"loan": record}}, ("loan", "loans")) == [record]
    assert _extract_items({"fines": {"fine": record}}, ("fine", "fines")) == [record]
    assert _extract_items({"requests": {"request": record}}, ("request", "requests")) == [record]


def test_issue15_v09_single_record_fields_are_registered() -> None:
    for key in (
        "dueDate",
        "loanDate",
        "callNumber",
        "author",
        "fineDate",
        "requestDate",
        "expiryDate",
    ):
        assert key.lower() in _PRIMO_SINGLE_RECORD_KEYS


@pytest.mark.parametrize(
    "container",
    [
        {"fineSum": "0.00", "currency": "MOP", "status": "ok", "showMore": "N"},
        {"fineSum": "50.00", "currency": "MOP"},
        {"amount": "0.00", "sum": "0.00"},
        {"amount": "12.50", "currency": "MOP", "status": "ok"},
        {"status": "ok"},
        {"showMore": ["N"], "count": 0, "total": 0},
        {"hasMore": "N", "timezone": "Asia/Macau", "hasAlerts": False},
        {},
    ],
)
def test_issue15_v09_summary_only_containers_still_do_not_create_ghosts(
    container: dict[str, Any],
) -> None:
    assert _extract_items({"fines": container}, ("fine", "fines")) == []
    assert _extract_items({"loans": container}, ("loan", "loans")) == []
    assert _extract_items({"requests": container}, ("request", "requests")) == []


def test_issue15_v09_get_fines_keeps_single_detail_record_and_amount() -> None:
    payload = {
        "data": {
            "fines": {
                "fine": {
                    "fineDate": "2026-01-01",
                    "fineSum": "50.00",
                    "currency": "MOP",
                }
            }
        }
    }
    result = _client_with_payload(payload).get_fines()
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["total_fines"] == 50.0
    fine = result["items"][0]
    assert fine["fine_date"] == "2026-01-01"
    assert fine["amount"] == 50.0
    assert fine["fineSum"] == "50.00"
    assert fine["currency"] == "MOP"


def test_issue15_v09_get_loans_keeps_single_detail_record_dates_and_author() -> None:
    payload = {
        "data": {
            "loans": {
                "loan": {
                    "dueDate": "2026-02-01",
                    "loanDate": "2026-01-01",
                    "callNumber": "QA76",
                    "author": "Knuth",
                }
            }
        }
    }
    result = _client_with_payload(payload).get_loans()
    assert result["ok"] is True
    assert result["count"] == 1
    loan = result["loans"][0]
    assert loan["due_date"] == "2026-02-01"
    assert loan["loan_date"] == "2026-01-01"
    assert loan["call_number"] == "QA76"
    assert loan["author"] == "Knuth"


def test_issue15_v09_get_requests_keeps_single_detail_record_dates() -> None:
    payload = {
        "status": "ok",
        "data": {
            "requests": {
                "request": {
                    "requestDate": "2026-01-05",
                    "expiryDate": "2026-02-05",
                    "callNumber": "QA76",
                    "author": "Tanenbaum",
                    "pickupLocation": "Taipa Library",
                    "placeInQueue": 2,
                }
            }
        },
    }
    result = _client_with_payload(payload).get_requests()
    assert result["ok"] is True
    assert result["count"] == 1
    item = result["items"][0]
    assert item["request_date"] == "2026-01-05"
    assert item["expiry_date"] == "2026-02-05"
    assert item["pickup_location"] == "Taipa Library"
    assert item["place_in_queue"] == 2
    assert item["author"] == "Tanenbaum"


def test_issue15_v09_direct_single_loan_without_nested_wrapper_is_kept() -> None:
    payload = {
        "status": "ok",
        "data": {
            "loans": {
                "dueDate": "2026-02-01",
                "loanDate": "2026-01-01",
                "author": "Knuth",
            }
        },
    }
    result = _client_with_payload(payload).get_loans()
    assert result["count"] == 1
    assert result["loans"][0]["due_date"] == "2026-02-01"
    assert result["loans"][0]["author"] == "Knuth"


def test_issue15_v09_nested_data_error_still_wins_over_detail_record() -> None:
    payload = {
        "status": "ok",
        "data": {
            "loans": {"loan": {"dueDate": "2026-02-01", "author": "Knuth"}},
            "errors": [{"errorCode": "401", "errorMessage": "Not authenticated"}],
        },
    }
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
