"""Regression tests for Issue #15 V-20: Primo renewal success statuses."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _extract_renewal_status,
    _format_loan,
    _has_alerts_in,
    _primo_renewal_succeeded,
    _primo_truthy,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="v20-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client_with_loans(
    loans: Any,
    *,
    path: str = "/myaccount/renew_loans",
) -> tuple[LibraryAccountClient, list[tuple[str, dict[str, Any]]]]:
    posted: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path.endswith(path)
        posted.append((request.url.path, json.loads(request.content.decode("utf-8"))))
        return httpx.Response(
            200,
            json={"status": "ok", "data": {"loans": {"loan": loans}}},
        )

    return (
        LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler)),
        posted,
    )


_SUCCESS_VALUES: list[Any] = [
    "y",
    "Y",
    "yes",
    "YES",
    "true",
    "True",
    "TRUE",
    "1",
    1,
    True,
    "renewed",
    "RENEWED",
    "Renewed",
    " renewed ",
    "success",
    "SUCCESS",
    "succeeded",
    "SUCCEEDED",
    "ok",
    "OK",
]

_NON_SUCCESS_VALUES: list[Any] = [
    "n",
    "N",
    "no",
    "NO",
    "false",
    "False",
    "FALSE",
    "0",
    0,
    False,
    None,
    "",
    "failed",
    "FAILED",
    "error",
    "invalid",
    2,
]


@pytest.mark.parametrize("field", ["renewed", "renewStatus"])
@pytest.mark.parametrize("value", _SUCCESS_VALUES)
def test_v20_renew_one_accepts_verbose_success_statuses(field: str, value: Any) -> None:
    loan: dict[str, Any] = {"loanId": "L1", "title": "Book", field: value}
    client, posted = _client_with_loans([loan])
    result = client.renew_loans(loan_id="L1", submit=True)
    assert result["renewed_count"] == 1
    assert result["not_renewed_count"] == 0
    assert result["all_renewed"] is True
    assert result["message"] == "續借成功。"
    assert result["loans"][0]["renewed"] == value
    assert len(posted) == 1
    assert posted[0][1] == {"id": "L1", "lang": "zh_TW"}


@pytest.mark.parametrize("field", ["renewed", "renewStatus"])
@pytest.mark.parametrize("value", _NON_SUCCESS_VALUES)
def test_v20_renew_one_rejects_non_success_statuses(field: str, value: Any) -> None:
    loan: dict[str, Any] = {"loanId": "L1", "title": "Book", field: value}
    client, posted = _client_with_loans([loan])
    result = client.renew_loans(loan_id="L1", submit=True)
    assert _primo_renewal_succeeded(value) is False
    assert result["renewed_count"] == 0
    assert result["not_renewed_count"] == 1
    assert result["all_renewed"] is False
    assert result["message"] == "已提交續借請求，但圖書館未核准續借；請查看 renewed 欄位。"
    assert len(posted) == 1


def test_v20_renew_all_mixed_verbose_success_counts_and_message() -> None:
    loans = [
        {"loanId": "L1", "title": "One", "renewStatus": "RENEWED"},
        {"loanId": "L2", "title": "Two", "renewed": "success"},
        {"loanId": "L3", "title": "Three", "renewStatus": "SUCCESS"},
        {"loanId": "L4", "title": "Four", "renewStatus": "FAILED"},
        {"loanId": "L5", "title": "Five", "renewed": "N"},
    ]
    client, posted = _client_with_loans(loans, path="/myaccount/renew_all_loans")
    result = client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1", "L2", "L3", "L4", "L5"])
    assert result["renewed_count"] == 3
    assert result["not_renewed_count"] == 2
    assert result["all_renewed"] is False
    assert result["message"] == "已提交全部續借請求；其中 3 項續借成功、2 項未成功。"
    assert [loan["loan_id"] for loan in result["loans"]] == [
        "L1",
        "L2",
        "L3",
        "L4",
        "L5",
    ]
    assert [loan["renewed"] for loan in result["loans"]] == [
        "RENEWED",
        "success",
        "SUCCESS",
        "FAILED",
        "N",
    ]
    assert posted[0][1] == {"lang": "zh_TW"}


def test_v20_renew_all_all_verbose_success_message() -> None:
    loans = [
        {"loanId": "L1", "title": "One", "renewStatus": "RENEWED"},
        {"loanId": "L2", "title": "Two", "renewed": "OK"},
    ]
    client, _ = _client_with_loans(loans, path="/myaccount/renew_all_loans")
    result = client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1", "L2"])
    assert result["renewed_count"] == 2
    assert result["not_renewed_count"] == 0
    assert result["all_renewed"] is True
    assert result["message"] == "已提交全部續借請求；全部項目續借成功。"


def test_v20_single_record_and_renew_status_work_together() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {
                    "loans": {
                        "loanId": "L1",
                        "title": "Single Book",
                        "renewStatus": "RENEWED",
                    }
                },
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    one = client.renew_loans(loan_id="L1", submit=True)
    assert one["renewed_count"] == 1
    assert one["all_renewed"] is True
    every = client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1"])
    assert every["renewed_count"] == 1
    assert every["all_renewed"] is True


@pytest.mark.parametrize(
    "data",
    [
        {"loans": {"loan": []}},
        {"loans": {}},
        {},
    ],
)
def test_v20_renew_all_empty_result_still_unknown(data: dict[str, Any]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "ok", "data": data})

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(renew_all=True, submit=True, expected_loan_ids=["L1"])
    assert exc_info.value.code == "library_renew_result_unknown"


def test_v20_renew_one_missing_target_still_unknown_even_with_renewed_status() -> None:
    client, _ = _client_with_loans(
        [{"loanId": "L1", "title": "Other", "renewStatus": "RENEWED"}]
    )
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(loan_id="L2", submit=True)
    assert exc_info.value.code == "library_renew_result_unknown"
    assert "L2" in exc_info.value.message


@pytest.mark.parametrize(
    ("record", "expected_renewed"),
    [
        ({"renewed": "Y", "renewStatus": "FAILED"}, True),
        ({"renewed": "N", "renewStatus": "RENEWED"}, False),
    ],
)
def test_v20_renewed_field_keeps_precedence_over_renew_status(
    record: dict[str, Any],
    expected_renewed: bool,
) -> None:
    client, _ = _client_with_loans([{"loanId": "L1", "title": "Book", **record}])
    result = client.renew_loans(loan_id="L1", submit=True)
    assert result["renewed_count"] == (1 if expected_renewed else 0)
    assert result["not_renewed_count"] == (0 if expected_renewed else 1)
    assert result["all_renewed"] is expected_renewed


def test_v20_primo_truthy_vocabulary_stays_strict_outside_renewal() -> None:
    for value in ("RENEWED", "SUCCESS", "SUCCEEDED", "OK", "success"):
        assert _primo_truthy(value) is False
        assert _primo_renewal_succeeded(value) is True
    for value in ("Y", "yes", "True", "1", True):
        assert _primo_truthy(value) is True
        assert _primo_renewal_succeeded(value) is True
    assert _format_loan({"loanId": "L1", "canRenew": "RENEWED"})["can_renew"] is False
    assert _format_loan({"loanId": "L2", "canRenew": "SUCCESS"})["can_renew"] is False
    assert _format_loan({"loanId": "L3", "canRenew": "SUCCEEDED"})["can_renew"] is False
    assert _format_loan({"loanId": "L4", "canRenew": "OK"})["can_renew"] is False
    assert _format_loan({"loanId": "L5", "canRenew": "Y"})["can_renew"] is True
    assert _has_alerts_in({"hasAlerts": "SUCCESS"}) is False
    assert _has_alerts_in({"hasAlerts": "RENEWED"}) is False
    assert _has_alerts_in({"hasAlerts": "Y"}) is True


def test_v20_extract_renewal_status_contract_and_precedence_preserved() -> None:
    assert _extract_renewal_status({"renewed": "Y", "renewStatus": "N"}) == "Y"
    assert _extract_renewal_status({"renewed": "N", "renewStatus": "RENEWED"}) == "N"
    assert _extract_renewal_status({"renewStatus": "RENEWED"}) == "RENEWED"
    assert _extract_renewal_status({"Renew_Status": "SUCCESS"}) == "SUCCESS"
    assert _extract_renewal_status({}) is None
    assert _format_loan({"loanId": "L1", "renewStatus": "RENEWED"})["renewed"] == "RENEWED"
