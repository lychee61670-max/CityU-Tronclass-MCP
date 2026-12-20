"""Regression tests for Issue #13 P1-20 Primo error classification."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _classify_primo_error
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

_REAL_HTTPX_CLIENT = httpx.Client


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="p1-20-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _patch_library_login_transport(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)


@pytest.mark.parametrize(
    "errors_value",
    [False, 0, 0.0, None, "", "false", "0", "no", [], {}],
)
def test_p1_20_classifier_accepts_empty_false_and_zero_errors(errors_value: object) -> None:
    assert _classify_primo_error({"status": "ok", "errors": errors_value}) == (False, "", "")


@pytest.mark.parametrize("errors_value", [False, 0, "false", "0"])
def test_p1_20_library_request_accepts_false_or_zero_errors(errors_value: object) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "errors": errors_value,
                "data": {"loans": 2, "requests": 1, "fines": 0},
            },
        )

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    result = client.get_counters()
    assert result["ok"] is True
    assert result["counters"]["loans"] == 2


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
def test_p1_20_business_rejections_preserve_request_failed_message(
    payload: dict[str, Any],
    expected_message: str,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_request_failed"
    assert exc_info.value.message == expected_message


@pytest.mark.parametrize(
    "payload",
    [
        {
            "Status": "FAILED",
            "reply-code": "0002",
            "reply-text": "Patron not logged in",
        },
        {
            "errors": [
                {
                    "errorCode": "401",
                    "errorMessage": "JWT expired",
                }
            ]
        },
        {
            "errors": [
                {
                    "errorCode": "9999",
                    "errorMessage": "Session has expired",
                }
            ]
        },
        {
            "errors": [
                {
                    "errorCode": "9999",
                    "errorMessage": "Patron not logged",
                }
            ]
        },
    ],
)
def test_p1_20_genuine_auth_failures_still_require_library_login(
    payload: dict[str, Any],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = LibraryAccountClient(_seed_vault(), transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        client.get_loans()
    assert exc_info.value.code == "library_login_required"
    assert "login-library" in exc_info.value.hint


@pytest.mark.parametrize("errors_value", [False, 0, "false", "0"])
def test_p1_20_verify_primo_cookies_accepts_false_or_zero_errors(
    monkeypatch: pytest.MonkeyPatch,
    errors_value: object,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "errors": errors_value,
                    "data": {"loans": 1},
                },
            )
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {"personalSettings": {"patronId": "B22000011"}},
                },
            )
        return httpx.Response(404)

    _patch_library_login_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value=f"p1-20-verify-{errors_value}",
            domain=config.PRIMO_HOST,
        )
    ]
    assert library_login._verify_primo_cookies(cookies) is True


@pytest.mark.parametrize(
    "errors_value",
    [True, 1, [{"errorCode": "401"}], {"code": "401"}],
)
def test_p1_20_verify_primo_cookies_still_rejects_real_errors(
    monkeypatch: pytest.MonkeyPatch,
    errors_value: object,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "errors": errors_value,
                "data": {"loans": 1},
            },
        )

    _patch_library_login_transport(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value="p1-20-verify-rejected",
            domain=config.PRIMO_HOST,
        )
    ]
    assert library_login._verify_primo_cookies(cookies) is False
