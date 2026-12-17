"""Rate-limited HTTPS client with strict host allowlists, cookie refresh, and streaming downloads."""

from __future__ import annotations

import contextlib
import os
import tempfile
import threading
import time
from collections.abc import Iterable
from pathlib import Path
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
from .vault import SessionRecord, SessionVault, StoredCookie


class RateLimiter:
    """Thread-safe minimum-interval rate limiter that sleeps outside the lock."""

    def __init__(self, rpm: int = 30) -> None:
        self._min_interval = 60.0 / max(1, rpm)
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + self._min_interval
        if delay > 0:
            time.sleep(delay)


def _not_authenticated_error(reason: str = "") -> AppError:
    msg = "尚未登入 CityU TronClass，或本地會話已過期。"
    if reason:
        msg = f"{msg}（{reason}）"
    return AppError(
        "not_authenticated",
        msg,
        hint="請在本機執行 `cityu-tronclass-mcp login-browser` 或 `cityu-tronclass-mcp setup` 完成登入。",
    )


def ensure_allowed_url(
    url: str,
    *,
    allowed_hosts: Iterable[str],
    allow_8082_for_tronclass: bool = False,
    error_code: str = "disallowed_host",
) -> None:
    """Verify URL uses HTTPS and targets only allowlisted hosts and ports."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    port = parsed.port
    allowed = {h.lower() for h in allowed_hosts}
    valid_port = port in (None, 443) or (allow_8082_for_tronclass and host == TRONCLASS_HOST and port == 8082)
    if parsed.scheme != "https" or host not in allowed or not valid_port:
        raise AppError(
            error_code,
            f"拒絕向未授權網域發起請求：{host or url}",
            hint="僅允許連線至已授權的澳門城市大學網域。",
        )


def stream_download_verified(
    url: str,
    dest_path: Path,
    *,
    allowed_hosts: Iterable[str],
    max_bytes: int,
    cookies: httpx.Cookies | None = None,
    timeout: float = 30.0,
    max_hops: int = 6,
    transport: httpx.BaseTransport | None = None,
    allow_8082_for_tronclass: bool = False,
    host_error_code: str = "disallowed_host",
    size_error_code: str = "file_too_large",
    fetch_error_code: str = "download_failed",
) -> tuple[Path, dict[str, str], str]:
    """Stream a file to disk safely, checking every redirect hop and aborting on size overflow."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    current_url = url
    ensure_allowed_url(
        current_url,
        allowed_hosts=allowed_hosts,
        allow_8082_for_tronclass=allow_8082_for_tronclass,
        error_code=host_error_code,
    )

    client_kwargs: dict[str, Any] = {
        "headers": {"User-Agent": DEFAULT_USER_AGENT},
        "verify": build_ssl_context(),
        "timeout": timeout,
        "follow_redirects": False,
    }
    if cookies is not None:
        client_kwargs["cookies"] = cookies
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:
        for _ in range(max_hops):
            ensure_allowed_url(
                current_url,
                allowed_hosts=allowed_hosts,
                allow_8082_for_tronclass=allow_8082_for_tronclass,
                error_code=host_error_code,
            )
            fd, tmp_name = tempfile.mkstemp(prefix=".dl_", suffix=".part", dir=str(dest_path.parent))
            os.close(fd)
            part_path = Path(tmp_name)
            try:
                with client.stream("GET", current_url) as resp:
                    if 300 <= resp.status_code < 400:
                        part_path.unlink(missing_ok=True)
                        location = resp.headers.get("location", "")
                        if not location:
                            raise AppError(fetch_error_code, "下載重導向缺少目標位址。")
                        current_url = urljoin(current_url, location)
                        ensure_allowed_url(
                            current_url,
                            allowed_hosts=allowed_hosts,
                            allow_8082_for_tronclass=allow_8082_for_tronclass,
                            error_code=host_error_code,
                        )
                        continue

                    if resp.status_code >= 400:
                        raise AppError(fetch_error_code, f"下載失敗（HTTP {resp.status_code}）。")

                    content_len = resp.headers.get("content-length")
                    if content_len and content_len.isdigit() and int(content_len) > max_bytes:
                        raise AppError(size_error_code, f"檔案大小超過 {max_bytes // (1024 * 1024)} MB 上限。")

                    total = 0
                    with part_path.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if not chunk:
                                continue
                            total += len(chunk)
                            if total > max_bytes:
                                raise AppError(
                                    size_error_code,
                                    f"檔案大小超過 {max_bytes // (1024 * 1024)} MB 上限。",
                                )
                            fh.write(chunk)

                    headers_lower = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                    final_url = str(resp.url)

                os.replace(part_path, dest_path)
                return dest_path, headers_lower, final_url
            except httpx.HTTPError as exc:
                with contextlib.suppress(OSError):
                    part_path.unlink(missing_ok=True)
                raise AppError(fetch_error_code, f"下載請求失敗：{type(exc).__name__}") from exc
            except Exception:
                with contextlib.suppress(OSError):
                    part_path.unlink(missing_ok=True)
                raise

    raise AppError("too_many_redirects", "下載重導向次數過多。")


