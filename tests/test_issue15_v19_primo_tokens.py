"""Regression tests for Issue #15 V-19: Primo status tokens and HTTP reason phrases."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import (
    LibraryAccountClient,
    _classify_primo_error,
    _primo_auth_failure,
)
from cityu_tronclass_mcp.library_login import (
    _cached_primo_identity,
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


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="v19-primo-session",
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


def _patch_library_login_transport(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)


@pytest.mark.parametrize(
    "payload",
    [
        {"STATUS": "no_errors", "data": {}},
        {"STATUS": "unexpired", "data": {}},
        {"status": "no_errors", "data": {}},
        {"status": "unexpired", "data": {}},
        {"status": "no_errors"},
        {"status": "unexpired"},
        {"status": "no errors"},
        {"status": "not expired"},
        {"status": "non_expired"},
        {"status": "without_errors"},
        {"data": {"status": "unexpired", "loans": {"loan": []}}},
    ],
)
def test_v19_negated_status_words_are_not_errors(payload: dict[str, Any]) -> None:
    assert _classify_primo_error(payload) == (False, "", "")
    assert _primo_payload_indicates_error(payload) is False


@pytest.mark.parametrize(
    "status_value",
    [
        "session expired",
        "token expired",
        "session_expired",
        "token_expired",
        "not_authorized",
        "unauthorized",
        "FAILED",
        "errorMessage",
        "error_message",
        "not authenticated",
        "not_authenticated",
        "invalid_token",
        "forbidden",
    ],
)
def test_v19_error_status_words_remain_errors(status_value: str) -> None:
    payload = {"status": status_value, "data": {}}
    assert _classify_primo_error(payload)[0] is True
    assert _primo_payload_indicates_error(payload) is True


def test_v19_error_message_field_and_auth_phrases_are_preserved() -> None:
    for message in ("session expired", "token expired", "not_authorized", "unauthorized"):
        assert _primo_auth_failure("", message) is True
    assert _primo_auth_failure("401", "") is True
    assert _primo_auth_failure("403", "") is True
    assert _primo_auth_failure("", "FAILED") is False

    assert _classify_primo_error({"errorMessage": "Session expired", "data": {}}) == (
        True,
        "",
        "Session expired",
    )
    assert _primo_payload_indicates_error({"errorMessage": "Session expired", "data": {}}) is True
    assert _classify_primo_error({"status": "ok", "errorMessage": "", "data": {}}) == (
        False,
        "",
        "",
    )
    assert _primo_payload_indicates_error({"status": "ok", "errorMessage": ""}) is False


@pytest.mark.parametrize(
    "status_code_value",
    [
        "200 OK",
        "204 No Content",
        "201 Created",
        "202 Accepted",
        "299 Custom Reason",
        " 200   OK  ",
        "200 ok",
        "200 No Errors",
    ],
)
@pytest.mark.parametrize("status_key", ["statusCode", "STATUSCODE", "httpStatus", "httpCode"])
def test_v19_http_2xx_reason_strings_are_accepted(
    status_key: str,
    status_code_value: str,
) -> None:
    payload = {status_key: status_code_value, "data": {}}
    assert _classify_primo_error(payload) == (False, "", "")
    assert _primo_payload_indicates_error(payload) is False

    login_payload = {status_key: status_code_value, "data": {"loans": 1}}
    assert _primo_payload_indicates_error(login_payload) is False


@pytest.mark.parametrize(
    "status_code_value",
    [
        "401 Unauthorized",
        "403 Forbidden",
        "404 Not Found",
        "429 Too Many Requests",
        "500 Internal Server Error",
        "503 Service Unavailable",
        "302 Found",
        "500",
        "401",
        "error",
        "FAILED",
        "unauthorized",
        "session expired",
        "token expired",
        "maintenance",
        "200 error",
    ],
)
def test_v19_http_non_2xx_and_error_words_remain_errors(status_code_value: str) -> None:
    payload = {"statusCode": status_code_value, "data": {}}
    assert _classify_primo_error(payload)[0] is True
    assert _primo_payload_indicates_error(payload) is True


@pytest.mark.parametrize("status_code_value", ["no_errors", "unexpired"])
def test_v19_http_status_negated_error_strings_are_not_errors(status_code_value: str) -> None:
    payload = {"statusCode": status_code_value, "data": {}}
    assert _classify_primo_error(payload) == (False, "", "")
    assert _primo_payload_indicates_error(payload) is False


@pytest.mark.parametrize(
    ("status_code_value", "expected_error"),
    [
        (200, False),
        (204, False),
        (299, False),
        (401, True),
        (403, True),
        (500, True),
        ("200", False),
        ("204", False),
        ("299", False),
        ("401", True),
        ("403", True),
        ("500", True),
    ],
)
def test_v19_http_status_numeric_semantics_preserved(
    status_code_value: object,
    expected_error: bool,
) -> None:
    payload = {"statusCode": status_code_value, "data": {}}
    assert (_classify_primo_error(payload)[0] is True) is expected_error
    assert _primo_payload_indicates_error(payload) is expected_error


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ({"statusCode": "401 Unauthorized", "data": {}}, "library_login_required"),
        ({"statusCode": "403 Forbidden", "data": {}}, "library_login_required"),
        ({"statusCode": 401, "data": {}}, "library_login_required"),
        ({"statusCode": 403, "data": {}}, "library_login_required"),
        ({"status": "session expired", "data": {}}, "library_login_required"),
        ({"status": "token expired", "data": {}}, "library_login_required"),
        ({"status": "not_authorized", "data": {}}, "library_login_required"),
        ({"status": "unauthorized", "data": {}}, "library_login_required"),
        ({"statusCode": "500 Internal Server Error", "data": {}}, "library_request_failed"),
        ({"status": "FAILED", "data": {}}, "library_request_failed"),
    ],
)
def test_v19_account_client_preserves_auth_classification(
    payload: dict[str, Any],
    expected_code: str,
) -> None:
    client = _client_with_payload(payload)
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == expected_code


@pytest.mark.parametrize(
    "payload",
    [
        {
            "STATUS": "no_errors",
            "data": {"loans": {"loan": [{"loanId": "L1", "title": "Book"}]}},
        },
        {
            "STATUS": "unexpired",
            "data": {"loans": {"loan": [{"loanId": "L1", "title": "Book"}]}},
        },
        {
            "statusCode": "200 OK",
            "data": {"loans": {"loan": [{"loanId": "L1", "title": "Book"}]}},
        },
        {
            "statusCode": "204 No Content",
            "data": {"loans": {"loan": []}},
        },
    ],
)
def test_v19_account_client_accepts_fixed_tokens_and_reason_phrases(
    payload: dict[str, Any],
) -> None:
    result = _client_with_payload(payload).get_loans()
    assert result["ok"] is True
    assert result["count"] == len(payload["data"]["loans"]["loan"])


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "no_errors", "data": {"personalSettings": {"patronId": "B22000011"}}},
        {"status": "unexpired", "data": {"personalSettings": {"patronId": "B22000011"}}},
        {"statusCode": "200 OK", "data": {"personalSettings": {"patronId": "B22000011"}}},
        {"statusCode": "204 No Content", "data": {"personalSettings": {"patronId": "B22000011"}}},
    ],
)
def test_v19_fetch_primo_reader_id_accepts_fixed_tokens(payload: dict[str, Any]) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert _fetch_primo_reader_id(client) == "B22000011"


@pytest.mark.parametrize(
    "counters_payload",
    [
        {"status": "no_errors", "data": {"loans": 1}},
        {"status": "unexpired", "data": {"loans": 1}},
        {"statusCode": "200 OK", "data": {"loans": 1}},
        {"statusCode": "204 No Content", "data": {"loans": 1}},
    ],
)
def test_v19_verify_primo_cookies_accepts_fixed_tokens(
    monkeypatch: pytest.MonkeyPatch,
    counters_payload: dict[str, Any],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json=counters_payload)
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={
                    "status": "no_errors",
                    "data": {"personalSettings": {"patronId": "B22000011"}},
                },
            )
        return httpx.Response(404)

    _patch_library_login_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value=f"v19-verify-{counters_payload!r}",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is True
    assert _cached_primo_identity(cookies) == account_key_from_identifier("B22000011")


@pytest.mark.parametrize(
    "counters_payload",
    [
        {"statusCode": "401 Unauthorized", "data": {"loans": 1}},
        {"statusCode": "403 Forbidden", "data": {"loans": 1}},
        {"status": "session expired", "data": {"loans": 1}},
        {"status": "token expired", "data": {"loans": 1}},
    ],
)
def test_v19_verify_primo_cookies_rejects_http_errors(
    monkeypatch: pytest.MonkeyPatch,
    counters_payload: dict[str, Any],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json=counters_payload)
        return httpx.Response(404)

    _patch_library_login_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value=f"v19-verify-error-{counters_payload!r}",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is False


@pytest.mark.parametrize(
    "payload",
    [
        {"data": {"code": "1001", "patronId": "B22000011"}},
        {"data": {"code": 401}},
    ],
)
def test_v19_camp2_business_error_codes_still_rejected_in_login(payload: object) -> None:
    assert _primo_payload_indicates_error(payload) is True
    assert _extract_primo_reader_id(payload) == ""


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "errorCode": "0000", "errors": "0000", "data": {}},
        {"status": "ok", "errorCode": "0", "error": "0000", "data": {}},
        {"status": "ok", "errorCode": "0000.00", "data": {}},
        {"status": "0000", "data": {}},
        {"status": "ok", "errorCode": "0000", "data": {"loans": 1}},
        {"status": "ok", "errors": "0000", "data": {"loans": 1}},
        {"status": "ok", "error": "0000", "data": {"loans": 1}},
    ],
)
def test_v19_zero_padded_success_codes_preserved(payload: dict[str, Any]) -> None:
    assert _classify_primo_error(payload) == (False, "", "")
    assert _primo_payload_indicates_error(payload) is False
