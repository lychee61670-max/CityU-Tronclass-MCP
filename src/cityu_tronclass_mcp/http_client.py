"""Rate-limited HTTPS client with strict host allowlists, cookie refresh, and streaming downloads."""

from __future__ import annotations

import codecs
import contextlib
import math
import os
import random
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx

from .config import (
    ALLOWED_AUTH_HOSTS,
    ALLOWED_SESSION_COOKIE_HOSTS,
    BASE_URL,
    DEFAULT_TRONCLASS_RPM,
    DEFAULT_USER_AGENT,
    IDENTITY_HOST,
    LIBRARY_CAS_HOST,
    TRONCLASS_HOST,
    TRONCLASS_RPM_ENV,
    URP_HOST,
    build_ssl_context,
    configured_rpm,
)
from .errors import AppError
from .privacy import sanitize_path_identifiers, strip_hidden_html
from .request_timing import current_read, failure_kind, request_stage, requested_delay, retry_timeout
from .vault import SessionRecord, SessionVault, StoredCookie


def _default_sleep(delay: float) -> None:
    time.sleep(delay)


def _normalize_cookie_host(domain: str) -> str:
    """Return the lower-case host portion of a stored or jar cookie domain."""
    return str(domain or "").strip().lstrip(".").lower()


def _cookie_is_domain_scoped(domain: str) -> bool:
    """Return True when a cookie domain is explicitly domain-scoped (e.g. `.host`)."""
    return str(domain or "").strip().startswith(".")


def _canonical_stored_domain(domain: str) -> str:
    host = _normalize_cookie_host(domain)
    if not host:
        return ""
    return f".{host}" if _cookie_is_domain_scoped(domain) else host


# RFC 6265 cookie-name is an HTTP token: 1*<any CHAR except CTLs or separators>.
COOKIE_NAME_TOKEN_RE = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")


def is_valid_cookie_name(name: str) -> bool:
    """Return True when *name* is a non-empty RFC 6265 cookie-name token."""
    return isinstance(name, str) and bool(COOKIE_NAME_TOKEN_RE.fullmatch(name))


def is_valid_cookie_value(value: str) -> bool:
    """Return True when *value* contains only visible ASCII characters (0x20-0x7E)."""
    return isinstance(value, str) and all(0x20 <= ord(char) <= 0x7E for char in value)


def is_valid_ascii_cookie(name: str, value: str) -> bool:
    """Return True when *name* and *value* are valid RFC 6265 ASCII cookie data."""
    return is_valid_cookie_name(name) and is_valid_cookie_value(value)


class _ScopedCookieJar(CookieJar):
    """CookieJar that keeps one logical cookie per (name, host, path).

    Python's ``CookieJar`` keys cookies by their raw domain string, so a host-only
    cookie (``host``) and a ``Set-Cookie: ...; Domain=host`` cookie (``.host``)
    coexist in separate buckets and are both sent on the next request. Updating
    or deleting through this subclass reconciles both buckets so the newest
    Set-Cookie instruction wins regardless of ``_cookies`` iteration order.
    """

    @staticmethod
    def _matching_domains(cookies: dict[str, Any], domain: str) -> list[str]:
        target = _normalize_cookie_host(domain)
        return [
            bucket_domain
            for bucket_domain in cookies
            if _normalize_cookie_host(bucket_domain) == target
        ]

    def set_cookie(self, cookie: Cookie) -> None:
        if not is_valid_ascii_cookie(cookie.name, cookie.value):
            # httpx encodes Cookie request headers as strict ASCII; never store
            # a cookie that would later crash every request to this host.
            return
        with self._cookies_lock:
            target_path = cookie.path or "/"
            for bucket_domain in self._matching_domains(self._cookies, cookie.domain):
                paths = self._cookies[bucket_domain]
                for stored_path in list(paths):
                    if (stored_path or "/") != target_path:
                        continue
                    paths[stored_path].pop(cookie.name, None)
                    if not paths[stored_path]:
                        paths.pop(stored_path, None)
                if not paths:
                    self._cookies.pop(bucket_domain, None)
            super().set_cookie(cookie)

    def clear(
        self,
        domain: str | None = None,
        path: str | None = None,
        name: str | None = None,
    ) -> None:
        if domain is None:
            return super().clear(path=path, name=name)
        if name is not None and path is None:
            raise ValueError("domain and path must be given to remove a cookie by name")
        target_path = None if path is None else (path or "/")
        with self._cookies_lock:
            removed = False
            for bucket_domain in self._matching_domains(self._cookies, domain):
                paths = self._cookies[bucket_domain]
                if path is None and name is None:
                    self._cookies.pop(bucket_domain, None)
                    removed = True
                    continue
                for stored_path in list(paths):
                    if target_path is not None and (stored_path or "/") != target_path:
                        continue
                    if name is None:
                        paths.pop(stored_path, None)
                        removed = True
                        continue
                    if name in paths[stored_path]:
                        paths[stored_path].pop(name, None)
                        removed = True
                        if not paths[stored_path]:
                            paths.pop(stored_path, None)
                if not paths:
                    self._cookies.pop(bucket_domain, None)
            if not removed:
                raise KeyError(domain)


