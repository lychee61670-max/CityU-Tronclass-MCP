"""Regression tests for Issue #13 P1-05 cookie host/domain bucket handling."""

from __future__ import annotations

import time
from http.cookiejar import Cookie

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.auth import KeycloakCasAuth, _extract_cookies_from_client
from cityu_tronclass_mcp.browser_login import filter_allowed_cdp_cookies
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    persist_cookie_jar_updates,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

HOST = config.TRONCLASS_HOST


def _jar_cookie(
    name: str,
    value: str,
    domain: str,
    *,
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
        path="/",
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


def test_build_valid_cookies_sets_host_only_and_domain_scope_and_skips_expired() -> None:
    record = SessionRecord(
        cookies=[
            StoredCookie(name="host_session", value="host-value", domain=HOST),
            StoredCookie(name="domain_session", value="domain-value", domain=f".{HOST}"),
            StoredCookie(
                name="expired_session",
                value="expired",
                domain=HOST,
                expires=int(time.time()) - 10,
            ),
        ],
        auth_method="cookie_import",
    )
    jar = build_valid_cookies(record)
    by_name = {cookie.name: cookie for cookie in jar.jar}
    assert set(by_name) == {"host_session", "domain_session"}

    host_cookie = by_name["host_session"]
    assert host_cookie.domain == HOST
    assert host_cookie.domain_specified is False
    assert host_cookie.domain_initial_dot is False

    domain_cookie = by_name["domain_session"]
    assert domain_cookie.domain == f".{HOST}"
    assert domain_cookie.domain_specified is True
    assert domain_cookie.domain_initial_dot is True

    # Legacy records serialize without a separate host_only field and are treated
    # as host-only cookies by default.
    legacy = SessionRecord.model_validate(
        {
            "cookies": [{"name": "session", "value": "legacy", "domain": HOST}],
            "auth_method": "browser_sso",
        }
    )
    legacy_cookie = next(iter(build_valid_cookies(legacy).jar))
    assert legacy_cookie.domain_specified is False
    assert legacy_cookie.domain_initial_dot is False

    # Duplicate host/domain entries for the same normalized key collapse to one cookie.
    duplicate = SessionRecord(
        cookies=[
            StoredCookie(name="dup", value="old", domain=HOST),
            StoredCookie(name="dup", value="new", domain=f".{HOST}"),
        ],
        auth_method="browser_sso",
    )
    duplicate_cookies = list(build_valid_cookies(duplicate).jar)
    assert len(duplicate_cookies) == 1
    assert duplicate_cookies[0].value == "new"


def test_host_only_cookie_rotation_does_not_send_duplicate_cookie_header() -> None:
    vault = _seed_vault([StoredCookie(name="session", value="OLD", domain=HOST)])
    seen_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("cookie"))
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers={
                    "Location": f"https://{HOST}/next",
                    "Set-Cookie": f"session=NEW; Path=/; Domain={HOST}; Secure; HttpOnly",
                },
            )
        return httpx.Response(200, json={"ok": True})

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    response = client.get_raw("/start")
    assert response.status_code == 200
    assert seen_headers == ["session=OLD", "session=NEW"]

    reloaded = vault.load()
    assert reloaded is not None
    sessions = [cookie for cookie in reloaded.cookies if cookie.name == "session"]
    assert len(sessions) == 1
    assert sessions[0].value == "NEW"


def test_new_domain_scoped_cookie_is_stored_with_domain_scope_and_sent_once() -> None:
    vault = _seed_vault([StoredCookie(name="other", value="keep", domain=HOST)])

    def first_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Set-Cookie": f"new_session=abc; Path=/; Domain={HOST}; Secure; HttpOnly"},
            json={"ok": True},
        )

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(first_handler))
    client.get_raw("/set")

    reloaded = vault.load()
    assert reloaded is not None
    stored = next(cookie for cookie in reloaded.cookies if cookie.name == "new_session")
    assert stored.domain == f".{HOST}"
    jar = build_valid_cookies(reloaded)
    jar_cookie = next(cookie for cookie in jar.jar if cookie.name == "new_session")
    assert jar_cookie.domain_specified is True
    assert jar_cookie.domain_initial_dot is True

    seen_headers: list[str | None] = []

    def second_handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("cookie"))
        return httpx.Response(200, json={"ok": True})

    next_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(second_handler),
    )
    next_client.get_raw("/next")
    assert len(seen_headers) == 1
    assert seen_headers[0] is not None
    assert set(seen_headers[0].split("; ")) == {"other=keep", "new_session=abc"}