def persist_cookie_jar_updates(vault: SessionVault, record: SessionRecord, jar: Any) -> None:
    """Merge refreshed allowlisted cookies from an httpx CookieJar back into SessionVault."""
    now = time.time()
    updates: list[StoredCookie] = []
    for cookie in jar:
        domain = (cookie.domain or "").lstrip(".").lower()
        if domain not in ALLOWED_AUTH_HOSTS:
            continue
        if not cookie.name or not cookie.value:
            continue
        exp = int(cookie.expires) if cookie.expires is not None else None
        if exp is not None and exp <= now:
            continue
        updates.append(
            StoredCookie(
                name=cookie.name,
                value=cookie.value,
                domain=cookie.domain or TRONCLASS_HOST,
                path=cookie.path or "/",
                expires=exp,
            )
        )

    if not updates:
        return

    def _merge(latest: SessionRecord) -> SessionRecord | None:
        merged: dict[tuple[str, str, str], StoredCookie] = {
            (c.name, c.domain, c.path): c for c in latest.cookies
        }
        changed = False
        for upd in updates:
            key = (upd.name, upd.domain, upd.path)
            existing = merged.get(key)
            if existing is None or existing.value != upd.value or existing.expires != upd.expires:
                merged[key] = upd
                changed = True
        if not changed:
            return None
        return latest.model_copy(update={"cookies": list(merged.values())})

    if not vault.update_cookies(_merge):
        merged_fallback = _merge(record)
        if merged_fallback is not None and not vault.paths.session_file.exists():
            vault.save(merged_fallback)


def build_valid_cookies(record: SessionRecord) -> httpx.Cookies:
    """Build an httpx.Cookies jar skipping expired or disallowed cookies."""
    now = time.time()
    jar = httpx.Cookies()
    for cookie in record.cookies:
        if not cookie.name or not cookie.value:
            continue
        if cookie.expires is not None and cookie.expires <= now:
            continue
        domain = cookie.domain.lstrip(".").lower()
        if domain not in ALLOWED_AUTH_HOSTS:
            continue
        jar.set(cookie.name, cookie.value, domain=cookie.domain, path=cookie.path or "/")
    return jar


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

    def _resolve_url(self, path_or_url: str) -> str:
        if path_or_url.startswith(("http://", "https://")):
            return path_or_url
        return urljoin(f"{self.base_url}/", path_or_url.lstrip("/"))

    @staticmethod
    def _ensure_allowed_host(url: str) -> None:
        ensure_allowed_url(
            url,
            allowed_hosts=ALLOWED_AUTH_HOSTS,
            allow_8082_for_tronclass=True,
            error_code="disallowed_host",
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
        cookies = build_valid_cookies(record)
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
                        persist_cookie_jar_updates(self.vault, record, client.cookies.jar)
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

                persist_cookie_jar_updates(self.vault, record, client.cookies.jar)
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