def install_scoped_cookie_jar(client: httpx.Client) -> None:
    """Replace a client's jar with a scope-reconciling jar without losing cookies."""
    cookies = getattr(client, "cookies", None)
    jar = getattr(cookies, "jar", None)
    if jar is None or isinstance(jar, _ScopedCookieJar):
        return
    scoped = _ScopedCookieJar(policy=getattr(jar, "_policy", None))
    for cookie in list(jar):
        scoped.set_cookie(cookie)
    cookies.jar = scoped


def _lineage_matches(record: SessionRecord, latest: SessionRecord) -> bool:
    source = record.tronclass_lineage_id.strip() or record.login_lineage_id.strip()
    current = latest.tronclass_lineage_id.strip() or latest.login_lineage_id.strip()
    if source and current:
        return source == current
    return latest.saved_at == record.saved_at and latest.auth_method == record.auth_method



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
        self.wait_within(None)

    def wait_within(self, remaining: float | None) -> bool:
        """Decline an over-budget retry without occupying another rate-limit slot."""
        with self._lock:
            now = self._clock()
            delay = max(0.0, self._next_allowed - now)
            if remaining is not None and delay >= remaining:
                return False
            self._next_allowed = max(now, self._next_allowed) + self._min_interval
        if delay > 0:
            (self._sleeper or _default_sleep)(delay)
        return True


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
_LOGOUT_PATH_RE = re.compile(
    r"(?:^|/)(?:log|sign)[_-]?(?:out|off)(?:[./;]|$)",
    re.IGNORECASE,
)
TRANSIENT_RETRY_STATUSES = frozenset({429, 502, 503, 504})


def _decode_url_path_for_security(path: str) -> str:
    """Decode percent-encoded path segments repeatedly before security checks."""
    decoded = path or ""
    for _ in range(3):
        next_decoded = unquote(decoded).replace("\\", "/")
        if next_decoded == decoded:
            break
        decoded = next_decoded
    return decoded


