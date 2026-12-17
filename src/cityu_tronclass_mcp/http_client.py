"""Rate-limited HTTPS client with strict cookie host allowlist."""

from __future__ import annotations

import threading
import time
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .config import (
    ALLOWED_AUTH_HOSTS,
    BASE_URL,
    DEFAULT_USER_AGENT,
    IDENTITY_HOST,
    TRONCLASS_HOST,
    build_ssl_context,
)
from .errors import AppError
from .vault import SessionRecord, SessionVault


class RateLimiter:
    """Thread-safe minimum-interval rate limiter."""

    def __init__(self, rpm: int = 30) -> None:
        self._min_interval = 60.0 / max(1, rpm)
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = self._next_allowed - now
            if delay > 0:
                time.sleep(delay)
                now = time.monotonic()
            self._next_allowed = now + self._min_interval


def _not_authenticated_error(reason: str = "") -> AppError:
    msg = "尚未登入 CityU TronClass，或本地會話已過期。"
    if reason:
        msg = f"{msg}（{reason}）"
    return AppError(
        "not_authenticated",
        msg,
        hint="請在本地執行 `cityu-tronclass-mcp setup` 或 `cityu-tronclass-mcp login` 完成登入。",
    )


class TronClassHttpClient:
    """Authenticated HTTP client for CityU TronClass endpoints."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        base_url: str = BASE_URL,
        rpm: int = 30,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.vault = vault or SessionVault()
        self.base_url = base_url.rstrip("/")
        self.rate_limiter = RateLimiter(rpm=rpm)
        self.timeout = timeout
        self._transport = transport

    def _build_cookies(self, record: SessionRecord) -> httpx.Cookies:
        jar = httpx.Cookies()
        for cookie in record.cookies:
            if not cookie.name or not cookie.value:
                continue
            domain = cookie.domain.lstrip(".")
            if domain not in ALLOWED_AUTH_HOSTS:
                continue
            jar.set(cookie.name, cookie.value, domain=cookie.domain, path=cookie.path or "/")
        return jar

    def _resolve_url(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        return urljoin(f"{self.base_url}/", path_or_url.lstrip("/"))

    @staticmethod
    def _ensure_allowed_host(url: str) -> None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        valid_port = port in (None, 443) or (host == TRONCLASS_HOST and port == 8082)
        if parsed.scheme != "https" or host not in ALLOWED_AUTH_HOSTS or not valid_port:
            raise AppError(
                "disallowed_host",
                f"拒絕向未授權網域發送 TronClass 會話憑據：{host or url}",
                hint="僅允許向 tronclass.cityu.edu.mo（含 :8082）、tcidentity.cityu.edu.mo 與 urp.cityu.edu.mo 傳送登入會話。",
            )

    def _load_session(self) -> SessionRecord:
        record = self.vault.load()
        if record is None or not record.cookies:
            raise _not_authenticated_error()
        return record

    def get_raw(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
        accept: str = "application/json, text/plain, */*",
        allow_identity_redirect: bool = False,
        follow_redirects: bool = True,
        max_hops: int = 8,
    ) -> httpx.Response:
        record = self._load_session()
        cookies = self._build_cookies(record)
        current_url = self._resolve_url(path_or_url)
        self._ensure_allowed_host(current_url)

        client_kwargs: dict[str, Any] = {
            "cookies": cookies,
            "headers": {"User-Agent": DEFAULT_USER_AGENT, "Accept": accept},
            "timeout": self.timeout,
            "follow_redirects": False,
            "verify": build_ssl_context(),
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        with httpx.Client(**client_kwargs) as client:
            for hop in range(max_hops):
                self._ensure_allowed_host(current_url)
                self.rate_limiter.wait()
                try:
                    response = client.get(current_url, params=params if hop == 0 else None)
                except httpx.HTTPError as exc:
                    raise AppError(
                        "network_error",
                        f"請求 TronClass 失敗：{type(exc).__name__}",
                        hint="請檢查本機網路或學校 TronClass 服務是否可達。",
                    ) from exc

                if 300 <= response.status_code < 400:
                    if not follow_redirects:
                        return response
                    location = response.headers.get("location", "")
                    if not location:
                        break
                    next_url = urljoin(current_url, location)
                    next_host = (urlparse(next_url).hostname or "").lower()
                    if not allow_identity_redirect and (next_host == IDENTITY_HOST or "login" in next_url.lower()):
                        raise _not_authenticated_error("會話已失效並被重導向至統一認證")
                    current_url = next_url
                    continue

                if response.status_code in {401, 403}:
                    raise _not_authenticated_error(f"HTTP {response.status_code}")

                return response

        raise AppError("too_many_redirects", "TronClass 重導向次數過多。")

    def get_json(
        self,
        path_or_url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> tuple[Any, str]:
        response = self.get_raw(path_or_url, params=params, accept="application/json")
        if response.status_code == 404:
            raise AppError(
                "not_found",
                f"請求的資源不存在：{response.url.path}",
            )
        if response.status_code >= 400:
            raise AppError(
                "upstream_error",
                f"TronClass 回傳異常狀態碼 HTTP {response.status_code}",
            )
        content_type = response.headers.get("content-type", "")
        if "text/html" in content_type.lower() and "/login" in str(response.url):
            raise _not_authenticated_error("伺服器回傳登入頁面")
        try:
            return response.json(), str(response.url)
        except ValueError as exc:
            raise AppError(
                "invalid_json",
                f"TronClass 回傳非 JSON 格式資料（{content_type or 'unknown'}）。",
            ) from exc
