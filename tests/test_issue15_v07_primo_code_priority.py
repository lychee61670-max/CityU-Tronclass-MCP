"""Regression tests for Issue #15 V-07: generic Primo `code` priority."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.library_login import (
    _PRIMO_IDENTITY_KEYS,
    _cached_primo_identity,
    _extract_primo_reader_id,
    _fetch_primo_reader_id,
    _verify_primo_cookies,
)
from cityu_tronclass_mcp.vault import StoredCookie, account_key_from_identifier

_REAL_HTTPX_CLIENT = httpx.Client


def _patch_httpx_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)


def test_v07_code_ranks_after_real_identity_keys_but_stays_as_fallback() -> None:
    assert "code" in _PRIMO_IDENTITY_KEYS
    code_index = _PRIMO_IDENTITY_KEYS.index("code")
    for key in ("identifier", "account", "accountid", "accountno", "id", "sub"):
        assert code_index > _PRIMO_IDENTITY_KEYS.index(key)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {"data": {"personalSettings": {"code": "853", "id": "B22000011"}}},
            "B22000011",
        ),
        (
            {"status": "ok", "data": {"personalSettings": {"code": "853", "id": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"personalSettings": {"code": "853", "sub": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"personalSettings": {"code": "853", "identifier": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"account": {"code": "853", "accountId": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"account": {"code": "853", "accountNo": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"personalSettings": {"code": "853", "account": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"personalSettings": {"code": "853", "accountId": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"personalSettings": {"code": "853", "accountNo": "B22000011"}}},
            "B22000011",
        ),
        (
            {"data": {"personalSettings": {"accountId": "B22000011", "code": "853"}}},
            "B22000011",
        ),
    ],
)
def test_v07_real_account_keys_outrank_generic_institution_code(
    payload: object,
    expected: str,
) -> None:
    assert _extract_primo_reader_id(payload) == expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"data": {"personalSettings": {"code": "20220001"}}}, "20220001"),
        ({"data": {"personalSettings": {"code": 20220001}}}, "20220001"),
        ({"user": {"code": "20220001"}}, "20220001"),
        ({"user": {"code": 20220001}}, "20220001"),
        ({"data": {"user": {"code": "B22000011"}}}, "B22000011"),
    ],
)
def test_v07_code_only_payloads_still_fall_back_to_code(
    payload: object,
    expected: str,
) -> None:
    assert _extract_primo_reader_id(payload) == expected


def test_v07_different_accounts_with_shared_code_get_distinct_account_keys() -> None:
    first = _extract_primo_reader_id(
        {"data": {"personalSettings": {"code": "853", "id": "B22000011"}}}
    )
    second = _extract_primo_reader_id(
        {"data": {"personalSettings": {"code": "853", "id": "B22000022"}}}
    )
    assert first == "B22000011"
    assert second == "B22000022"
    assert account_key_from_identifier(first) != account_key_from_identifier(second)
    assert account_key_from_identifier(first) != account_key_from_identifier("853")
    assert account_key_from_identifier(second) != account_key_from_identifier("853")


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            {
                "data": {
                    "personalSettings": {
                        "userName": "B22000011",
                        "patronId": "B22000022",
                        "id": "B22000033",
                        "code": "853",
                    }
                }
            },
            "B22000011",
        ),
        (
            {
                "status": "ok",
                "data": {
                    "personalSettings": {
                        "studentno": "20220001",
                        "userName": "B22000011",
                        "id": "B22000022",
                        "code": "853",
                    }
                },
            },
            "20220001",
        ),
        (
            {
                "status": "ok",
                "data": {
                    "personalSettings": {
                        "patronId": "20220001",
                        "userName": "B22000011",
                        "id": "B22000022",
                        "code": "853",
                    }
                },
            },
            "B22000011",
        ),
        (
            {
                "data": {
                    "personalSettings": {
                        "code": "None",
                        "id": " null ",
                        "patronId": "undefined",
                    }
                }
            },
            "",
        ),
        (
            {
                "data": {
                    "personalSettings": {
                        "userName": None,
                        "patronId": "B22000022",
                        "code": "853",
                    }
                }
            },
            "B22000022",
        ),
    ],
)
def test_v07_existing_identity_priority_and_placeholder_filtering_preserved(
    payload: object,
    expected: str,
) -> None:
    assert _extract_primo_reader_id(payload) == expected


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "FAILED", "data": {"personalSettings": {"code": "853", "id": "B22000011"}}},
        {"status": "error", "data": {"personalSettings": {"code": "853", "id": "B22000011"}}},
        {"errors": [{"errorCode": "401"}], "data": {"personalSettings": {"code": "853", "id": "B22000011"}}},
        {"error": "not_authenticated", "data": {"personalSettings": {"code": "853", "id": "B22000011"}}},
        {"code": 401, "data": {"personalSettings": {"code": "853", "id": "B22000011"}}},
        {"data": {"personalSettings": {"code": "None", "id": "undefined"}}},
    ],
)
def test_v07_error_envelopes_and_placeholders_still_yield_no_identity(
    payload: object,
) -> None:
    assert _extract_primo_reader_id(payload) == ""


def test_v07_fetch_primo_reader_id_prefers_id_over_code() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": {"personalSettings": {"code": "853", "id": "B22000011"}},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert _fetch_primo_reader_id(client) == "B22000011"


def test_v07_verified_cookie_identity_uses_id_not_shared_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identities = {"B22000011": "B22000011", "B22000022": "B22000022"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(200, json={"status": "ok", "data": {"loans": 1}})
        if request.url.path.endswith("/myaccount/personal_settings"):
            cookie_header = request.headers.get("cookie", "")
            for marker, identifier in identities.items():
                if f"JSESSIONID={marker}" in cookie_header:
                    return httpx.Response(
                        200,
                        json={
                            "status": "ok",
                            "data": {
                                "personalSettings": {
                                    "code": "853",
                                    "id": identifier,
                                }
                            },
                        },
                    )
            return httpx.Response(404)
        return httpx.Response(404)

    _patch_httpx_client(monkeypatch, handler)
    cookies_a = [
        StoredCookie(
            name="JSESSIONID",
            value="B22000011",
            domain=config.PRIMO_HOST,
        )
    ]
    cookies_b = [
        StoredCookie(
            name="JSESSIONID",
            value="B22000022",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies_a) is True
    assert _verify_primo_cookies(cookies_b) is True
    key_a = _cached_primo_identity(cookies_a)
    key_b = _cached_primo_identity(cookies_b)
    assert key_a == account_key_from_identifier("B22000011")
    assert key_b == account_key_from_identifier("B22000022")
    assert key_a != key_b
    assert key_a != account_key_from_identifier("853")
    assert key_b != account_key_from_identifier("853")
