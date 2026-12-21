"""Regression tests for Issue #14 BUG-21 Ex Libris zero-filled success codes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _classify_primo_error,
    _primo_errors_present,
)
from cityu_tronclass_mcp.library_login import (
    _extract_primo_reader_id,
    _fetch_primo_reader_id,
    _primo_payload_indicates_error,
    _verify_primo_cookies,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
)

_REAL_HTTPX_CLIENT = httpx.Client


def _patch_httpx_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="bug21-primo-session",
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
    "value",
    [
        0,
        0.0,
        -0.0,
        "0",
        "0.0",
        "00",
        "000",
        "0000",
        "0000.0",
        "0000.00",
        " 0000 ",
        " 0.0 ",
        "00.000",
        False,
        None,
        "",
    ],
)
def test_bug21_zero_success_codes_are_not_errors(value: object) -> None:
    assert _primo_errors_present(value) is False


@pytest.mark.parametrize(
    "value",
    [
        1,
        -1,
        0.1,
        "1",
        "0001",
        "00.01",
        "0.1",
        "401",
        "abc",
        "ERR",
        "0.0.0",
        True,
    ],
)
def test_bug21_nonzero_and_nonnumeric_values_remain_errors(value: object) -> None:
    assert _primo_errors_present(value) is True


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "errors": "0000", "data": {}},
        {"status": "ok", "errorCode": "0000", "data": {}},
        {"status": "ok", "error": "0000", "data": {}},
        {"status": "ok", "errorCode": "0.0", "data": {}},
        {"status": "ok", "errorCode": "0", "data": {}},
        {"status": "ok", "errorCode": 0, "data": {}},
        {"status": "ok", "errorCode": 0.0, "data": {}},
        {"status": "ok", "errors": "0000.00", "data": {}},
    ],
)
def test_bug21_account_classifier_accepts_zero_success_codes(
    payload: dict[str, Any],
) -> None:
    assert _classify_primo_error(payload) == (False, "", "")


@pytest.mark.parametrize(
    ("payload", "expected_code", "expected_message"),
    [
        ({"status": "ok", "errors": "0001", "data": {}}, "", "0001"),
        ({"status": "ok", "errorCode": "0001", "data": {}}, "0001", ""),
        ({"status": "ok", "error": "0001", "data": {}}, "", "0001"),
        ({"status": "ok", "errors": "abc", "data": {}}, "", "abc"),
        ({"status": "ok", "errorCode": "ERR", "data": {}}, "ERR", ""),
    ],
)
def test_bug21_account_classifier_keeps_nonzero_and_text_errors(
    payload: dict[str, Any],
    expected_code: str,
    expected_message: str,
) -> None:
    assert _classify_primo_error(payload) == (True, expected_code, expected_message)


def test_bug21_account_client_accepts_zero_success_code_envelope() -> None:
    payload = {
        "status": "ok",
        "errorCode": "0000",
        "errors": "0000",
        "data": {"loans": {"loan": [{"loanId": "L1", "title": "Book"}]}},
    }
    result = _client_with_payload(payload).get_loans()
    assert result["ok"] is True
    assert result["count"] == 1
    assert result["loans"][0]["loan_id"] == "L1"


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "errorCode": "0001", "data": {}},
        {"status": "ok", "errors": "upstream failure", "data": {}},
    ],
)
def test_bug21_account_client_still_rejects_real_errors(
    payload: dict[str, Any],
) -> None:
    with pytest.raises(AppError) as exc_info:
        _client_with_payload(payload).get_loans()
    assert exc_info.value.code == "library_request_failed"


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "errorCode": "0000", "data": {"loans": 1}},
        {"status": "ok", "errorCode": "0", "data": {"loans": 1}},
        {"status": "ok", "errorCode": "0.0", "data": {"loans": 1}},
        {"status": "ok", "errorCode": 0, "data": {"loans": 1}},
        {"status": "ok", "errorCode": 0.0, "data": {"loans": 1}},
        {"status": "ok", "errors": "0000", "data": {"loans": 1}},
        {"status": "ok", "error": "0000", "data": {"loans": 1}},
    ],
)
def test_bug21_login_payload_accepts_zero_success_codes(
    payload: dict[str, Any],
) -> None:
    assert _primo_payload_indicates_error(payload) is False


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "errorCode": "0001", "data": {"loans": 1}},
        {"status": "ok", "errors": "0001", "data": {"loans": 1}},
        {"status": "ok", "error": "boom", "data": {"loans": 1}},
        {"status": "ok", "errorCode": "abc", "data": {"loans": 1}},
    ],
)
def test_bug21_login_payload_keeps_real_errors(payload: dict[str, Any]) -> None:
    assert _primo_payload_indicates_error(payload) is True


@pytest.mark.parametrize(
    "error_code",
    ["0", "0000", "0.0", "0000.00", 0, 0.0],
)
def test_bug21_verify_primo_cookies_accepts_zero_success_codes(
    monkeypatch: pytest.MonkeyPatch,
    error_code: object,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "errorCode": error_code,
                    "data": {"loans": 1},
                },
            )
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "errorCode": "0000",
                    "data": {"userName": "B22000011"},
                },
            )
        return httpx.Response(404)

    _patch_httpx_client(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value=f"bug21-zero-{error_code!r}",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is True
    assert library_login._cached_primo_identity(cookies) == account_key_from_identifier(
        "B22000011"
    )


@pytest.mark.parametrize("error_code", ["0001", "abc"])
def test_bug21_verify_primo_cookies_rejects_real_errors(
    monkeypatch: pytest.MonkeyPatch,
    error_code: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "errorCode": error_code,
                    "data": {"loans": 1},
                },
            )
        return httpx.Response(404)

    _patch_httpx_client(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value=f"bug21-error-{error_code}",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is False


def test_bug21_reader_id_extraction_accepts_zero_success_code() -> None:
    payload = {
        "status": "ok",
        "errorCode": "0000",
        "data": {"userName": "B22000011"},
    }
    assert _extract_primo_reader_id(payload) == "B22000011"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "errorCode": "0000",
                "data": {"personalSettings": {"patronId": "B22000011"}},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert _fetch_primo_reader_id(client) == "B22000011"


@pytest.mark.parametrize("error_code", ["0001", "abc"])
def test_bug21_reader_id_extraction_rejects_real_errors(error_code: str) -> None:
    payload = {
        "status": "ok",
        "errorCode": error_code,
        "data": {"userName": "B22000011"},
    }
    assert _extract_primo_reader_id(payload) == ""
