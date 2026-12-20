"""Rate-limited HTTPS client with strict host allowlists, cookie refresh, and streaming downloads."""

from __future__ import annotations

import contextlib
import math
import os
import random
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from http.cookiejar import Cookie
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .config import (
    ALLOWED_AUTH_HOSTS,
    ALLOWED_SESSION_COOKIE_HOSTS,
    BASE_URL,
    DEFAULT_TRONCLASS_RPM,
    DEFAULT_USER_AGENT,
    IDENTITY_HOST,
    LIBRARY_CAS_HOST,
    PRIMO_HOST,
    TRONCLASS_HOST,
    TRONCLASS_RPM_ENV,
    URP_HOST,
    build_ssl_context,
    configured_rpm,
)
from .errors import AppError
from .vault import SessionRecord, SessionVault, StoredCookie


def _default_sleep(delay: float) -> None:
    time.sleep(delay)


def _is_library_cookie_domain(domain: str) -> bool:
    return domain.lstrip(".").lower() == PRIMO_HOST


def _effective_lineage_for_subsystem(record: SessionRecord, subsystem: str) -> str:
    """Select the lineage relevant to one login subsystem, with legacy fallback."""
    if subsystem == "library":
        return (record.library_lineage_id or "").strip() or (record.login_lineage_id or "").strip()
    return (record.tronclass_lineage_id or "").strip() or (record.login_lineage_id or "").strip()


def _lineage_matches_for_domains(
    record: SessionRecord,
    latest: SessionRecord,
    domains: Iterable[str],
) -> bool:
    """Only require lineage equality for subsystems touched by this cookie batch."""
    subsystems = {
        "library" if _is_library_cookie_domain(domain) else "tronclass"
        for domain in domains
        if domain
    }
    for subsystem in subsystems:
        if _effective_lineage_for_subsystem(record, subsystem) != _effective_lineage_for_subsystem(
            latest, subsystem
        ):
            return False
    return True


