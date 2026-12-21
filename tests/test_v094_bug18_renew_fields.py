"""Regression tests for Issue #14 BUG-18 library renewal fields."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _format_loan
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="bug18-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _loans_response(loans: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "status": "ok",
            "data": {"loans": {"loan": loans, "showMore": ["N"]}},
        },
    )


def test_bug18_format_loan_prefers_stripped_loan_id_over_id() -> None:
    preferred = _format_loan({"id": " row-1 ", "loanId": " L1 "})
    assert preferred["loan_id"] == "L1"
    assert _format_loan({"id": " ROW-2 "})["loan_id"] == "ROW-2"
    assert _format_loan({"loanId": "  ", "id": " ROW-3 "})["loan_id"] == "ROW-3"


def test_bug18_format_loan_reads_renewed_and_renew_status() -> None:
    renewed_status = _format_loan({"loanId": "L1", "renewStatus": "Y"})
    assert renewed_status["renewed"] == "Y"
    assert renewed_status["details"]["renewStatus"] == "Y"
    assert _format_loan({"loanId": "L2", "renewStatus": "N"})["renewed"] == "N"
    assert _format_loan({"loanId": "L3", "renewed": "Y"})["renewed"] == "Y"


def test_bug18_format_loan_can_renew_takes_precedence_over_renew() -> None:
    assert _format_loan({"loanId": "L1", "canRenew": False, "renew": "Y"})["can_renew"] is False
    assert _format_loan({"loanId": "L2", "canRenew": "N", "renew": "Y"})["can_renew"] is False
    assert _format_loan({"loanId": "L3", "canRenew": "", "renew": "Y"})["can_renew"] is False
    assert _format_loan({"loanId": "L4", "canRenew": None, "renew": "Y"})["can_renew"] is True
    assert _format_loan({"loanId": "L5", "renew": "Y"})["can_renew"] is True


def test_bug18_preview_and_active_lookup_match_stripped_loan_ids() -> None:
    get_calls = 0
    post_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal get_calls, post_calls
        if request.url.path.endswith("/myaccount/loans"):
            get_calls += 1
            return _loans_response(
                [
                    {"id": "row-1", "loanId": " L1 ", "title": "Preferred", "canRenew": True},
                    {"loanId": " L2 ", "title": "Stripped", "canRenew": True},
                ]
            )
        if request.url.path.endswith("/myaccount/renew_loans"):
            post_calls += 1
            return httpx.Response(500)
        return httpx.Response(404)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))

    found_l1 = client._find_active_loan(" L1 ")
    found_l2 = client._find_active_loan(" L2 ")
    assert found_l1 is not None
    assert found_l1["loan_id"] == "L1"
    assert found_l2 is not None
    assert found_l2["loan_id"] == "L2"

    preview = client.renew_loans(loan_id=" L2 ", submit=False)
    assert preview["status"] == "preview"
    assert preview["action"] == "renew_one"
    assert preview["loan_id"] == "L2"
    assert [loan["loan_id"] for loan in preview["loans"]] == ["L2"]
    assert get_calls == 3
    assert post_calls == 0


def test_bug18_preview_rejects_can_renew_false_even_when_renew_is_y() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return _loans_response(
            [{"loanId": "L1", "title": "Book", "canRenew": False, "renew": "Y"}]
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(loan_id="L1", submit=False)
    assert exc_info.value.code == "loan_not_renewable"


@pytest.mark.parametrize(
    ("renew_status", "expected_renewed"),
    [
        ("Y", 1),
        ("N", 0),
    ],
)
def test_bug18_renew_response_uses_renew_status_and_matches_stripped_loan_id(
    renew_status: str,
    expected_renewed: int,
) -> None:
    posted_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path.endswith("/myaccount/renew_loans")
        posted_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loan": [
                            {
                                "id": "row-1",
                                "loanId": " L1 ",
                                "title": "Book",
                                "renewStatus": renew_status,
                            }
                        ]
                    }
                },
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    result = client.renew_loans(loan_id=" L1 ", submit=True)

    assert posted_bodies == [{"id": "L1", "lang": "zh_TW"}]
    assert result["renewed_count"] == expected_renewed
    assert result["not_renewed_count"] == 1 - expected_renewed
    assert result["all_renewed"] is (expected_renewed == 1)
    assert result["loan_id"] == "L1"
    assert [loan["loan_id"] for loan in result["loans"]] == ["L1"]
    assert result["loans"][0]["renewed"] == renew_status
    if expected_renewed:
        assert result["message"] == "續借成功。"
    else:
        assert "未核准續借" in result["message"]
