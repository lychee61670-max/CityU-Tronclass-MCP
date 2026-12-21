"""Regression tests for Issue #14 BUG-02: RFC 6265 ASCII cookie validation."""

from __future__ import annotations

import time
from http.cookiejar import Cookie

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.auth import (
    KeycloakCasAuth,
    _extract_cookies_from_client,
    parse_cookie_header,
)
from cityu_tronclass_mcp.browser_login import filter_allowed_cdp_cookies
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    is_valid_ascii_cookie,
    is_valid_cookie_name,
    is_valid_cookie_value,
    persist_cookie_jar_updates,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

HOST = config.TRONCLASS_HOST


def _jar_cookie(
    name: str,
    value: str,
    domain: str,
    *,
    path: str = "/",
    expires: int | None = None,
) -> Cookie:
    domain_scoped = domain.startswith(".")
    return Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=domain_scoped,
        domain_initial_dot=domain_scoped,
        path=path,
        path_specified=True,
        secure=True,
        expires=expires,
        discard=expires is None,
        comment=None,
        comment_url=None,
        rest={},
        rfc2109=False,
    )


def _seed_vault(cookies: list[StoredCookie]) -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(SessionRecord(cookies=cookies, auth_method="browser_sso"))
    return vault


def test_rfc6265_ascii_cookie_validators() -> None:
    assert is_valid_cookie_name("session")
    assert is_valid_cookie_name("!#$%&'*+-.^_`|~0123456789AZaz")
    for bad_name in (
        "",
        "bad name",
        "bad@name",
        "foo(bar)",
        "foo;bar",
        "foo=bar",
        "張三",
        "bad\nname",
        "bad\x7fname",
    ):
        assert not is_valid_cookie_name(bad_name)

    assert is_valid_cookie_value("abc123")
    assert is_valid_cookie_value("a b~!")
    assert is_valid_cookie_value(" ")
    assert is_valid_cookie_value("~")
    for bad_value in (
        "張三",
        "café",
        "😀",
        "abc\x00def",
        "abc\tdef",
        "abc\ndef",
        "abc\rdef",
        "abc\x7fdef",
    ):
        assert not is_valid_cookie_value(bad_value)

    assert is_valid_ascii_cookie("session", "abc123")
    assert not is_valid_ascii_cookie("session", "張三")
    assert not is_valid_ascii_cookie("bad name", "abc123")


@pytest.mark.parametrize(
    "raw_header",
    [
        "session=valid123; display_name=張三",
        "Cookie: session=valid123; display_name=張三",
        "session=valid123; café=ok",
        "session=valid123; prefs=😀",
        "session=valid123; pref=abc\u00a0def",
        "張三=valid123",
        "session=valid123; 張三=abc",
    ],
)
def test_parse_cookie_header_rejects_non_ascii_values_and_names(raw_header: str) -> None:
    with pytest.raises(AppError) as exc_info:
        parse_cookie_header(raw_header)
    assert exc_info.value.code == "invalid_cookie"


def test_parse_cookie_header_preserves_whitespace_compatibility_and_ascii_values() -> None:
    assert [(c.name, c.value) for c in parse_cookie_header("session=abc123\n")] == [
        ("session", "abc123")
    ]
    assert [(c.name, c.value) for c in parse_cookie_header(" session=abc123 \r\n")] == [
        ("session", "abc123")
    ]
    assert [
        (c.name, c.value)
        for c in parse_cookie_header(
            "\r\nCookie: session=abc123; prefs=dark mode; symbols=!~; empty=\r\n\r\n"
        )
    ] == [
        ("session", "abc123"),
        ("prefs", "dark mode"),
        ("symbols", "!~"),
    ]
    for bad in (
        "session=abc123\nother=1",
        "session=abc123\r\nother=1",
        "session=abc123\tother=1",
        "session=abc123\t",
        "session=abc123\x00",
        "session=abc123\x7f",
    ):
        with pytest.raises(AppError) as exc_info:
            parse_cookie_header(bad)
        assert exc_info.value.code == "invalid_cookie"


def test_import_cookie_header_rejects_non_ascii_before_network() -> None:
    requested: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request)
        return httpx.Response(200, json={"username": "B22091234"})

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    for header in (
        "session=valid123; display_name=張三",
        "Cookie: session=valid123; prefs=澳門",
        "session=valid123; bad\x00value=ok",
    ):
        with pytest.raises(AppError) as exc_info:
            auth.import_cookie_header(header, verify=True)
        assert exc_info.value.code == "invalid_cookie"
    assert requested == []


def test_filter_allowed_cdp_cookies_skips_illegal_cookies_and_keeps_valid_semantics() -> None:
    now = int(time.time())
    raw = [
        {
            "name": "session",
            "value": "good",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "session": False,
            "expires": now + 100,
        },
        {
            "name": "session",
            "value": "澳門城市大學",
            "domain": HOST,
            "hostOnly": True,
            "path": "/",
            "secure": True,
            "httpOnly": True,
            "session": False,
            "expires": now + 9999,
        },
        {
            "name": "prefs",
            "value": "a b~!",
            "domain": f".{HOST}",
            "hostOnly": False,
            "path": "/app",
            "session": True,
        },
        {
            "name": "display_name",
            "value": "張三",
            "domain": HOST,
            "path": "/",
            "session": True,
        },
        {
            "name": "bad\x00name",
            "value": "ok",
            "domain": HOST,
            "path": "/",
            "session": True,
        },
        {
            "name": "bad name",
            "value": "ok",
            "domain": HOST,
            "path": "/",
            "session": True,
        },
        {
            "name": "ctrl_value",
            "value": "a\tb",
            "domain": HOST,
            "path": "/",
            "session": True,
        },
        {
            "name": "del_value",
            "value": "a\x7fb",
            "domain": HOST,
            "path": "/",
            "session": True,
        },
        {
            "name": "ext",
            "value": "g",
            "domain": ".google-analytics.com",
            "path": "/",
        },
    ]
    filtered = filter_allowed_cdp_cookies(raw)
    assert [
        (cookie.name, cookie.value, cookie.domain, cookie.path, cookie.expires)
        for cookie in filtered
    ] == [
        ("session", "good", HOST, "/", now + 100),
        ("prefs", "a b~!", f".{HOST}", "/app", None),
    ]


