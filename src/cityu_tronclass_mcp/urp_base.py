"""Shared base HTTP session & CAS SSO navigation for URP portal modules."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import httpx

from .config import (
    ALLOWED_AUTH_HOSTS,
    DEFAULT_URP_RPM,
    DEFAULT_USER_AGENT,
    IDENTITY_HOST,
    URP_HOST,
    URP_RPM_ENV,
    build_ssl_context,
    configured_rpm,
)
from .errors import AppError
from .http_client import (
    CircuitBreaker,
    RateLimiter,
    TronClassHttpClient,
    build_valid_cookies,
    collect_jar_keys,
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    persist_cookie_jar_updates,
    request_get_with_retry,
    request_post_with_retry,
)
from .privacy import strip_hidden_html
from .tronclass import TronClassClient
from .vault import SessionRecord, SessionVault

JS_REDIRECT_RE = re.compile(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]")
LOGIN_PASSWORD_RE = re.compile(r"""<input[^>]+type\s*=\s*["']password["']""", re.IGNORECASE)


def extract_js_json_value(text: str, lhs_pattern: str, default: Any = None) -> Any:
    """Extract a JSON literal assigned after `lhs_pattern` using `JSONDecoder.raw_decode`."""
    decoder = json.JSONDecoder()
    for match in re.finditer(lhs_pattern, text):
        rest = text[match.end() :].lstrip()
        if not rest:
            continue
        try:
            value, _ = decoder.raw_decode(rest)
            return value
        except ValueError:
            continue
    return default


class UrpBaseClient:
    """Shared CAS + JS redirect follower, rate limiter, and cookie-refresh base for URP."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        timeout: float = 20.0,
        rpm: int | None = None,
        transport: httpx.BaseTransport | None = None,
        tronclass: TronClassClient | None = None,
        rate_limiter: RateLimiter | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self.vault = vault or SessionVault()
        self.timeout = timeout
        effective_rpm = rpm if rpm is not None else configured_rpm(URP_RPM_ENV, DEFAULT_URP_RPM)
        self.rate_limiter = rate_limiter or get_shared_rate_limiter(URP_HOST, rpm=effective_rpm)
        self.circuit_breaker = circuit_breaker or get_shared_circuit_breaker(URP_HOST)
        self._transport = transport
        self._tronclass = tronclass

    @staticmethod
    def _ensure_allowed_host(url: str) -> None:
        ensure_allowed_url(
            url,
            allowed_hosts=ALLOWED_AUTH_HOSTS,
            allow_8082_for_tronclass=True,
            error_code="disallowed_host",
        )

    def _load_record(self) -> SessionRecord:
        record = self.vault.load()
        if record is None or not record.cookies:
            raise AppError(
                "not_authenticated",
                "尚未登入 CityU TronClass。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 完成登入。",
            )
        return record

    @contextmanager
    def _session_client(self) -> Iterator[httpx.Client]:
        record = self._load_record()
        jar = build_valid_cookies(record, allowed_hosts=ALLOWED_AUTH_HOSTS)
        if not jar.jar:
            raise AppError(
                "not_authenticated",
                "尚未登入 CityU TronClass 或本地會話已過期。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 完成登入。",
            )
        sent_keys = collect_jar_keys(jar)
        kwargs: dict[str, object] = {
            "cookies": jar,
            "headers": {"User-Agent": DEFAULT_USER_AGENT},
            "verify": build_ssl_context(),
            "timeout": self.timeout,
            "follow_redirects": False,
            "trust_env": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:  # type: ignore[arg-type]
            try:
                yield client
            finally:
                persist_cookie_jar_updates(self.vault, record, client.cookies.jar, sent_keys=sent_keys)

    @staticmethod
    def _is_interactive_sso_host(url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return (
            host == "login.microsoftonline.com"
            or host.endswith(".microsoftonline.com")
            or host.endswith(".msauth.net")
        )

    @staticmethod
    def _looks_like_login_response(resp: httpx.Response) -> bool:
        host = (resp.url.host or "").lower()
        if host == IDENTITY_HOST:
            return True
        path = (resp.url.path or "").lower()
        if host == URP_HOST and any(token in path for token in ("/login", "/signin")):
            return True
        sample = resp.text[:50000] if resp.text else ""
        visible = strip_hidden_html(sample)
        return bool(LOGIN_PASSWORD_RE.search(visible) and "<form" in visible.lower())

    def _follow_urp_url(self, client: httpx.Client, url: str, *, max_hops: int = 12) -> httpx.Response:
        current = url
        for _ in range(max_hops):
            if self._is_interactive_sso_host(current):
                raise AppError(
                    "needs_browser_sso",
                    "URP 教務會話已過期並被重導向至微軟統一身份認證。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 透過本機 Edge/Chrome 重新整理會話。",
                )
            self._ensure_allowed_host(current)
            try:
                resp = self._request_get(client, current)
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc

            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                if not loc:
                    break
                current = urljoin(current, loc)
                continue

            if (resp.url.host or "").lower() == URP_HOST and len(resp.text) < 2000:
                js_redir = JS_REDIRECT_RE.search(resp.text)
                if js_redir:
                    current = urljoin(str(resp.url), js_redir.group(1))
                    continue

            if (resp.url.host or "").lower() == IDENTITY_HOST:
                raise AppError(
                    "needs_browser_sso",
                    "CityU CAS 會話需重新透過瀏覽器登入，才能讀取 URP 教務資料。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 透過本機 Edge/Chrome 登入一次。",
                )
            if resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"讀取 URP 頁面失敗（HTTP {resp.status_code}）。")
            if self._looks_like_login_response(resp):
                raise AppError(
                    "needs_browser_sso",
                    "URP 回傳登入頁面，會話已過期。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            return resp
        raise AppError("too_many_redirects", "開啟 URP 頁面時重導向次數過多。")

    def _request_get(self, client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return request_get_with_retry(
                client,
                url,
                rate_limiter=self.rate_limiter,
                circuit_breaker=self.circuit_breaker,
                **kwargs,
            )
        except httpx.HTTPError as exc:
            raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc

    def _request_post(self, client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        try:
            return request_post_with_retry(
                client,
                url,
                rate_limiter=self.rate_limiter,
                circuit_breaker=self.circuit_breaker,
                **kwargs,
            )
        except httpx.HTTPError as exc:
            raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc

    def _request_post_once(self, client: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        """Submit a non-idempotent POST once, with rate limiting but no automatic retries."""
        return request_post_with_retry(
            client,
            url,
            rate_limiter=self.rate_limiter,
            circuit_breaker=self.circuit_breaker,
            max_retries=0,
            **kwargs,
        )

    def _get_tronclass(self) -> TronClassClient:
        if self._tronclass is None:
            self._tronclass = TronClassClient(TronClassHttpClient(self.vault, transport=self._transport))
        return self._tronclass

    def _open_campus_app(self, client: httpx.Client, keywords: tuple[str, ...]) -> httpx.Response:
        tc = self._get_tronclass()
        app_url = tc.find_campus_app_url(keywords)
        if not app_url:
            raise AppError("urp_app_not_found", f"在 TronClass 應用中心找不到對應入口：{keywords[0]}")
        # Application Center links for URP apps enter through Keycloak CAS. When the
        # Keycloak session has expired but the URP host session is still valid, the
        # `service` query parameter points at URP's own IdentityLogin bridge, which
        # can still complete the hand-off with the saved URP cookie.
        parsed = urlparse(app_url)
        service_values = parse_qs(parsed.query).get("service", [])
        if (parsed.hostname or "").lower() == IDENTITY_HOST and service_values:
            service_url = service_values[0]
            self._ensure_allowed_host(service_url)
            return self._follow_urp_url(client, service_url)
        return self._follow_urp_url(client, app_url)