def is_logout_redirect_url(url: str) -> bool:
    """Return True when a URL points to a logout/sign-out endpoint rather than login."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    path = _decode_url_path_for_security(parsed.path or "")
    return bool(_LOGOUT_PATH_RE.search(path))


_EXTERNAL_SSO_EXACT_HOSTS = frozenset({"login.microsoftonline.com", "login.live.com"})
_EXTERNAL_SSO_SUFFIXES = (".microsoftonline.com", ".msauth.net", ".msftauth.net", ".live.com")


def is_login_redirect_url(url: str) -> bool:
    """Return True only when a URL points to an authentication host or login endpoint."""
    try:
        parsed = urlparse(url)
        if is_logout_redirect_url(url):
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if (
        host in {IDENTITY_HOST, LIBRARY_CAS_HOST}
        or host in _EXTERNAL_SSO_EXACT_HOSTS
        or host.endswith(_EXTERNAL_SSO_SUFFIXES)
    ):
        return True
    path = parsed.path.rstrip("/").lower()
    return path in LOGIN_PATH_CANDIDATES


def is_external_sso_url(url: str) -> bool:
    """Return True only for known Microsoft interactive SSO endpoints."""
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or port not in (None, 443):
        return False
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        return False
    return host in _EXTERNAL_SSO_EXACT_HOSTS or host.endswith(_EXTERNAL_SSO_SUFFIXES)


def _external_sso_app_error(url: str, *, status_code: int | None = None) -> AppError:
    parsed = urlparse(url)
    details: dict[str, Any] = {
        "final_host": (parsed.hostname or "").lower().rstrip("."),
        "final_path": sanitize_path_identifiers(parsed.path or "/"),
    }
    if status_code is not None:
        details["status_code"] = status_code
    return AppError(
        "needs_browser_sso",
        "請求被重導向至微軟統一身份認證，需要完整的瀏覽器 SSO 會話。",
        hint="請執行 `cityu-tronclass-mcp login-browser` 透過本機 Edge/Chrome 完成一次登入後重試。",
        details=details,
    )


def _split_content_disposition_parameters(value: str) -> list[str]:
    """Split Content-Disposition parameters on semicolons outside quoted strings."""
    parts: list[str] = []
    current: list[str] = []
    in_quotes = False
    escaped = False
    for char in value:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if in_quotes and char == "\\":
            current.append(char)
            escaped = True
            continue
        if char == '"':
            in_quotes = not in_quotes
        if char == ";" and not in_quotes:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return parts


def _unquote_content_disposition_value(value: str) -> str:
    raw = value.strip()
    if not raw.startswith('"'):
        return raw
    chars: list[str] = []
    index = 1
    while index < len(raw):
        char = raw[index]
        if char == '"':
            break
        if char == "\\" and index + 1 < len(raw):
            index += 1
            char = raw[index]
        chars.append(char)
        index += 1
    return "".join(chars).strip()


def _decode_content_disposition_ext_value(value: str) -> str:
    """Decode an RFC 5987 ext-value (charset'language'percent-encoded-value)."""
    raw = _unquote_content_disposition_value(value)
    if not raw:
        return ""
    charset, separator, remainder = raw.partition("'")
    if not separator:
        return ""
    _language, separator, encoded = remainder.partition("'")
    if not separator:
        return ""
    charset = charset.strip() or "utf-8"
    try:
        codecs.lookup(charset)
        return unquote(encoded.strip(), encoding=charset, errors="replace").strip()
    except (LookupError, UnicodeError, ValueError):
        return ""


def _filename_from_content_disposition(value: str) -> str:
    """Extract a filename, preferring RFC 5987 filename* over RFC 6266 filename."""
    if not value:
        return ""
    extended_filename = ""
    plain_filename = ""
    for parameter in _split_content_disposition_parameters(value):
        if "=" not in parameter:
            continue
        name, raw_value = parameter.split("=", 1)
        name = name.strip().lower()
        if name == "filename*":
            decoded = _decode_content_disposition_ext_value(raw_value)
            if decoded:
                extended_filename = decoded
        elif name == "filename":
            decoded = _unquote_content_disposition_value(raw_value)
            if decoded and not plain_filename:
                plain_filename = decoded
    return (extended_filename or plain_filename).strip()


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
    install_scoped_cookie_jar(client)
    observation = current_read.get()
    # A comparison spans multiple independent sources. Do not replay a
    # WebForms postback. For a GET, allow one ordinary 20 s timeout plus a
    # short recovery window instead of three consecutive 20 s timeouts.
    # This is a retry window, not a wall-clock deadline for a streamed body.
    if observation is not None:
        observation.requests += 1
        stage = ("POST" if normalized_method == "POST" else "GET") + " " + request_stage(url)
        if normalized_method == "POST":
            max_retries = 0
    retry_until = 0.0
    previous: httpx.Response | None = None
    for attempt in range(max_retries + 1):
        if circuit_breaker is not None:
            circuit_breaker.ensure_allowed()
        started = time.monotonic() if observation is not None else 0.0
        slot = True
        if observation is not None and attempt and type(rate_limiter) is RateLimiter:
            slot = rate_limiter.wait_within(retry_until - started)
        elif rate_limiter is not None:
            rate_limiter.wait()
        options: dict[str, Any] = {}
        if observation is not None:
            sent = time.monotonic()
            observation.rate_wait += sent - started
            if attempt == 0:
                retry_until = sent + 25.0
            else:
                remaining = retry_until - sent
                if not slot or remaining <= 0:
                    observation.retry_exhausted = True
                    if last_exc is not None:
                        raise last_exc
                    assert previous is not None
                    return previous
                options["timeout"] = retry_timeout(client.timeout, remaining)
                observation.retries += 1
            observation.attempts += 1
        try:
            if normalized_method == "GET":
                resp = client.get(url, params=params, headers=headers, **options)
            elif normalized_method == "POST":
                resp = client.post(url, params=params, data=data, json=json_body, headers=headers, **options)
            else:
                raise ValueError(f"Unsupported retry method: {method}")
        except httpx.HTTPError as exc:
            if observation is not None:
                observation.record_attempt(time.monotonic() - sent, stage, failure_kind(exc))
                if isinstance(exc, httpx.TimeoutException):
                    observation.timeouts += 1
            if not isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
                raise
            last_exc = exc
            if attempt < max_retries:
                delay = base_delay * (2**attempt) + random.uniform(0.0, 0.1)
                if observation is not None:
                    if time.monotonic() + delay >= retry_until:
                        observation.retry_exhausted = True
                        raise
                    observation.backoff += delay
                sleep_fn(delay)
                continue
            raise

        if observation is not None:
            problem = f"http_{resp.status_code}" if resp.status_code >= 400 else ""
            observation.record_attempt(time.monotonic() - sent, stage, problem)
        if circuit_breaker is not None and (resp.status_code != 403 or record_403):
            circuit_breaker.record_status(resp.status_code)
        if resp.status_code in TRANSIENT_RETRY_STATUSES and attempt < max_retries:
            header = resp.headers.get("retry-after", "")
            retry_after = requested_delay(header) if observation is not None else _parse_retry_after(header)
            delay = (
                retry_after
                if retry_after is not None
                else base_delay * (2**attempt) + random.uniform(0.0, 0.1)
            )
            if observation is not None:
                if time.monotonic() + delay >= retry_until:
                    observation.retry_exhausted = True
                    return resp
                observation.backoff += delay
                previous, last_exc = resp, None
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
    if not isinstance(url, str) or url != url.strip() or any(
        ord(ch) <= 0x1F or ord(ch) == 0x7F for ch in url
    ):
        raise AppError(
            error_code,
            "URL 格式無效：不可包含前後空白或 ASCII 控制字元。",
            hint="僅允許連線至已授權的澳門城市大學網域，且 URL 不可包含前後空白或控制字元。",
        )
    try:
        httpx.URL(url)
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except (httpx.InvalidURL, TypeError, ValueError) as exc:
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


_LOGIN_HTML_MARKERS = (b"<html", b"<!doctype html", b"<form", b"<title")
_LOGIN_HEURISTIC_EXEMPT_EXTENSIONS = frozenset(
    {
        ".html",
        ".htm",
        ".xhtml",
        ".shtml",
        ".md",
        ".markdown",
        ".mdown",
        ".mkd",
        ".txt",
        ".text",
        ".rst",
        ".csv",
        ".tsv",
        ".log",
        ".json",
        ".jsonl",
        ".xml",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".properties",
        ".py",
        ".pyw",
        ".ipynb",
        ".js",
        ".mjs",
        ".cjs",
        ".jsx",
        ".ts",
        ".tsx",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".groovy",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".cxx",
        ".hpp",
        ".hh",
        ".cs",
        ".vb",
        ".go",
        ".rs",
        ".swift",
        ".m",
        ".mm",
        ".rb",
        ".php",
        ".pl",
        ".pm",
        ".lua",
        ".r",
        ".jl",
        ".sql",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".bat",
        ".cmd",
        ".vue",
        ".svelte",
        ".tex",
        ".bib",
        ".asm",
    }
)
_NON_HTML_TEXT_CONTENT_TYPES = frozenset(
    {
        "text/markdown",
        "text/x-markdown",
        "text/csv",
        "text/tab-separated-values",
        "text/css",
        "text/javascript",
        "application/javascript",
        "application/x-javascript",
        "application/json",
        "text/json",
        "application/xml",
        "text/xml",
        "application/yaml",
        "application/x-yaml",
        "application/toml",
    }
)
_LOGIN_WORD_RE = re.compile(r"(?<![a-z])(?:log[\s-]*in|login|sign[\s-]*in|signin|登入|登录)(?![a-z])")
_LOGIN_PROMPT_RE = re.compile(
    r"(?:please\s+(?:log\s*in|login|sign\s*in)"
    r"(?!\s+(?:is|are|was|were|has|have|had|does|do|did|can|could|may|might|"
    r"will|would|shall|should|forms?|pages?|flows?|examples?|concepts?|tutorials?|"
    r"security|authentication)\b)|"
    r"(?:log\s*in|login|sign\s*in)\s+to\s+continue|"
    r"(?:login|sign[\s-]?in)\s+required|authentication\s+required|"
    r"session\s+(?:has\s+)?(?:expired|timed?\s*out)|"
    r"請(?:先)?登入|请(?:先)?登录|需要登入|需要登录|"
    r"登入(?:以|後)?(?:繼續|继续)|登录(?:以|后)?(?:继续|繼續))"
)
_PASSWORD_FIELD_RE = re.compile(
    r"""<(?:input|textarea)\b[^>]*(?:type|name|id)\s*=\s*["']?password\b"""
)
_USERNAME_FIELD_RE = re.compile(
    r"""<(?:input|textarea)\b[^>]*(?:name|id)\s*=\s*["']?username\b"""
)
_FORM_ACTION_RE = re.compile(
    r"""<form\b[^>]*\baction\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"""
)
_AUTH_ACTION_RE = re.compile(
    r"(?:^|[/.])(?:login|log-in|signin|sign-in|cas|auth|sso)(?:[/.?&#]|$)|login\.microsoftonline\.com"
)
_JS_LOGIN_REDIRECT_RE = re.compile(
    rb"""(?:window\.)?location(?:\.href)?\s*=\s*["'][^"']*"""
    rb"""(?:/login|/signin|/sign-in|/cas/login|/auth/login|/user/login|login\.microsoftonline\.com)[^"']*["']"""
    rb"""|location\.(?:replace|assign)\(\s*["'][^"']*"""
    rb"""(?:/login|/signin|/sign-in|/cas/login|/auth/login|/user/login|login\.microsoftonline\.com)[^"']*["']"""
)
_SUBMIT_INPUT_RE = re.compile(r"""type\s*=\s*["']?submit\b""")


