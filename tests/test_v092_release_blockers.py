"""Regression coverage for the pre-release acceptance blockers."""

from __future__ import annotations

import httpx
import pytest

from cityu_tronclass_mcp import auth as auth_module
from cityu_tronclass_mcp.auth import KeycloakCasAuth, _payload_indicates_error
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import sanitize_table_rows


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 600, "username": "B22000011"},
        {"code": 1001, "username": "B22000011"},
        {"code": 10001, "username": "B22000011"},
        {"code": "600", "username": "B22000011"},
        {"code": "10001", "username": "B22000011"},
        {"code": -1, "username": "B22000011"},
        {"data": {"code": 1001, "user_no": "B22000011"}},
        {"statusCode": "maintenance", "username": "B22000011"},
    ],
)
def test_acceptance_auth_error_envelopes_reject_non_2xx_business_codes(
    payload: dict[str, object],
) -> None:
    assert _payload_indicates_error(payload)
    assert auth_module._extract_account_identifier(payload) == ""


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 0, "user_no": "B22000011"},
        {"code": 200, "user_no": "B22000011"},
        {"code": 204, "user_no": "B22000011"},
        {"code": "299", "user_no": "B22000011"},
        {"statusCode": "ok", "user_no": "B22000011"},
        {"statusCode": "success", "user_no": "B22000011"},
        # Numeric `code` nested inside an identity container may be a user code,
        # not an HTTP/business status.
        {"user": {"code": 20220001, "username": "B22000011"}},
        {"data": {"user": {"code": "20220001", "user_no": "B22000011"}}},
    ],
)
def test_acceptance_auth_success_and_scoped_identity_codes_are_not_errors(
    payload: dict[str, object],
) -> None:
    assert not _payload_indicates_error(payload)
    assert auth_module._extract_account_identifier(payload) == "B22000011"


def test_acceptance_auth_verify_rejects_code_1001_envelope() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 1001, "username": "B22000011"})

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        auth.import_cookie_header("session=EXPIRED")
    assert exc_info.value.code == "auth_verify_failed"


def test_acceptance_single_row_horizontal_headers_are_not_redacted() -> None:
    row = ["姓名", "階段X", "電郵", "狀態"]
    assert sanitize_table_rows([row]) == [row]
    # Real single-row vertical name/value tables must still redact the value.
    assert sanitize_table_rows([["姓名", "張三"]]) == [["姓名", "<redacted>"]]
    assert sanitize_table_rows([["姓名", "張三", "狀態", "電郵確認"]]) == [
        ["姓名", "<redacted>", "狀態", "電郵確認"]
    ]
