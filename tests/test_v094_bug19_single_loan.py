"""Regression tests for Issue #14 BUG-19 single loan/fine containers."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _extract_items
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="bug19-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client(payload: dict[str, Any]) -> LibraryAccountClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    return LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))


def test_bug19_extract_items_supports_single_record_under_wrapper() -> None:
    loan = {"loanId": "L1", "title": "Single Book"}
    fine = {"fineId": "F1", "title": "Overdue"}
    request = {"requestId": "R1", "title": "Reserved"}
    assert _extract_items({"loans": loan}, ("loan", "loans")) == [loan]
    assert _extract_items({"fines": fine}, ("fine", "fines")) == [fine]
    assert _extract_items({"requests": request}, ("request", "requests")) == [request]


def test_bug19_extract_items_keeps_list_and_nested_unpacking() -> None:
    loan = {"loanId": "L1", "title": "Book"}
    assert _extract_items({"loans": [loan]}, ("loan", "loans")) == [loan]
    assert _extract_items({"loans": {"loan": loan}}, ("loan", "loans")) == [loan]
    assert _extract_items({"loans": {"loan": [loan]}}, ("loan", "loans")) == [loan]
    assert _extract_items({"loans": {"loan": []}}, ("loan", "loans")) == []
    assert _extract_items({"loans": {}}, ("loan", "loans")) == []
    assert _extract_items({"loans": {"loan": {}}}, ("loan", "loans")) == []
    assert _extract_items({"loans": {"showMore": ["N"]}}, ("loan", "loans")) == []


@pytest.mark.parametrize(
    "container",
    [
        {"fineSum": "0.00", "currency": "MOP", "status": "ok", "showMore": "N"},
        {"fineSum": "0.00"},
        {"currency": "MOP"},
        {"status": "ok"},
        {"amount": "0.00", "sum": "0.00"},
        {"showMore": ["N"]},
        {"count": 0, "total": 0},
        {},
    ],
)
def test_bug19_summary_only_fine_containers_do_not_create_ghost_records(
    container: dict[str, Any],
) -> None:
    assert _extract_items({"fines": container}, ("fine", "fines")) == []


@pytest.mark.parametrize(
    "record",
    [
        {"id": "L1"},
        {"loanId": "L1"},
        {"requestId": "R1"},
        {"fineId": "F1"},
        {"recordId": "REC1"},
        {"mmsId": "MMS1"},
        {"title": "Book"},
        {"titleShort": "Book"},
        {"type": "OVERDUE"},
        {"fineType": "OVERDUE"},
        {"requestType": "HOLD"},
        {"message": "Account notice"},
        {"blockMessage": "Blocked"},
        {"blocksMessages": "Blocked"},
        {"description": "Notice"},
    ],
)
def test_bug19_business_fields_still_wrap_single_record(record: dict[str, Any]) -> None:
    assert _extract_items({"fines": record}, ("fine", "fines")) == [record]


def test_bug19_get_loans_keeps_single_loan_object_under_data_loans() -> None:
    payload = {
        "status": "ok",
        "data": {
            "loans": {
                "loanId": "L1",
                "title": "Single Book",
                "canRenew": "Y",
                "showMore": ["N"],
            }
        },
    }
    result = _client(payload).get_loans()
    assert result["ok"] is True
    assert result["count"] == 1
    assert [loan["loan_id"] for loan in result["loans"]] == ["L1"]
    assert result["loans"][0]["title"] == "Single Book"
    assert result["has_more"] is False


def test_bug19_get_fines_empty_summary_container_has_zero_count() -> None:
    payload = {
        "status": "ok",
        "data": {
            "fines": {
                "fineSum": "0.00",
                "currency": "MOP",
                "status": "ok",
                "showMore": "N",
            }
        },
    }
    result = _client(payload).get_fines()
    assert result["ok"] is True
    assert result["count"] == 0
    assert result["items"] == []
    assert result["total_fines"] == 0.0


def test_bug19_renew_single_loan_object_works_for_one_and_all() -> None:
    posted: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posted.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loanId": "L1",
                        "title": "Single Book",
                        "renewStatus": "Y",
                    }
                },
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    one = client.renew_loans(loan_id="L1", submit=True)
    assert one["renewed_count"] == 1
    assert one["all_renewed"] is True
    assert [loan["loan_id"] for loan in one["loans"]] == ["L1"]

    every = client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1"])
    assert every["renewed_count"] == 1
    assert every["all_renewed"] is True
    assert [loan["loan_id"] for loan in every["loans"]] == ["L1"]
    assert [path.rsplit("/", 1)[-1] for path, _ in posted] == [
        "renew_loans",
        "renew_all_loans",
    ]


def test_bug19_renew_preview_reads_single_loan_object() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/myaccount/loans")
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loanId": "L1",
                        "title": "Single Book",
                        "canRenew": True,
                    }
                },
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    preview = client.renew_loans(loan_id="L1", submit=False)
    assert preview["status"] == "preview"
    assert preview["action"] == "renew_one"
    assert [loan["loan_id"] for loan in preview["loans"]] == ["L1"]
