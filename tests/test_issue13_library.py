"""Regression tests for Issue #13 campus authentication."""

from __future__ import annotations

import json

import httpx
import pytest

from cityu_tronclass_mcp.auth import (
    KeycloakCasAuth,
    _extract_account_identifier,
    parse_cookie_header,
)
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import account_key_from_identifier


def test_p2_06_parse_cookie_header_rejects_controls_and_invalid_names() -> None:
    for bad in (
        "session=abc\r\nX-Evil: 1",
        "session=abc\nother=1",
        "session=abc\x00",
        "session=abc\x7f",
        "bad name=value",
        "bad@name=value",
        "foo(bar)=value",
        "no_equals",
    ):
        with pytest.raises(AppError) as exc_info:
            parse_cookie_header(bad)
        assert exc_info.value.code == "invalid_cookie"

    cookies = parse_cookie_header("Cookie: session=abc123; _cap_global=xyz")
    assert [(c.name, c.value) for c in cookies] == [
        ("session", "abc123"),
        ("_cap_global", "xyz"),
    ]


def test_p2_06_auth_uid_fallback_parses_nested_and_me_endpoints() -> None:
    assert (
        _extract_account_identifier({"data": {"user": {"user_no": "B22091234"}}})
        == "B22091234"
    )
    assert _extract_account_identifier({"username": "B22091234"}) == "B22091234"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(404)
        if request.url.path == "/api/users/me":
            return httpx.Response(200, json={"data": {"user": {"code": "B22091234"}}})
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=tc-cookie")
    assert record.account_key == account_key_from_identifier("B22091234")
    assert record.account_hint == "B22****34"
    assert json.loads(record.model_dump_json())["auth_method"] == "cookie_import"
