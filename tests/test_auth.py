"""Offline tests for Keycloak CAS login, cookie import, and host allowlist."""

from __future__ import annotations

import httpx
import pytest

from cityu_tronclass_mcp.auth import KeycloakCasAuth, LoginAttemptLimiter, parse_cookie_header
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def test_parse_cookie_header() -> None:
    cookies = parse_cookie_header("Cookie: session=abc123; _cap_global=xyz")
    assert [(c.name, c.value) for c in cookies] == [("session", "abc123"), ("_cap_global", "xyz")]

    with pytest.raises(AppError):
        parse_cookie_header("   ")


def test_keycloak_cas_login_flow() -> None:
    seen_passwords_in_errors = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://tronclass.cityu.edu.mo/login?ticket=ST-1"):
            return httpx.Response(
                302,
                headers={
                    "Location": "https://tronclass.cityu.edu.mo/user/index",
                    "Set-Cookie": "session=tc-sess-999; Path=/; HttpOnly",
                },
            )
        if url.startswith("https://tronclass.cityu.edu.mo/login"):
            return httpx.Response(
                302,
                headers={
                    "Location": "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login?service=https%3A//tronclass.cityu.edu.mo/login"
                },
            )
        if request.method == "GET" and url.startswith("https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login"):
            html = """
            <html><body>
              <form action="https://tcidentity.cityu.edu.mo/auth/realms/cityu/login-actions/authenticate?tab_id=t1" method="post">
                <input type="hidden" name="execution" value="exec-123" />
                <input type="text" name="username" />
                <input type="password" name="password" />
              </form>
            </body></html>
            """
            return httpx.Response(200, text=html)
        if request.method == "POST" and "login-actions/authenticate" in url:
            body = request.content.decode("utf-8")
            if "password=wrongpass" in body:
                return httpx.Response(
                    200,
                    text='<div class="alert-error">帳號或密碼無效</div>',
                )
            return httpx.Response(
                302,
                headers={
                    "Location": "https://tronclass.cityu.edu.mo/login?ticket=ST-1",
                    "Set-Cookie": "KEYCLOAK_IDENTITY=kc123; Path=/; HttpOnly",
                },
            )
        if url.startswith("https://tronclass.cityu.edu.mo/user/index"):
            return httpx.Response(200, text="<html>ok</html>")
        if url.startswith("https://tronclass.cityu.edu.mo/api/user"):
            return httpx.Response(200, json={"id": 42, "user_no": "B22091234", "name": "Test Student"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    auth = KeycloakCasAuth(transport=transport)

    with pytest.raises(AppError) as bad_exc:
        auth.login_with_password("B22091234", "wrongpass")
    seen_passwords_in_errors.append(bad_exc.value.message)
    assert bad_exc.value.code == "auth_failed"
    assert "wrongpass" not in bad_exc.value.message

    record = auth.login_with_password("B22091234", "correct-secret")
    assert record.auth_method == "keycloak_cas"
    assert record.account_hint == "B22****34"
    assert any(c.name == "session" and c.value == "tc-sess-999" for c in record.cookies)


def test_keycloak_cas_login_with_password_enforces_builtin_lockout() -> None:
    now = [0.0]
    limiter = LoginAttemptLimiter(max_failures=2, lockout_seconds=60.0, clock=lambda: now[0])
    auth = KeycloakCasAuth(login_limiter=limiter)
    attempts = 0

    def fail(username: str, password: str) -> SessionRecord:
        nonlocal attempts
        attempts += 1
        raise AppError("auth_failed", "bad credentials")

    auth._login_with_password_once = fail  # type: ignore[method-assign]
    for _ in range(2):
        with pytest.raises(AppError) as failure:
            auth.login_with_password("B22091234", "wrong")
        assert failure.value.code == "auth_failed"
    with pytest.raises(AppError) as blocked:
        auth.login_with_password("B22091234", "correct")
    assert blocked.value.code == "too_many_attempts"
    assert attempts == 2
    assert auth.login_retry_after_seconds() == 60

    now[0] = 61.0
    expected = SessionRecord(
        cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
        auth_method="keycloak_cas",
    )
    auth._login_with_password_once = lambda username, password: expected  # type: ignore[method-assign]
    assert auth.login_with_password("B22091234", "correct") is expected
    assert auth.login_retry_after_seconds() == 0


def test_http_client_blocks_disallowed_hosts_and_detects_expiry() -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-sess", domain="tronclass.cityu.edu.mo")],
            auth_method="cookie_import",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/my-semesters":
            return httpx.Response(
                302,
                headers={"Location": "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login"},
            )
        return httpx.Response(200, json={"ok": True})

    client = TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(handler))
    with pytest.raises(AppError) as disallowed:
        client.get_raw("https://evil.example.com/steal")
    assert disallowed.value.code == "disallowed_host"

    with pytest.raises(AppError) as expired:
        client.get_json("/api/my-semesters")
    assert expired.value.code == "not_authenticated"


def test_tronclass_notifications_data_and_campus_apps(isolated_env) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-sess", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/alert/messages":
            return httpx.Response(200, json={"data": [{"id": 1, "title": "Alert 1"}]})
        if request.url.path == "/user/index":
            return httpx.Response(
                200,
                text="<script>loadApps('https://tronclass.cityu.edu.mo:8082', 'zh-TW', 'F1234567')</script>",
            )
        if request.url.port == 8082 and request.url.path == "/api/users/F1234567/permissions":
            return httpx.Response(
                200,
                json=[
                    {
                        "traditional_name": "學生",
                        "applications": [
                            {
                                "code": "timetable",
                                "traditional_name": "課表",
                                "english_name": "Teaching Timetable",
                                "url": "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login?service=https%3A%2F%2Furp.cityu.edu.mo%2Fsoffice%2FIdentityLogin.aspx%3Fgoto%3D123%26parm%3Dsecret",
                            }
                        ],
                    }
                ],
            )
        return httpx.Response(404)

    tc = TronClassClient(TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(handler)))
    notif = tc.list_notifications()
    assert notif["count"] == 1
    assert notif["messages"][0]["id"] == 1

    apps = tc.list_campus_apps()
    assert apps["app_count"] == 1
    entry = apps["groups"][0]["apps"][0]
    assert entry["traditional_name"] == "課表"
    assert entry["target_host"] == "urp.cityu.edu.mo"
    assert entry["target_path"] == "/soffice/IdentityLogin.aspx"
    assert entry["via_cas_sso"] is True