@pytest.mark.parametrize("seed_domain", [HOST, f".{HOST}"])
@pytest.mark.parametrize(
    "set_cookie",
    [
        f"session=; Path=/; Domain={HOST}; Max-Age=0; Secure",
        f"session=; Path=/; Domain={HOST}; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Secure",
        "session=; Path=/; Max-Age=0; Secure",
    ],
)
def test_set_cookie_deletion_removes_cookie_regardless_of_bucket(
    seed_domain: str,
    set_cookie: str,
) -> None:
    vault = _seed_vault([StoredCookie(name="session", value="OLD", domain=seed_domain)])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Set-Cookie": set_cookie}, json={"ok": True})

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    client.get_raw("/delete")

    reloaded = vault.load()
    assert reloaded is not None
    assert not [cookie for cookie in reloaded.cookies if cookie.name == "session"]


@pytest.mark.parametrize("reverse_order", [False, True])
def test_persist_prefers_new_value_without_depending_on_jar_bucket_order(
    reverse_order: bool,
) -> None:
    vault = _seed_vault([StoredCookie(name="session", value="OLD", domain=HOST)])
    record = vault.load()
    assert record is not None
    old_cookie = _jar_cookie("session", "OLD", HOST)
    new_cookie = _jar_cookie("session", "NEW", f".{HOST}")
    cookies = [new_cookie, old_cookie] if reverse_order else [old_cookie, new_cookie]

    persist_cookie_jar_updates(vault, record, iter(cookies))

    reloaded = vault.load()
    assert reloaded is not None
    sessions = [cookie for cookie in reloaded.cookies if cookie.name == "session"]
    assert len(sessions) == 1
    assert sessions[0].value == "NEW"


def test_persist_drops_expired_jar_cookie_and_does_not_persist_it() -> None:
    vault = _seed_vault(
        [
            StoredCookie(name="session", value="OLD", domain=HOST),
            StoredCookie(name="keep", value="yes", domain=HOST),
        ]
    )
    record = vault.load()
    assert record is not None
    expired_cookie = _jar_cookie("session", "OLD", HOST, expires=int(time.time()) - 10)
    fresh_cookie = _jar_cookie("fresh", "value", HOST)

    persist_cookie_jar_updates(vault, record, iter([expired_cookie, fresh_cookie]))

    reloaded = vault.load()
    assert reloaded is not None
    by_name = {cookie.name: cookie for cookie in reloaded.cookies}
    assert "session" not in by_name
    assert by_name["keep"].value == "yes"
    assert by_name["fresh"].value == "value"


def test_extract_cookies_from_client_filters_expired_and_prefers_new_value() -> None:
    now = int(time.time())
    raw_client = httpx.Client()
    raw_client.cookies.jar.set_cookie(
        _jar_cookie("expired", "gone", HOST, expires=now - 60)
    )
    raw_client.cookies.jar.set_cookie(_jar_cookie("session", "OLD", HOST))
    raw_client.cookies.jar.set_cookie(_jar_cookie("session", "NEW", f".{HOST}"))

    extracted = _extract_cookies_from_client(raw_client)
    by_name = {cookie.name: cookie for cookie in extracted}
    assert "expired" not in by_name
    assert by_name["session"].value == "NEW"
    assert by_name["session"].domain == f".{HOST}"
    assert len([cookie for cookie in extracted if cookie.name == "session"]) == 1


def test_import_cookie_header_rotation_keeps_new_domain_cookie() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                headers={"Set-Cookie": f"session=ROTATED; Path=/; Domain={HOST}; Secure; HttpOnly"},
                json={"id": 42, "user_no": "B22091234", "name": "Test Student"},
            )
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=OLD")
    sessions = [cookie for cookie in record.cookies if cookie.name == "session"]
    assert len(sessions) == 1
    assert sessions[0].value == "ROTATED"
    assert sessions[0].domain == f".{HOST}"


def test_filter_allowed_cdp_cookies_preserves_host_only_and_domain_scope() -> None:
    filtered = filter_allowed_cdp_cookies(
        [
            {"name": "host_only", "value": "1", "domain": HOST, "hostOnly": True, "path": "/"},
            {
                "name": "domain_cookie",
                "value": "2",
                "domain": f".{HOST}",
                "hostOnly": False,
                "path": "/",
            },
            {"name": "legacy_host", "value": "3", "domain": HOST, "path": "/"},
            {
                "name": "expired",
                "value": "4",
                "domain": HOST,
                "path": "/",
                "expires": int(time.time()) - 10,
            },
        ]
    )
    by_name = {cookie.name: cookie for cookie in filtered}
    assert by_name["host_only"].domain == HOST
    assert by_name["domain_cookie"].domain == f".{HOST}"
    assert by_name["legacy_host"].domain == HOST
    assert "expired" not in by_name
