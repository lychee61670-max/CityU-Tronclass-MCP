"""P1-05 residual checks for host-only/domain cookie buckets."""

from __future__ import annotations

import time
from http.cookiejar import Cookie

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.auth import KeycloakCasAuth, _extract_cookies_from_client
from cityu_tronclass_mcp.errors import AppError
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


@pytest.mark.parametrize(
    ("seed_domain", "set_cookie"),
    [
        (f".{HOST}", "session=NEW; Path=/; Secure; HttpOnly"),
        (HOST, f"session=NEW; Path=/; Domain=.{HOST}; Secure"),
    ],
)
def test_rotation_between_host_only_and_domain_scope_leaves_single_cookie(
    seed_domain: str,
    set_cookie: str,
) -> None:
    vault = _seed_vault([StoredCookie(name="session", value="OLD", domain=seed_domain)])
    headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        headers.append(request.headers.get("cookie"))
        return httpx.Response(
            200,
            headers={"Set-Cookie": set_cookie},
            json={"ok": True},
        )

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    client.get_raw("/rotate")
    reloaded = vault.load()
    assert reloaded is not None
    sessions = [cookie for cookie in reloaded.cookies if cookie.name == "session"]
    assert len(sessions) == 1
    assert sessions[0].value == "NEW"

    next_headers: list[str | None] = []

    def next_handler(request: httpx.Request) -> httpx.Response:
        next_headers.append(request.headers.get("cookie"))
        return httpx.Response(200, json={"ok": True})

    TronClassHttpClient(
        vault, rpm=6000, transport=httpx.MockTransport(next_handler)
    ).get_raw("/after")
    assert next_headers == ["session=NEW"]


@pytest.mark.parametrize(
    "set_cookie",
    [
        "session=; Path=/; Max-Age=0",
        f"session=; Path=/; Domain={HOST}; Max-Age=0",
        "session=; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
    ],
)
def test_import_cookie_header_does_not_resurrect_deleted_session(
    set_cookie: str,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                headers={"Set-Cookie": set_cookie},
                json={"id": 42, "user_no": "B22091234", "name": "Test Student"},
            )
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as exc_info:
        auth.import_cookie_header("session=OLD")
    assert exc_info.value.code == "auth_no_cookies"


def test_import_cookie_header_applies_rotation_and_deletion_together() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/user":
            return httpx.Response(
                200,
                headers=[
                    ("Set-Cookie", f"session=ROTATED; Path=/; Domain={HOST}; Secure"),
                    ("Set-Cookie", "keep=; Path=/; Max-Age=0"),
                ],
                json={"id": 42, "user_no": "B22091234", "name": "Test Student"},
            )
        return httpx.Response(404)

    auth = KeycloakCasAuth(transport=httpx.MockTransport(handler))
    record = auth.import_cookie_header("session=OLD; keep=KEEP")
    by_name = {cookie.name: cookie for cookie in record.cookies}
    assert "keep" not in by_name
    assert len([c for c in record.cookies if c.name == "session"]) == 1
    assert by_name["session"].value == "ROTATED"
    assert by_name["session"].domain == f".{HOST}"


def test_extract_and_rebuild_preserves_host_only_semantics() -> None:
    raw_client = httpx.Client()
    raw_client.cookies.jar.set_cookie(_jar_cookie("host_only", "1", HOST))
    raw_client.cookies.jar.set_cookie(_jar_cookie("domain_cookie", "2", f".{HOST}"))
    raw_client.cookies.jar.set_cookie(
        _jar_cookie("expired_host", "gone", HOST, expires=int(time.time()) - 10)
    )
    raw_client.cookies.jar.set_cookie(
        _jar_cookie(
            "expired_domain", "gone", f".{HOST}", expires=int(time.time()) - 10
        )
    )

    extracted = _extract_cookies_from_client(raw_client)
    record = SessionRecord(cookies=extracted, auth_method="cookie_import")
    jar_cookies = {cookie.name: cookie for cookie in build_valid_cookies(record).jar}
    assert set(jar_cookies) == {"host_only", "domain_cookie"}
    assert jar_cookies["host_only"].domain == HOST
    assert jar_cookies["host_only"].domain_specified is False
    assert jar_cookies["host_only"].domain_initial_dot is False
    assert jar_cookies["domain_cookie"].domain == f".{HOST}"
    assert jar_cookies["domain_cookie"].domain_specified is True
    assert jar_cookies["domain_cookie"].domain_initial_dot is True


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("seed_domain", "fresh_domain"),
    [
        (HOST, f".{HOST}"),
        (f".{HOST}", HOST),
    ],
)
def test_persist_rotated_cookie_prefers_changed_value_in_any_bucket_order(
    reverse: bool,
    seed_domain: str,
    fresh_domain: str,
) -> None:
    vault = _seed_vault([StoredCookie(name="session", value="OLD", domain=seed_domain)])
    record = vault.load()
    assert record is not None
    stale = _jar_cookie("session", "OLD", seed_domain)
    fresh = _jar_cookie("session", "NEW", fresh_domain)
    cookies = [fresh, stale] if reverse else [stale, fresh]

    persist_cookie_jar_updates(vault, record, iter(cookies), sent_keys={("session", HOST, "/")})

    reloaded = vault.load()
    assert reloaded is not None
    sessions = [cookie for cookie in reloaded.cookies if cookie.name == "session"]
    assert len(sessions) == 1
    assert sessions[0].value == "NEW"