def test_build_cookie_jar_skips_illegal_cookies_and_preserves_scope_and_expiry() -> None:
    now = int(time.time())
    record = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="abc123", domain=HOST),
            StoredCookie(
                name="domain_prefs",
                value="a b~!",
                domain=f".{HOST}",
                path="/app",
                expires=now + 1000,
            ),
            StoredCookie(name="urp_session", value="urp-ok", domain=config.URP_HOST),
            StoredCookie(name="display_name", value="張三", domain=HOST),
            StoredCookie(name="control_value", value="a\tb", domain=HOST),
            StoredCookie(name="control\x00name", value="ok", domain=HOST),
            StoredCookie(name="bad;name", value="ok", domain=HOST),
            StoredCookie(name="non_ascii_名", value="ok", domain=HOST),
            StoredCookie(
                name="expired",
                value="old",
                domain=HOST,
                expires=now - 10,
            ),
            StoredCookie(name="evil", value="x", domain="evil.example.com"),
        ],
        auth_method="cookie_import",
    )

    jar = build_valid_cookies(record)
    by_name = {cookie.name: cookie for cookie in jar.jar}
    assert set(by_name) == {"session", "domain_prefs", "urp_session"}

    assert by_name["session"].domain == HOST
    assert by_name["session"].domain_specified is False
    assert by_name["session"].domain_initial_dot is False
    assert by_name["session"].path == "/"

    assert by_name["domain_prefs"].domain == f".{HOST}"
    assert by_name["domain_prefs"].domain_specified is True
    assert by_name["domain_prefs"].domain_initial_dot is True
    assert by_name["domain_prefs"].path == "/app"
    assert by_name["domain_prefs"].expires == now + 1000


def test_polluted_vault_client_sends_only_valid_cookies() -> None:
    vault = _seed_vault(
        [
            StoredCookie(name="session", value="abc123", domain=HOST),
            StoredCookie(name="user_display", value="澳門城市大學", domain=HOST),
        ]
    )
    seen_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("cookie"))
        return httpx.Response(200, json={"semesters": []})

    client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    payload, _url = client.get_json("/api/my-semesters")
    assert payload == {"semesters": []}
    assert seen_headers == ["session=abc123"]


def test_all_invalid_vault_cookies_raise_not_authenticated_not_unicode_error() -> None:
    vault = _seed_vault(
        [StoredCookie(name="user_display", value="澳門城市大學", domain=HOST)]
    )
    client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={})),
    )
    with pytest.raises(AppError) as exc_info:
        client.get_raw("/api/my-semesters")
    assert exc_info.value.code == "not_authenticated"


def test_server_non_ascii_set_cookie_is_ignored_and_not_persisted() -> None:
    vault = _seed_vault([StoredCookie(name="session", value="abc", domain=HOST)])
    seen_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("cookie"))
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers=[
                    (b"Location", b"/final"),
                    (b"Set-Cookie", "display_name=張三; Path=/".encode()),
                    (b"Set-Cookie", b"ok=1; Path=/"),
                ],
                text="",
            )
        return httpx.Response(200, json={"ok": True})

    client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    response = client.get_raw("/start")
    assert response.status_code == 200
    assert seen_headers == ["session=abc", "session=abc; ok=1"]

    reloaded = vault.load()
    assert reloaded is not None
    assert sorted(cookie.name for cookie in reloaded.cookies) == ["ok", "session"]
    assert all(cookie.value != "張三" for cookie in reloaded.cookies)


def test_extract_cookies_from_client_and_persist_skip_illegal_cookies() -> None:
    raw_client = httpx.Client()
    raw_client.cookies.jar.set_cookie(_jar_cookie("session", "valid", HOST))
    raw_client.cookies.jar.set_cookie(_jar_cookie("display_name", "張三", HOST))
    raw_client.cookies.jar.set_cookie(_jar_cookie("ctrl", "a\x00b", HOST))
    raw_client.cookies.jar.set_cookie(_jar_cookie("bad name", "ok", HOST))
    try:
        extracted = _extract_cookies_from_client(raw_client)
    finally:
        raw_client.close()
    assert [(cookie.name, cookie.value) for cookie in extracted] == [("session", "valid")]

    vault = _seed_vault([StoredCookie(name="session", value="old", domain=HOST)])
    record = vault.load()
    assert record is not None
    persist_cookie_jar_updates(
        vault,
        record,
        iter(
            [
                _jar_cookie("session", "new", HOST),
                _jar_cookie("display_name", "張三", HOST),
                _jar_cookie("bad name", "ok", HOST),
            ]
        ),
    )
    reloaded = vault.load()
    assert reloaded is not None
    assert [(cookie.name, cookie.value) for cookie in reloaded.cookies] == [
        ("session", "new")
    ]
