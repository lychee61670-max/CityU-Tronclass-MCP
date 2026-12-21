"""Regression tests for Issue #14 BUG-20 Primo status and code semantics."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.library_login import (
    _extract_primo_reader_id,
    _fetch_primo_reader_id,
    _primo_payload_indicates_error,
    _verify_primo_cookies,
    merge_library_cookies,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    StoredCookie,
    account_key_from_identifier,
)

_REAL_HTTPX_CLIENT = httpx.Client


def _patch_httpx_client(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    def factory(*args: Any, **kwargs: Any) -> httpx.Client:
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_HTTPX_CLIENT(*args, **kwargs)

    monkeypatch.setattr(library_login.httpx, "Client", factory)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"status": False, "data": {}}, True),
        ({"status": False, "ok": True, "data": {"loans": 1}}, True),
        ({"status": "false", "data": {}}, True),
        ({"status": True, "data": {}}, False),
        ({"status": True, "ok": False, "data": {}}, True),
        ({"status": "true", "data": {}}, False),
        ({"status": 0, "data": {}}, False),
        ({"status": 1, "data": {}}, False),
        ({"status": 0.0, "data": {}}, False),
        ({"status": 1.0, "data": {}}, False),
        ({"status": 200, "data": {}}, False),
        ({"status": 204, "data": {}}, False),
        ({"status": 299, "data": {}}, False),
        ({"status": 201, "data": {}}, False),
        ({"status": 302, "data": {}}, True),
        ({"status": 401, "data": {}}, True),
        ({"status": 500, "data": {}}, True),
        ({"status": -1, "data": {}}, True),
        ({"status": "0", "data": {}}, False),
        ({"status": "1", "data": {}}, False),
        ({"status": "200", "data": {}}, False),
        ({"status": "201", "data": {}}, False),
        ({"status": "401", "data": {}}, True),
        ({"status": "500", "data": {}}, True),
        ({"status": "error", "data": {}}, True),
    ],
)
def test_bug20_status_bool_and_integer_semantics(
    payload: dict[str, Any],
    expected: bool,
) -> None:
    assert _primo_payload_indicates_error(payload) is expected


@pytest.mark.parametrize(
    ("status_value", "expected"),
    [
        (False, False),
        (True, True),
        (0, True),
        (1, True),
        (200, True),
        (401, False),
        ("1", True),
        ("0", True),
        ("false", False),
    ],
)
def test_bug20_verify_primo_cookies_respects_status_semantics(
    monkeypatch: pytest.MonkeyPatch,
    status_value: object,
    expected: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(
                200,
                json={"status": status_value, "data": {"loans": 1}},
            )
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {"code": "853", "userName": "B22000011"},
                },
            )
        return httpx.Response(404)

    _patch_httpx_client(monkeypatch, handler)
    cookies = [
        StoredCookie(
            name="JSESSIONID",
            value=f"bug20-status-{status_value!r}",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(cookies) is expected


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "data": {"code": "853", "userName": "B22000011"}},
        {"status": "ok", "data": {"code": 853, "userName": "B22000011"}},
        {"status": True, "data": {"code": "853", "userName": "B22000011"}},
        {"status": 1, "data": {"code": "853", "userName": "B22000011"}},
        {"status": 0, "data": {"code": "853", "userName": "B22000011"}},
        {"data": {"code": "853", "userName": "B22000011"}},
    ],
)
def test_bug20_nested_data_code_with_identity_is_not_an_error_code(
    payload: dict[str, Any],
) -> None:
    assert _primo_payload_indicates_error(payload) is False
    assert _extract_primo_reader_id(payload) == "B22000011"


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "error", "data": {"code": "853", "userName": "B22000011"}},
        {"status": False, "data": {"code": "853", "userName": "B22000011"}},
        {"status": "ok", "code": 401, "data": {"userName": "B22000011"}},
        {"status": "ok", "code": "401", "data": {"userName": "B22000011"}},
        {"data": {"code": 401}},
        {"data": {"code": "1001", "patronId": "B22000011"}},
        {"code": 600, "patronId": "B22000011"},
    ],
)
def test_bug20_explicit_error_status_and_top_level_code_still_fail(
    payload: dict[str, Any],
) -> None:
    assert _primo_payload_indicates_error(payload) is True
    assert _extract_primo_reader_id(payload) == ""


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "ok", "data": {"code": "853", "userName": "B22000011"}},
        {"status": 1, "data": {"code": "853", "userName": "B22000011"}},
        {"status": True, "data": {"code": "853", "userName": "B22000011"}},
        {"status": 0, "data": {"code": "853", "userName": "B22000011"}},
    ],
)
def test_bug20_fetch_primo_reader_id_keeps_identity_from_data_code_payload(
    payload: dict[str, Any],
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert _fetch_primo_reader_id(client) == "B22000011"


def test_bug20_verified_identity_preserves_tronclass_and_urp_cookies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/counters"):
            return httpx.Response(
                200,
                json={"status": 1, "data": {"loans": 1}},
            )
        if request.url.path.endswith("/myaccount/personal_settings"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {"code": "853", "userName": "B22000011"},
                },
            )
        return httpx.Response(404)

    _patch_httpx_client(monkeypatch, handler)
    account_key = account_key_from_identifier("B22000011")
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST),
            StoredCookie(
                name="ASP.NET_SessionId",
                value="urp-a",
                domain=config.URP_HOST,
            ),
            StoredCookie(name="OLD_PRIMO", value="old", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_hint="B22****11",
        account_key=account_key,
        tronclass_lineage_id="tc-lineage-a",
        library_account_key=account_key,
    )
    new_primo = [
        StoredCookie(
            name="JSESSIONID",
            value="bug20-primo-identity",
            domain=config.PRIMO_HOST,
        )
    ]
    assert _verify_primo_cookies(new_primo) is True
    verified_key = library_login._cached_primo_identity(new_primo)
    assert verified_key == account_key

    merged = merge_library_cookies(
        existing,
        new_primo,
        library_account_key=verified_key,
    )
    domains = {cookie.domain for cookie in merged.cookies}
    assert domains == {
        config.TRONCLASS_HOST,
        config.URP_HOST,
        config.PRIMO_HOST,
    }
    assert merged.account_key == account_key
    assert merged.library_account_key == account_key
    assert any(
        cookie.name == "JSESSIONID" and cookie.value == "bug20-primo-identity"
        for cookie in merged.cookies
    )
