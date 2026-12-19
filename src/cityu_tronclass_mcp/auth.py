"""Keycloak CAS login and browser cookie import for CityU TronClass."""

from __future__ import annotations

import math
import threading
import time
from http.cookiejar import Cookie
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from .config import (
    ALLOWED_AUTH_HOSTS,
    BASE_URL,
    DEFAULT_USER_AGENT,
    IDENTITY_HOST,
    LOGIN_URL,
    TRONCLASS_HOST,
    build_ssl_context,
)
from .errors import AppError
from .http_client import ensure_allowed_url
from .vault import (
    SessionRecord,
    StoredCookie,
    account_key_from_identifier,
    mask_account,
    new_login_lineage_id,
)

LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_SECONDS = 60.0


class LoginAttemptLimiter:
    """In-memory lockout for repeated password login failures."""

    def __init__(
        self,
        *,
        max_failures: int = LOGIN_MAX_FAILURES,
        lockout_seconds: float = LOGIN_LOCKOUT_SECONDS,
        clock: Any = time.monotonic,
    ) -> None:
        self.max_failures = max(1, int(max_failures))
        self.lockout_seconds = max(1.0, float(lockout_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._locked_until = 0.0

    def _refresh_locked(self, now: float) -> None:
        if self._locked_until and now >= self._locked_until:
            self._locked_until = 0.0
            self._failures = 0

    def check(self) -> None:
        with self._lock:
            now = self._clock()
            self._refresh_locked(now)
            if self._locked_until > now:
                remaining = max(1, math.ceil(self._locked_until - now))
                raise AppError(
                    "too_many_attempts",
                    f"密碼登入嘗試過於頻繁，已暫停 {remaining} 秒。",
                    hint="請稍後再試，或改用瀏覽器完成 Microsoft SSO 登入。",
                )

    def record_failure(self) -> None:
        with self._lock:
            now = self._clock()
            self._refresh_locked(now)
            self._failures += 1
            if self._failures >= self.max_failures:
                self._locked_until = now + self.lockout_seconds

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._locked_until = 0.0

    def retry_after_seconds(self) -> int:
        with self._lock:
            now = self._clock()
            self._refresh_locked(now)
            if self._locked_until > now:
                return max(1, math.ceil(self._locked_until - now))
            return 0


def _extract_cookies_from_client(client: httpx.Client) -> list[StoredCookie]:
    stored: list[StoredCookie] = []
    seen: set[tuple[str, str, str]] = set()
    cookie: Cookie
    for cookie in client.cookies.jar:
        domain = (cookie.domain or "").lstrip(".").lower()
        if domain not in ALLOWED_AUTH_HOSTS:
            continue
        if not cookie.name or not cookie.value:
            continue
        key = (cookie.name, domain, cookie.path or "/")
        if key in seen:
            continue
        seen.add(key)
        stored.append(
            StoredCookie(
                name=cookie.name,
                value=cookie.value,
                domain=domain or TRONCLASS_HOST,
                path=cookie.path or "/",
                expires=int(cookie.expires) if cookie.expires is not None else None,
            )
        )
    return stored


def _extract_keycloak_error(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for selector in (".alert-error", "#input-error", ".kc-feedback-text", ".info-group .alert"):
        node = soup.select_one(selector)
        if node:
            text = " ".join(node.get_text(" ", strip=True).split())
            if text:
                return text
    return ""


def parse_cookie_header(raw_header: str) -> list[StoredCookie]:
    """Parse a standard HTTP `Cookie` header string into StoredCookie items."""
    text = raw_header.strip()
    if not text:
        raise AppError("invalid_cookie", "未提供任何 Cookie 內容。")
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()

    cookies: list[StoredCookie] = []
    seen: set[str] = set()
    for part in text.split(";"):
        piece = part.strip()
        if not piece or "=" not in piece:
            continue
        name, value = piece.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not name or not value or name in seen:
            continue
        seen.add(name)
        cookies.append(StoredCookie(name=name, value=value, domain=TRONCLASS_HOST, path="/"))

    if not cookies:
        raise AppError("invalid_cookie", "無法從輸入中解析出有效的 `name=value` Cookie。")
    return cookies


class KeycloakCasAuth:
    """Authenticate against CityU Macau Keycloak CAS or import browser cookies."""

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        login_url: str = LOGIN_URL,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        login_limiter: LoginAttemptLimiter | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.login_url = login_url
        self.timeout = timeout
        self._transport = transport
        self.login_limiter = login_limiter or LoginAttemptLimiter()
        self._password_login_lock = threading.Lock()

    def _make_client(self, cookies: httpx.Cookies | None = None) -> httpx.Client:
        kwargs: dict[str, Any] = {
            "headers": {"User-Agent": DEFAULT_USER_AGENT},
            "timeout": self.timeout,
            "follow_redirects": False,
            "verify": build_ssl_context(),
            "trust_env": False,
        }
        if cookies is not None:
            kwargs["cookies"] = cookies
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def _follow_redirects(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        max_hops: int = 12,
    ) -> httpx.Response:
        current_url = url
        for hop in range(max_hops):
            ensure_allowed_url(
                current_url,
                allowed_hosts=ALLOWED_AUTH_HOSTS,
                error_code="unexpected_redirect",
            )
            try:
                if hop == 0 and method.upper() == "POST":
                    resp = client.post(current_url, data=data, headers=headers)
                else:
                    resp = client.get(current_url, headers=headers if hop == 0 else None)
            except httpx.HTTPError as exc:
                raise AppError(
                    "network_error",
                    f"連接認證伺服器失敗：{type(exc).__name__}",
                ) from exc

            if 300 <= resp.status_code < 400:
                location = resp.headers.get("location", "")
                if not location:
                    return resp
                current_url = urljoin(current_url, location)
                continue
            return resp

        raise AppError("too_many_redirects", "登入重導向次數過多。")

    def _verify_session(self, client: httpx.Client) -> dict[str, Any]:
        for path in ("/api/user", "/api/my-semesters"):
            try:
                resp = client.get(f"{self.base_url}{path}", headers={"Accept": "application/json"})
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"驗證會話失敗：{type(exc).__name__}") from exc

            if resp.status_code == 200:
                try:
                    payload = resp.json()
                    if isinstance(payload, dict):
                        return payload
                except ValueError:
                    continue
        raise AppError(
            "auth_verify_failed",
            "登入後無法驗證 TronClass API 會話。",
            hint="請確認帳號是否有權存取 TronClass，或嘗試重新透過瀏覽器登入。",
        )

    def login_with_password(self, username: str, password: str) -> SessionRecord:
        with self._password_login_lock:
            self.login_limiter.check()
            try:
                record = self._login_with_password_once(username, password)
            except Exception:
                self.login_limiter.record_failure()
                raise
            self.login_limiter.record_success()
            return record

    def login_retry_after_seconds(self) -> int:
        """Return remaining password-login lockout seconds for HTTP Retry-After."""
        return self.login_limiter.retry_after_seconds()

    def _login_with_password_once(self, username: str, password: str) -> SessionRecord:
        clean_user = username.strip()
        if not clean_user or not password:
            raise AppError("invalid_input", "學號與密碼不可為空。")

        with self._make_client() as client:
            login_page = self._follow_redirects(client, "GET", self.login_url)
            final_host = (login_page.url.host or "").lower()

            if final_host == IDENTITY_HOST:
                soup = BeautifulSoup(login_page.text, "html.parser")
                target_form = None
                for form in soup.find_all("form"):
                    if form.find("input", {"name": "username"}) and form.find("input", {"name": "password"}):
                        target_form = form
                        break

                if target_form is None:
                    raise AppError(
                        "login_form_not_found",
                        "在 CityU 統一認證頁面找不到帳密登入表單。",
                    )

                action = target_form.get("action") or str(login_page.url)
                action_url = urljoin(str(login_page.url), action)

                form_data: dict[str, str] = {}
                for hidden in target_form.find_all("input", {"type": "hidden"}):
                    name = hidden.get("name")
                    if name:
                        form_data[name] = hidden.get("value", "")

                form_data["username"] = clean_user
                form_data["password"] = password

                post_resp = self._follow_redirects(
                    client,
                    "POST",
                    action_url,
                    data=form_data,
                    headers={
                        "Origin": f"https://{IDENTITY_HOST}",
                        "Referer": str(login_page.url),
                    },
                )

                if (post_resp.url.host or "").lower() == IDENTITY_HOST:
                    reason = _extract_keycloak_error(post_resp.text)
                    msg = f"帳號密碼登入失敗：{reason}" if reason else "帳號或密碼錯誤，或需要額外驗證。"
                    raise AppError(
                        "auth_failed",
                        msg,
                        hint="請確認學號與密碼是否正確；若使用微軟單一登入，請改用 Cookie 匯入。",
                    )

            profile = self._verify_session(client)
            cookies = _extract_cookies_from_client(client)
            if not cookies:
                raise AppError("auth_no_cookies", "登入完成但未取得可用的 TronClass 會話 Cookie。")

            raw_account = str(profile.get("user_no") or profile.get("username") or clean_user)
            account_hint = mask_account(raw_account)
            return SessionRecord(
                cookies=cookies,
                auth_method="keycloak_cas",
                account_hint=account_hint,
                account_key=account_key_from_identifier(raw_account),
                base_url=self.base_url,
                login_lineage_id=new_login_lineage_id(),
            )

    def import_cookie_header(self, cookie_header: str, *, verify: bool = True) -> SessionRecord:
        cookies = parse_cookie_header(cookie_header)
        jar = httpx.Cookies()
        for c in cookies:
            jar.set(c.name, c.value, domain=c.domain, path=c.path)

        account_hint = ""
        raw_account = ""
        if verify:
            with self._make_client(cookies=jar) as client:
                profile = self._verify_session(client)
                raw_account = str(profile.get("user_no") or profile.get("username") or "")
                account_hint = mask_account(raw_account)
                extracted = _extract_cookies_from_client(client)
                if extracted:
                    cookies = extracted

        return SessionRecord(
            cookies=cookies,
            auth_method="cookie_import",
            account_hint=account_hint,
            account_key=account_key_from_identifier(raw_account),
            base_url=self.base_url,
            login_lineage_id=new_login_lineage_id(),
        )