class RateLimiter:
    """Thread-safe minimum-interval rate limiter that sleeps outside the lock."""

    def __init__(
        self,
        rpm: int = 30,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self._min_interval = 60.0 / max(1, rpm)
        self._lock = threading.Lock()
        self._next_allowed = 0.0
        self._clock = clock
        self._sleeper = sleeper

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            delay = max(0.0, self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + self._min_interval
        if delay > 0:
            (self._sleeper or _default_sleep)(delay)


CIRCUIT_FAILURE_STATUSES = frozenset({403, 429})
CIRCUIT_FAILURE_THRESHOLD = 3
CIRCUIT_COOLDOWN_SECONDS = 60.0


class CircuitBreaker:
    """Per-host circuit breaker for repeated 429/403 rate-limit responses."""

    def __init__(
        self,
        *,
        name: str = "",
        threshold: int = CIRCUIT_FAILURE_THRESHOLD,
        cooldown_seconds: float = CIRCUIT_COOLDOWN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.threshold = max(1, int(threshold))
        self.cooldown_seconds = max(1.0, float(cooldown_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._opened_until = 0.0
        self._last_failure_status: int | None = None

    def _refresh_open_locked(self, now: float) -> None:
        if self._opened_until and now >= self._opened_until:
            self._opened_until = 0.0
            self._consecutive_failures = 0
            self._last_failure_status = None

    def ensure_allowed(self) -> None:
        with self._lock:
            now = self._clock()
            self._refresh_open_locked(now)
            if self._opened_until > now:
                remaining = max(1, math.ceil(self._opened_until - now))
                target = self.name or "校方服務"
                raise AppError(
                    "circuit_open",
                    f"{target} 連續限流（HTTP 429/403），已熔斷，請約 {remaining} 秒後再試。",
                    hint="這是本地保護機制，避免在學校伺服器限流或拒絕時持續發送請求。",
                )

    def record_status(self, status_code: int) -> None:
        with self._lock:
            now = self._clock()
            self._refresh_open_locked(now)
            if status_code in CIRCUIT_FAILURE_STATUSES:
                self._consecutive_failures += 1
                self._last_failure_status = status_code
                if self._consecutive_failures >= self.threshold:
                    self._opened_until = now + self.cooldown_seconds
            else:
                self._consecutive_failures = 0
                self._last_failure_status = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            self._refresh_open_locked(now)
            is_open = self._opened_until > now
            remaining = max(1, math.ceil(self._opened_until - now)) if is_open else 0
            return {
                "state": "open" if is_open else "closed",
                "label": "已熔斷" if is_open else "正常",
                "consecutive_failures": self._consecutive_failures,
                "threshold": self.threshold,
                "cooldown_seconds": self.cooldown_seconds,
                "retry_after_seconds": remaining,
                "last_failure_status": self._last_failure_status,
            }


_LIMITERS_LOCK = threading.Lock()
_SHARED_LIMITERS: dict[str, RateLimiter] = {}
_BREAKERS_LOCK = threading.Lock()
_SHARED_BREAKERS: dict[str, CircuitBreaker] = {}


def get_shared_rate_limiter(host: str, rpm: int = 30) -> RateLimiter:
    """Return a process-wide shared RateLimiter keyed by normalized hostname."""
    key = host.strip().lower()
    with _LIMITERS_LOCK:
        limiter = _SHARED_LIMITERS.get(key)
        if limiter is None:
            limiter = RateLimiter(rpm=rpm)
            _SHARED_LIMITERS[key] = limiter
        return limiter


def reset_shared_rate_limiters() -> None:
    """Clear shared process-wide limiters and circuit breakers (primarily for tests)."""
    with _LIMITERS_LOCK:
        _SHARED_LIMITERS.clear()
    with _BREAKERS_LOCK:
        _SHARED_BREAKERS.clear()


def get_shared_circuit_breaker(
    host: str,
    *,
    threshold: int = CIRCUIT_FAILURE_THRESHOLD,
    cooldown_seconds: float = CIRCUIT_COOLDOWN_SECONDS,
) -> CircuitBreaker:
    """Return a process-wide CircuitBreaker keyed by normalized hostname."""
    key = host.strip().lower()
    with _BREAKERS_LOCK:
        breaker = _SHARED_BREAKERS.get(key)
        if breaker is None:
            breaker = CircuitBreaker(
                name=key,
                threshold=threshold,
                cooldown_seconds=cooldown_seconds,
            )
            _SHARED_BREAKERS[key] = breaker
        return breaker


def get_circuit_breaker_status(*, ensure_defaults: bool = True) -> dict[str, dict[str, Any]]:
    """Return snapshots for shared circuit breakers, including TronClass/URP defaults."""
    if ensure_defaults:
        get_shared_circuit_breaker(TRONCLASS_HOST)
        get_shared_circuit_breaker(URP_HOST)
    with _BREAKERS_LOCK:
        items = sorted(_SHARED_BREAKERS.items())
    return {host: breaker.snapshot() for host, breaker in items}


LOGIN_PATH_CANDIDATES = frozenset({"/login", "/user/login", "/cas/login", "/auth/login"})
TRANSIENT_RETRY_STATUSES = frozenset({429, 502, 503, 504})


def is_login_redirect_url(url: str) -> bool:
    """Return True only when a URL points to an authentication host or login endpoint."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if (
        host in {IDENTITY_HOST, LIBRARY_CAS_HOST, "login.microsoftonline.com"}
        or host.endswith(".microsoftonline.com")
        or host.endswith(".msauth.net")
    ):
        return True
    path = parsed.path.rstrip("/").lower()
    return path in LOGIN_PATH_CANDIDATES


def _parse_retry_after(header_val: str) -> float | None:
    cleaned = header_val.strip()
    if not cleaned:
        return None
    try:
        secs = float(cleaned)
        return max(0.0, min(secs, 10.0))
    except ValueError:
        return None


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    json_body: Any = None,
    headers: dict[str, str] | None = None,
    rate_limiter: RateLimiter | None = None,
    circuit_breaker: CircuitBreaker | None = None,
    record_403: bool = True,
    max_retries: int = 2,
    base_delay: float = 0.5,
    sleeper: Callable[[float], None] | None = None,
) -> httpx.Response:
    """Execute a read-only request with rate limiting, circuit breaker, and retry backoff."""
    normalized_method = method.upper()
    sleep_fn = sleeper or _default_sleep
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        if circuit_breaker is not None:
            circuit_breaker.ensure_allowed()
        if rate_limiter is not None:
            rate_limiter.wait()
        try:
            if normalized_method == "GET":
                resp = client.get(url, params=params, headers=headers)
            elif normalized_method == "POST":
                resp = client.post(url, params=params, data=data, json=json_body, headers=headers)
            else:
                raise ValueError(f"Unsupported retry method: {method}")
        except (httpx.TimeoutException, httpx.ConnectError) as exc:
            last_exc = exc
            if attempt < max_retries:
                sleep_fn(base_delay * (2**attempt) + random.uniform(0.0, 0.1))
                continue
            raise

        if circuit_breaker is not None and (resp.status_code != 403 or record_403):
            circuit_breaker.record_status(resp.status_code)
        if resp.status_code in TRANSIENT_RETRY_STATUSES and attempt < max_retries:
            retry_after = _parse_retry_after(resp.headers.get("retry-after", ""))
            delay = (
                retry_after
                if retry_after is not None
                else base_delay * (2**attempt) + random.uniform(0.0, 0.1)
            )
            sleep_fn(delay)
            continue
        return resp
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Unreachable retry state")


def request_get_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    rate_limiter: RateLimiter | None = None,
    circuit_breaker: CircuitBreaker | None = None,
    record_403: bool = True,
    max_retries: int = 2,
    base_delay: float = 0.5,
    sleeper: Callable[[float], None] | None = None,
) -> httpx.Response:
    """Execute a read-only GET with rate limiting, circuit breaker, and retry backoff."""
    return request_with_retry(
        client,
        "GET",
        url,
        params=params,
        headers=headers,
        rate_limiter=rate_limiter,
        circuit_breaker=circuit_breaker,
        record_403=record_403,
        max_retries=max_retries,
        base_delay=base_delay,
        sleeper=sleeper,
    )


def request_post_with_retry(
    client: httpx.Client,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    json_body: Any = None,
    headers: dict[str, str] | None = None,
    rate_limiter: RateLimiter | None = None,
    circuit_breaker: CircuitBreaker | None = None,
    record_403: bool = True,
    max_retries: int = 2,
    base_delay: float = 0.5,
    sleeper: Callable[[float], None] | None = None,
) -> httpx.Response:
    """Execute a read-only form POST with rate limiting, circuit breaker, and retry backoff."""
    return request_with_retry(
        client,
        "POST",
        url,
        params=params,
        data=data,
        json_body=json_body,
        headers=headers,
        rate_limiter=rate_limiter,
        circuit_breaker=circuit_breaker,
        record_403=record_403,
        max_retries=max_retries,
        base_delay=base_delay,
        sleeper=sleeper,
    )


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
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError as exc:
        raise AppError(
            error_code,
            "URL 格式或埠號無效。",
            hint="僅允許連線至已授權的澳門城市大學網域，且 URL 不可包含 userinfo 或非法埠號。",
        ) from exc
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise AppError(
            error_code,
            "拒絕包含帳號或密碼資訊的 URL。",
            hint="僅允許連線至已授權的澳門城市大學網域，且 URL 不可包含 userinfo。",
        )
    allowed = {h.lower() for h in allowed_hosts}
    valid_port = port in (None, 443) or (allow_8082_for_tronclass and host == TRONCLASS_HOST and port == 8082)
    if parsed.scheme != "https" or host not in allowed or not valid_port:
        raise AppError(
            error_code,
            f"拒絕向未授權網域發起請求：{host or url}",
            hint="僅允許連線至已授權的澳門城市大學網域。",
        )


def _looks_like_login_html(head: bytes) -> bool:
    """Best-effort detection of an HTML login interstitial returned with HTTP 200."""
    lowered = head.lower()
    if not any(marker in lowered for marker in (b"<html", b"<!doctype html", b"<form", b"<title")):
        return False
    if re.search(rb"""(?:type|name|id)\s*=\s*["']?password\b""", lowered):
        return True
    if any(
        marker in lowered
        for marker in (
            b"login.microsoftonline.com",
            b"/cas/login",
            b"/auth/login",
            b"/user/login",
            b"name=\"username\"",
            b"name='username'",
            b"id=\"username\"",
            b"id='username'",
        )
    ):
        return True
    return any(
        marker in lowered or marker in head
        for marker in (
            b"login",
            b"sign in",
            b"sign-in",
            "登入".encode(),
            "登录".encode(),
        )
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
    expect_pdf: bool | None = None,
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
        "trust_env": False,
    }
    if cookies is not None:
        client_kwargs["cookies"] = cookies
    if transport is not None:
        client_kwargs["transport"] = transport

    with httpx.Client(**client_kwargs) as client:
        for _ in range(max_hops):
            if is_login_redirect_url(current_url):
                raise AppError(
                    "not_authenticated",
                    "下載會話已失效並被重導向至登入頁。",
                    hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                )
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
                        if is_login_redirect_url(current_url):
                            raise AppError(
                                "not_authenticated",
                                "下載會話已失效並被重導向至登入頁。",
                                hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                            )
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

                    headers_lower = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                    content_type = headers_lower.get("content-type", "").lower()
                    final_url = str(resp.url)
                    if is_login_redirect_url(final_url):
                        raise AppError(
                            "not_authenticated",
                            "下載會話已失效：伺服器回傳登入頁面而非檔案。",
                            hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                        )
                    require_pdf = (
                        expect_pdf
                        if expect_pdf is not None
                        else (
                            dest_path.suffix.lower() == ".pdf"
                            or urlparse(final_url).path.lower().endswith(".pdf")
                            or urlparse(current_url).path.lower().endswith(".pdf")
                            or "application/pdf" in content_type
                        )
                    )
                    if require_pdf and "text/html" in content_type:
                        raise AppError(
                            "not_authenticated",
                            "下載會話已失效：伺服器回傳 HTML 登入頁面而非 PDF。",
                            hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                        )

                    total = 0
                    head = bytearray()
                    pdf_magic_checked = False
                    html_checked = False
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
                            if len(head) < 8192:
                                head.extend(chunk[: 8192 - len(head)])
                            if require_pdf and not pdf_magic_checked and len(head) >= 5:
                                stripped = bytes(head).lstrip(b"\xef\xbb\xbf \t\r\n")
                                if not stripped.startswith(b"%PDF-"):
                                    if stripped.startswith(b"<") or _looks_like_login_html(bytes(head)):
                                        raise AppError(
                                            "not_authenticated",
                                            "下載會話已失效：伺服器回傳 HTML 登入頁面而非 PDF。",
                                            hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                                        )
                                    raise AppError(
                                        fetch_error_code,
                                        "下載內容不是有效的 PDF 檔案（缺少 %PDF- 標頭）。",
                                    )
                                pdf_magic_checked = True
                            if not require_pdf and not html_checked and len(head) >= 8192:
                                if _looks_like_login_html(bytes(head)):
                                    raise AppError(
                                        "not_authenticated",
                                        "下載會話已失效：伺服器回傳登入頁面而非檔案。",
                                        hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                                    )
                                html_checked = True
                            fh.write(chunk)
                    head_bytes = bytes(head)
                    if require_pdf and not pdf_magic_checked:
                        stripped = head_bytes.lstrip(b"\xef\xbb\xbf \t\r\n")
                        if not stripped.startswith(b"%PDF-"):
                            if stripped.startswith(b"<") or _looks_like_login_html(head_bytes):
                                raise AppError(
                                    "not_authenticated",
                                    "下載會話已失效：伺服器回傳 HTML 登入頁面而非 PDF。",
                                    hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                                )
                            raise AppError(
                                fetch_error_code,
                                "下載內容不是有效的 PDF 檔案（缺少 %PDF- 標頭）。",
                            )
                    if not require_pdf and not html_checked and _looks_like_login_html(head_bytes):
                        raise AppError(
                            "not_authenticated",
                            "下載會話已失效：伺服器回傳登入頁面而非檔案。",
                            hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                        )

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


def normalize_cookie_key(name: str, domain: str, path: str = "/") -> tuple[str, str, str]:
    """Normalize a cookie deduplication key (`(name, host, path)`)."""
    return (name, domain.lstrip(".").lower(), path or "/")


def persist_cookie_jar_updates(
    vault: SessionVault,
    record: SessionRecord,
    jar: Any,
    *,
    sent_keys: set[tuple[str, str, str]] | None = None,
) -> None:
    """Merge refreshed allowlisted cookies (and remove server-deleted ones) in SessionVault."""
    now = time.time()
    jar_map: dict[tuple[str, str, str], StoredCookie] = {}
    for cookie in jar:
        domain = (cookie.domain or "").lstrip(".").lower()
        if domain not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        if not cookie.name or not cookie.value:
            continue
        exp = int(cookie.expires) if cookie.expires is not None else None
        if exp is not None and exp <= now:
            continue
        path = cookie.path or "/"
        key = normalize_cookie_key(cookie.name, domain, path)
        jar_map[key] = StoredCookie(
            name=cookie.name,
            value=cookie.value,
            domain=domain or TRONCLASS_HOST,
            path=path,
            expires=exp,
        )

    removed_keys = (sent_keys - set(jar_map.keys())) if sent_keys else set()
    if not jar_map and not removed_keys:
        return
    initial_map: dict[tuple[str, str, str], StoredCookie] = {}
    for cookie in record.cookies:
        key = normalize_cookie_key(cookie.name, cookie.domain, cookie.path)
        initial_map[key] = StoredCookie(
            name=cookie.name,
            value=cookie.value,
            domain=cookie.domain.lstrip(".").lower(),
            path=cookie.path or "/",
            expires=cookie.expires,
        )
    changed_domains: set[str] = {key[1] for key in removed_keys}
    for key, updated in jar_map.items():
        baseline = initial_map.get(key)
        if (
            baseline is None
            or baseline.value != updated.value
            or baseline.expires != updated.expires
        ):
            changed_domains.add(key[1])

    def _merge(latest: SessionRecord) -> SessionRecord | None:
        if (
            latest.saved_at != record.saved_at
            or latest.auth_method != record.auth_method
            or not _lineage_matches_for_domains(record, latest, changed_domains)
        ):
            return None
        merged: dict[tuple[str, str, str], StoredCookie] = {}
        changed = False
        for existing in latest.cookies:
            norm_key = normalize_cookie_key(existing.name, existing.domain, existing.path)
            if norm_key in removed_keys:
                baseline = initial_map.get(norm_key)
                if (
                    baseline is not None
                    and baseline.value == existing.value
                    and baseline.expires == existing.expires
                ):
                    changed = True
                    continue
            normalized_domain = norm_key[1] or existing.domain
            if existing.domain != normalized_domain and norm_key in merged:
                changed = True
                continue
            merged[norm_key] = StoredCookie(
                name=existing.name,
                value=existing.value,
                domain=normalized_domain,
                path=norm_key[2],
                expires=existing.expires,
            )

        for key, upd in jar_map.items():
            prev = merged.get(key)
            baseline = initial_map.get(key)
            if baseline is None:
                if prev is None:
                    merged[key] = upd
                    changed = True
                continue
            if prev is None:
                # Do not resurrect a cookie deleted by a newer request.
                continue
            if prev.value != baseline.value or prev.expires != baseline.expires:
                # A newer request already rotated this cookie; never roll it back.
                continue
            if prev.value != upd.value or prev.expires != upd.expires:
                merged[key] = upd
                changed = True
        if not changed:
            return None
        return latest.model_copy(update={"cookies": list(merged.values())})

    if not vault.update_cookies(_merge):
        # Session was cleared or replaced by a new login; never resurrect stale cookies.
        return


def build_valid_cookies(
    record: SessionRecord,
    *,
    allowed_hosts: Iterable[str] | None = None,
) -> httpx.Cookies:
    """Build an httpx.Cookies jar skipping expired or disallowed cookies."""
    now = time.time()
    jar = httpx.Cookies()
    permitted = (
        {host.lstrip(".").lower() for host in allowed_hosts}
        if allowed_hosts is not None
        else set(ALLOWED_SESSION_COOKIE_HOSTS)
    )
    for cookie in record.cookies:
        if not cookie.name or not cookie.value:
            continue
        if cookie.expires is not None and cookie.expires <= now:
            continue
        domain = cookie.domain.lstrip(".").lower()
        if domain not in permitted or domain not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        expires = int(cookie.expires) if cookie.expires is not None else None
        jar.jar.set_cookie(
            Cookie(
                version=0,
                name=cookie.name,
                value=cookie.value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=True,
                domain_initial_dot=False,
                path=cookie.path or "/",
                path_specified=True,
                secure=True,
                expires=expires,
                discard=expires is None,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )
        )
    return jar


def collect_jar_keys(jar: httpx.Cookies) -> set[tuple[str, str, str]]:
    """Return normalized keys currently present in an `httpx.Cookies` jar."""
    return {
        normalize_cookie_key(c.name, c.domain or TRONCLASS_HOST, c.path or "/")
        for c in jar.jar
        if c.name and c.value
    }


class TronClassHttpClient:
    """Authenticated HTTP client for CityU TronClass endpoints."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        base_url: str = BASE_URL,
        rpm: int | None = None,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
        rate_limiter: RateLimiter | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self.vault = vault or SessionVault()
        self.base_url = base_url.rstrip("/")
        effective_rpm = rpm if rpm is not None else configured_rpm(TRONCLASS_RPM_ENV, DEFAULT_TRONCLASS_RPM)
        self.rate_limiter = rate_limiter or get_shared_rate_limiter(TRONCLASS_HOST, rpm=effective_rpm)
        self.circuit_breaker = circuit_breaker or get_shared_circuit_breaker(TRONCLASS_HOST)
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

    def _check_403_reason(self, client: httpx.Client, request_url: str) -> AppError:
        """Disambiguate session expiry from resource-level 403 permission denials."""
        path = urlparse(request_url).path
        if path == "/api/my-semesters":
            return _not_authenticated_error("HTTP 403")
        with contextlib.suppress(httpx.HTTPError):
            probe = request_get_with_retry(
                client,
                f"{self.base_url}/api/my-semesters",
                headers={"Accept": "application/json"},
                rate_limiter=self.rate_limiter,
                circuit_breaker=self.circuit_breaker,
                record_403=False,
            )
            if probe.status_code == 200 and self._probe_confirms_session(probe):
                if path.startswith("/api/forum/categories/"):
                    return AppError(
                        "forbidden",
                        "無權存取此討論區分類（可能不屬於你所屬的小組，或尚未對學生開放）。",
                        hint="請先呼叫 list_course_discussions 確認你有權存取的討論區分類。",
                    )
                return AppError("forbidden", "無權存取該資源（HTTP 403），目前登入會話仍有效。")
        return _not_authenticated_error("HTTP 403")

    @staticmethod
    def _probe_confirms_session(probe: httpx.Response) -> bool:
        content_type = probe.headers.get("content-type", "").lower()
        if "text/html" in content_type:
            return False
        try:
            payload = probe.json()
        except ValueError:
            return False
        return isinstance(payload, dict) and isinstance(payload.get("semesters"), list)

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
        cookies = build_valid_cookies(record, allowed_hosts=ALLOWED_AUTH_HOSTS)
        if not cookies.jar:
            raise _not_authenticated_error()
        sent_keys = collect_jar_keys(cookies)
        current_url = self._resolve_url(path_or_url)
        self._ensure_allowed_host(current_url)

        client_kwargs: dict[str, Any] = {
            "cookies": cookies,
            "headers": {"User-Agent": DEFAULT_USER_AGENT, "Accept": accept},
            "timeout": self.timeout,
            "follow_redirects": False,
            "verify": build_ssl_context(),
            "trust_env": False,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        with httpx.Client(**client_kwargs) as client:
            for hop in range(max_hops):
                self._ensure_allowed_host(current_url)
                try:
                    response = request_get_with_retry(
                        client,
                        current_url,
                        params=params if hop == 0 else None,
                        rate_limiter=self.rate_limiter,
                        circuit_breaker=self.circuit_breaker,
                        record_403=False,
                    )
                except httpx.HTTPError as exc:
                    raise AppError(
                        "network_error",
                        f"請求 TronClass 失敗：{type(exc).__name__}",
                        hint="請檢查本機網路或學校 TronClass 服務是否可達。",
                    ) from exc

                if 300 <= response.status_code < 400:
                    if not follow_redirects:
                        persist_cookie_jar_updates(
                            self.vault, record, client.cookies.jar, sent_keys=sent_keys
                        )
                        return response
                    location = response.headers.get("location", "")
                    if not location:
                        break
                    next_url = urljoin(current_url, location)
                    if not allow_identity_redirect and is_login_redirect_url(next_url):
                        raise _not_authenticated_error("會話已失效並被重導向至統一認證")
                    current_url = next_url
                    continue

                if response.status_code == 401:
                    raise _not_authenticated_error("HTTP 401")
                if response.status_code == 403:
                    raise self._check_403_reason(client, str(response.url))

                persist_cookie_jar_updates(self.vault, record, client.cookies.jar, sent_keys=sent_keys)
                return response

        raise AppError("too_many_redirects", "TronClass 重導向次數過多。")

    def stream_first_hop(
        self,
        path_or_url: str,
        *,
        accept: str = "*/*",
        timeout: float = 30.0,
    ):
        """Context manager returning `(status_code, headers_lower, final_url, iter_bytes_fn)` or raising."""
        record = self._load_session()
        cookies = build_valid_cookies(record, allowed_hosts=ALLOWED_AUTH_HOSTS)
        if not cookies.jar:
            raise _not_authenticated_error()
        sent_keys = collect_jar_keys(cookies)
        target_url = self._resolve_url(path_or_url)
        self._ensure_allowed_host(target_url)

        client_kwargs: dict[str, Any] = {
            "cookies": cookies,
            "headers": {"User-Agent": DEFAULT_USER_AGENT, "Accept": accept},
            "timeout": timeout,
            "follow_redirects": False,
            "verify": build_ssl_context(),
            "trust_env": False,
        }
        if self._transport is not None:
            client_kwargs["transport"] = self._transport

        @contextlib.contextmanager
        def _cm():
            with httpx.Client(**client_kwargs) as client:
                self.circuit_breaker.ensure_allowed()
                self.rate_limiter.wait()
                try:
                    with client.stream("GET", target_url) as resp:
                        if resp.status_code == 401:
                            raise _not_authenticated_error("HTTP 401")
                        if resp.status_code == 403:
                            raise self._check_403_reason(client, str(resp.url))
                        self.circuit_breaker.record_status(resp.status_code)
                        headers_lower = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                        yield resp.status_code, headers_lower, str(resp.url), resp.iter_bytes
                except httpx.HTTPError as exc:
                    raise AppError(
                        "network_error",
                        f"請求 TronClass 失敗：{type(exc).__name__}",
                        hint="請檢查本機網路或學校 TronClass 服務是否可達。",
                    ) from exc
                persist_cookie_jar_updates(self.vault, record, client.cookies.jar, sent_keys=sent_keys)

        return _cm()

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