def _strip_html_tags(value: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", value).split())


def _login_heuristic_filename_suffix(name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        with contextlib.suppress(ValueError):
            raw = urlparse(raw).path
    raw = unquote(raw).replace("\\", "/")
    base = raw.rsplit("/", 1)[-1]
    if not base or "." not in base or (base.startswith(".") and base.count(".") == 1):
        return ""
    suffix = f".{base.rsplit('.', 1)[1].lower()}"
    if not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        return ""
    return suffix


def _should_check_login_html(
    headers_lower: Mapping[str, str],
    *,
    final_url: str,
    current_url: str = "",
    filename_hint: str = "",
    has_cookies: bool = True,
) -> bool:
    """Return False for responses that are requested files rather than login interstitials."""
    if not has_cookies:
        # Signed object-storage/public URLs are downloaded without auth cookies; an HTML
        # body there is the requested object, not a login challenge for the user's session.
        return False
    disposition = headers_lower.get("content-disposition", "")
    if disposition and disposition.split(";", 1)[0].strip().lower() == "attachment":
        return False
    names = [filename_hint, _filename_from_content_disposition(disposition)]
    for url in (final_url, current_url):
        if url:
            names.append(unquote(urlparse(url).path))
    for name in names:
        if _login_heuristic_filename_suffix(name) in _LOGIN_HEURISTIC_EXEMPT_EXTENSIONS:
            return False
    media_type = headers_lower.get("content-type", "").split(";", 1)[0].strip().lower()
    return media_type not in _NON_HTML_TEXT_CONTENT_TYPES


def _looks_like_login_html(head: bytes) -> bool:
    """Best-effort detection of an HTML login interstitial returned with HTTP 200.

    Scripts, styles, comments, and hidden elements are ignored; a page only counts as
    a login interstitial when visible login fields/actions/challenges are present.
    """
    if not head:
        return False
    lowered = head.lower()
    if not lowered.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<"):
        return False
    if not any(marker in lowered for marker in _LOGIN_HTML_MARKERS):
        return False
    if _JS_LOGIN_REDIRECT_RE.search(lowered):
        return True
    html_text = head.decode("utf-8", errors="replace")
    cleaned = strip_hidden_html(html_text)
    cleaned_lower = cleaned.lower()
    if not any(tag in cleaned_lower for tag in ("<html", "<head", "<body", "<form", "<title", "<input")):
        return False
    if _PASSWORD_FIELD_RE.search(cleaned_lower):
        return True
    if _USERNAME_FIELD_RE.search(cleaned_lower) and "<form" in cleaned_lower:
        return True
    for marker in ("login.microsoftonline.com", "/cas/login", "/auth/login", "/user/login"):
        if marker in cleaned_lower:
            return True
    action_match = _FORM_ACTION_RE.search(cleaned_lower)
    if action_match:
        action = next((group for group in action_match.groups() if group is not None), "")
        if _AUTH_ACTION_RE.search(action):
            return True
    for segment in re.split(r"</form\s*>", cleaned_lower):
        start = segment.find("<form")
        if start == -1:
            continue
        form = segment[start:]
        if _USERNAME_FIELD_RE.search(form) and (
            _SUBMIT_INPUT_RE.search(form) or "<button" in form
        ):
            return True
        if _LOGIN_WORD_RE.search(form) and any(
            tag in form for tag in ("<input", "<button", "<select", "<textarea")
        ):
            return True
    title_match = re.search(r"<title\b[^>]*>(.*?)(?:</title\s*>|$)", cleaned_lower, re.S)
    if title_match and _LOGIN_WORD_RE.search(_strip_html_tags(title_match.group(1))):
        return True
    for heading in re.findall(r"<h[123]\b[^>]*>(.*?)</h[123]\s*>", cleaned_lower, re.S):
        if _LOGIN_WORD_RE.search(_strip_html_tags(heading)) and (
            "<form" in cleaned_lower or "<input" in cleaned_lower
        ):
            return True
    visible_text = _strip_html_tags(cleaned).lower()
    if _LOGIN_PROMPT_RE.search(visible_text):
        return True
    compact = visible_text.strip(" .!！。…:-_")
    return bool(compact and _LOGIN_WORD_RE.fullmatch(compact))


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
    filename_hint: str = "",
) -> tuple[Path, dict[str, str], str]:
    """Stream a file to disk safely, checking every redirect hop and aborting on size overflow."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    current_url = url
    has_cookies = False
    if cookies is not None:
        try:
            has_cookies = len(cookies.jar) > 0
        except (AttributeError, TypeError):
            has_cookies = True
    effective_filename_hint = filename_hint or dest_path.name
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
        install_scoped_cookie_jar(client)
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
                        location = location.strip() if isinstance(location, str) else location
                        if not location:
                            raise AppError(fetch_error_code, "下載重導向缺少目標位址。")
                        try:
                            current_url = urljoin(current_url, location)
                        except ValueError as exc:
                            raise AppError(fetch_error_code, "下載重導向位址無效。") from exc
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
                        if has_cookies and resp.status_code in (401, 403):
                            raise _not_authenticated_error(f"HTTP {resp.status_code}")
                        raise AppError(fetch_error_code, f"下載失敗（HTTP {resp.status_code}）。")

                    content_len = resp.headers.get("content-length")
                    if (
                        content_len
                        and content_len.isascii()
                        and content_len.isdigit()
                        and int(content_len) > max_bytes
                    ):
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
                            or _login_heuristic_filename_suffix(effective_filename_hint) == ".pdf"
                            or urlparse(final_url).path.lower().endswith(".pdf")
                            or urlparse(current_url).path.lower().endswith(".pdf")
                            or "application/pdf" in content_type
                        )
                    )
                    login_check_active = _should_check_login_html(
                        headers_lower,
                        final_url=final_url,
                        current_url=current_url,
                        filename_hint=effective_filename_hint,
                        has_cookies=has_cookies,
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
                                if login_check_active and _looks_like_login_html(bytes(head)):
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
                    if (
                        not require_pdf
                        and not html_checked
                        and login_check_active
                        and _looks_like_login_html(head_bytes)
                    ):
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


def _normalized_stored_cookie(cookie: StoredCookie) -> StoredCookie:
    host = _normalize_cookie_host(cookie.domain)
    if not host:
        host = str(cookie.domain or "")
    domain = f".{host}" if _cookie_is_domain_scoped(cookie.domain) and host else host
    return StoredCookie(
        name=cookie.name,
        value=cookie.value,
        domain=domain,
        path=cookie.path or "/",
        expires=cookie.expires,
    )


def _same_cookie_state(first: StoredCookie, second: StoredCookie) -> bool:
    return (
        first.name == second.name
        and first.value == second.value
        and (first.path or "/") == (second.path or "/")
        and _canonical_stored_domain(first.domain) == _canonical_stored_domain(second.domain)
        and first.expires == second.expires
    )


def _updated_stored_domain(host: str, raw_domain: str, baseline: StoredCookie | None) -> str:
    domain_scoped = _cookie_is_domain_scoped(raw_domain)
    if domain_scoped and baseline is not None and not _cookie_is_domain_scoped(baseline.domain):
        # Never widen an existing host-only cookie into a domain cookie while merging
        # a server update; keeping it host-only avoids reintroducing the old split.
        domain_scoped = False
    if domain_scoped and host:
        return f".{host}"
    return host or TRONCLASS_HOST


def persist_cookie_jar_updates(
    vault: SessionVault,
    record: SessionRecord,
    jar: Any,
    *,
    sent_keys: set[tuple[str, str, str]] | None = None,
) -> None:
    """Merge refreshed allowlisted cookies (and remove server-deleted ones) in SessionVault."""
    now = time.time()
    initial_map: dict[tuple[str, str, str], StoredCookie] = {}
    initial_states: dict[tuple[str, str, str], list[StoredCookie]] = {}
    for cookie in record.cookies:
        canonical = _normalized_stored_cookie(cookie)
        key = normalize_cookie_key(canonical.name, canonical.domain, canonical.path)
        initial_map[key] = canonical
        initial_states.setdefault(key, []).append(canonical)

    def _is_baseline(key: tuple[str, str, str], cookie: StoredCookie) -> bool:
        return any(_same_cookie_state(cookie, state) for state in initial_states.get(key, ()))

    candidates: dict[tuple[str, str, str], list[tuple[tuple[Any, ...], StoredCookie]]] = {}
    expired_keys: set[tuple[str, str, str]] = set()
    for cookie in jar:
        host = _normalize_cookie_host(cookie.domain)
        if host not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        name = str(cookie.name or "")
        value = str(cookie.value or "")
        if not name:
            continue
        exp = int(cookie.expires) if cookie.expires is not None else None
        path = cookie.path or "/"
        key = normalize_cookie_key(name, host, path)
        baseline = initial_map.get(key)
        if exp is not None and exp <= now:
            if not value or baseline is None or value == baseline.value:
                expired_keys.add(key)
            continue
        if not value:
            continue
        if not is_valid_ascii_cookie(name, value):
            continue
        stored_domain = _updated_stored_domain(host, cookie.domain, baseline)
        candidate = StoredCookie(
            name=name,
            value=value,
            domain=stored_domain,
            path=path,
            expires=exp,
        )
        changed = baseline is None or not _same_cookie_state(candidate, baseline)
        # Deterministically prefer a value that changed relative to the sent baseline
        # (the fresh Set-Cookie) rather than depending on CookieJar bucket order.
        priority = (
            1 if changed else 0,
            1 if _cookie_is_domain_scoped(cookie.domain) else 0,
            1 if exp is not None else 0,
            exp if exp is not None else -1,
            value,
        )
        candidates.setdefault(key, []).append((priority, candidate))
    jar_map = {
        key: max(options, key=lambda item: item[0])[1]
        for key, options in candidates.items()
    }

    removed_keys = ((sent_keys - set(jar_map.keys())) if sent_keys else set()) | {
        key for key in expired_keys if key not in jar_map
    }
    if not jar_map and not removed_keys:
        return

    def _merge(latest: SessionRecord) -> SessionRecord | None:
        if not _lineage_matches(record, latest):
            return None
        merged: dict[tuple[str, str, str], StoredCookie] = {}
        changed = False
        for existing in latest.cookies:
            canonical = _normalized_stored_cookie(existing)
            norm_key = normalize_cookie_key(canonical.name, canonical.domain, canonical.path)
            if norm_key in removed_keys and _is_baseline(norm_key, canonical):
                changed = True
                continue
            if norm_key in merged:
                changed = True
                previous = merged[norm_key]
                if (
                    not _is_baseline(norm_key, previous)
                    and _is_baseline(norm_key, canonical)
                ):
                    continue
                merged[norm_key] = canonical
                continue
            merged[norm_key] = canonical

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
            if not _is_baseline(key, prev):
                # A newer request already rotated this cookie; never roll it back.
                continue
            if not _same_cookie_state(prev, upd):
                merged[key] = upd
                changed = True
        if not changed:
            return None
        return latest.model_copy(update={"cookies": list(merged.values())})

    if not vault.update_cookies(_merge):
        # Session was cleared or replaced by a new login; never resurrect stale cookies.
        return


def build_cookie_jar(
    cookies: Iterable[StoredCookie],
    *,
    allowed_hosts: Iterable[str] | None = None,
) -> httpx.Cookies:
    """Build a scope-reconciling cookie jar skipping expired or disallowed cookies."""
    now = time.time()
    jar = httpx.Cookies(_ScopedCookieJar())
    permitted = (
        {host.lstrip(".").lower() for host in allowed_hosts}
        if allowed_hosts is not None
        else set(ALLOWED_SESSION_COOKIE_HOSTS)
    )
    for cookie in cookies:
        if not cookie.name or not cookie.value:
            continue
        if not is_valid_ascii_cookie(cookie.name, cookie.value):
            continue
        if cookie.expires is not None and cookie.expires <= now:
            continue
        host = _normalize_cookie_host(cookie.domain)
        if host not in permitted or host not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        domain_scoped = _cookie_is_domain_scoped(cookie.domain)
        expires = int(cookie.expires) if cookie.expires is not None else None
        jar.jar.set_cookie(
            Cookie(
                version=0,
                name=cookie.name,
                value=cookie.value,
                port=None,
                port_specified=False,
                domain=f".{host}" if domain_scoped else host,
                domain_specified=domain_scoped,
                domain_initial_dot=domain_scoped,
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


def build_valid_cookies(
    record: SessionRecord,
    *,
    allowed_hosts: Iterable[str] | None = None,
) -> httpx.Cookies:
    """Build an httpx.Cookies jar skipping expired or disallowed cookies."""
    return build_cookie_jar(record.cookies, allowed_hosts=allowed_hosts)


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

    def _check_403_reason(
        self, client: httpx.Client, request_url: str, record: SessionRecord
    ) -> AppError:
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
            if self._observe_session(record, probe):
                if path.startswith("/api/forum/categories/"):
                    return AppError(
                        "forbidden",
                        "無權存取此討論區分類（可能不屬於你所屬的小組，或尚未對學生開放）。",
                        hint="請先呼叫 list_course_discussions 確認你有權存取的討論區分類。",
                    )
                return AppError("forbidden", "無權存取該資源（HTTP 403），目前登入會話仍有效。")
        return _not_authenticated_error("HTTP 403")

    @staticmethod
    def _semester_probe_state(probe: httpx.Response) -> str:
        if probe.status_code != 200:
            return "unverified"
        content_type = probe.headers.get("content-type", "").lower()
        if "text/html" in content_type:
            return "unverified"
        try:
            payload = probe.json()
        except ValueError:
            return "unverified"
        if not isinstance(payload, dict):
            return "unverified"
        # Imported lazily to avoid a circular import: auth depends on http_client.
        from .auth import _envelope_denies_session, _looks_like_semester_payload, _payload_indicates_error

        if _payload_indicates_error(payload):
            return "invalid" if _envelope_denies_session(payload) else "error"
        return "verified" if _looks_like_semester_payload(payload) else "unverified"

    @staticmethod
    def _probe_confirms_session(probe: httpx.Response) -> bool:
        return TronClassHttpClient._semester_probe_state(probe) == "verified"

    def _observe_session(
        self, record: SessionRecord, response: httpx.Response, *, allow_identity_redirect: bool = False
    ) -> bool:
        """Record decisive signals and return whether this was a successful semester probe."""
        host = response.url.host
        if host not in {TRONCLASS_HOST, URP_HOST}:
            return False
        if response.status_code == 401:
            self.vault.record_session_check(record, host, valid=False)
        elif 300 <= response.status_code < 400:
            location = response.headers.get("location", "").strip()
            with contextlib.suppress(ValueError):
                target = urljoin(str(response.url), location)
                if location and (
                    is_logout_redirect_url(target)
                    or (not allow_identity_redirect and is_login_redirect_url(target))
                ):
                    self.vault.record_session_check(record, host, valid=False)
        elif not allow_identity_redirect and host == TRONCLASS_HOST and response.url.path == "/api/my-semesters":
            state = self._semester_probe_state(response)
            if state == "invalid":
                self.vault.record_session_check(record, host, valid=False)
                raise _not_authenticated_error("學期列表回傳未認證狀態")
            if state == "error":
                raise AppError("auth_verify_failed", "學期列表回傳錯誤，無法驗證 TronClass 會話。")
            if state == "verified":
                self.vault.record_session_check(record, host, valid=True)
                return True
        return False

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
        response, _ = self._get_raw_with_session(
            path_or_url,
            params=params,
            accept=accept,
            allow_identity_redirect=allow_identity_redirect,
            follow_redirects=follow_redirects,
            max_hops=max_hops,
        )
        return response

    def _get_raw_with_session(
        self,
        path_or_url: str,
        *,
        accept: str,
        params: dict[str, Any] | None = None,
        allow_identity_redirect: bool = False,
        follow_redirects: bool = True,
        max_hops: int = 8,
    ) -> tuple[httpx.Response, SessionRecord]:
        """Keep parser observations bound to the login that sent the request."""
        record = self._load_session()
        cookies = build_valid_cookies(record, allowed_hosts=ALLOWED_AUTH_HOSTS)
        if not cookies.jar:
            raise _not_authenticated_error()
        sent_keys = collect_jar_keys(cookies)
        current_url = self._resolve_url(path_or_url)
        if allow_identity_redirect and is_external_sso_url(current_url):
            raise _external_sso_app_error(current_url)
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
                if allow_identity_redirect and is_external_sso_url(current_url):
                    raise _external_sso_app_error(current_url)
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

                self._observe_session(record, response, allow_identity_redirect=allow_identity_redirect)
                if 300 <= response.status_code < 400:
                    if not follow_redirects:
                        persist_cookie_jar_updates(
                            self.vault, record, client.cookies.jar, sent_keys=sent_keys
                        )
                        return response, record
                    location = response.headers.get("location", "")
                    location = location.strip() if isinstance(location, str) else location
                    if not location:
                        persist_cookie_jar_updates(
                            self.vault, record, client.cookies.jar, sent_keys=sent_keys
                        )
                        return response, record
                    try:
                        next_url = urljoin(current_url, location)
                    except ValueError as exc:
                        raise AppError("disallowed_host", "TronClass 重導向位址無效。") from exc
                    if is_logout_redirect_url(next_url):
                        raise _not_authenticated_error("會話已失效")
                    if allow_identity_redirect and is_external_sso_url(next_url):
                        raise _external_sso_app_error(next_url, status_code=response.status_code)
                    if not allow_identity_redirect and is_login_redirect_url(next_url):
                        raise _not_authenticated_error("會話已失效並被重導向至統一認證")
                    current_url = next_url
                    continue

                if response.status_code == 401:
                    raise _not_authenticated_error("HTTP 401")
                if response.status_code == 403:
                    raise self._check_403_reason(client, str(response.url), record)

                persist_cookie_jar_updates(self.vault, record, client.cookies.jar, sent_keys=sent_keys)
                return response, record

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
                install_scoped_cookie_jar(client)
                self.circuit_breaker.ensure_allowed()
                self.rate_limiter.wait()
                try:
                    with client.stream("GET", target_url) as resp:
                        if resp.status_code == 401 or 300 <= resp.status_code < 400:
                            self._observe_session(record, resp)
                        if resp.status_code == 401:
                            raise _not_authenticated_error("HTTP 401")
                        if resp.status_code == 403:
                            raise self._check_403_reason(client, str(resp.url), record)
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
        response, record = self._get_raw_with_session(path_or_url, params=params, accept="application/json")
        if response.status_code == 404:
            raise AppError(
                "not_found",
                f"請求的資源不存在：{sanitize_path_identifiers(response.url.path)}",
            )
        # No caller uses a Range header for JSON. Even syntactically valid
        # JSON in a partial response is not proof of a complete course list.
        if response.status_code == 206 or response.status_code >= 400:
            raise AppError(
                "upstream_error",
                f"TronClass 回傳異常狀態碼 HTTP {response.status_code}",
            )
        content_type = response.headers.get("content-type", "")
        if "text/html" in content_type.lower() and is_login_redirect_url(str(response.url)):
            if response.url.host in {TRONCLASS_HOST, URP_HOST}:
                self.vault.record_session_check(record, response.url.host, valid=False)
            raise _not_authenticated_error("伺服器回傳登入頁面")
        try:
            return response.json(), str(response.url)
        except ValueError as exc:
            raise AppError(
                "invalid_json",
                f"TronClass 回傳非 JSON 格式資料（{content_type or 'unknown'}）。",
            ) from exc
