"""Shared base HTTP session & CAS SSO navigation for URP portal modules."""

from __future__ import annotations

import json
import re
import threading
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
    is_login_redirect_url,
    is_logout_redirect_url,
    persist_cookie_jar_updates,
    request_get_with_retry,
    request_post_with_retry,
)
from .privacy import strip_hidden_html
from .tronclass import TronClassClient
from .vault import SessionRecord, SessionVault

JS_REDIRECT_RE = re.compile(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]")
JS_REDIRECT_STUB_MAX_CHARS = 2000
LOGIN_PASSWORD_RE = re.compile(r"""<input[^>]+type\s*=\s*["']password["']""", re.IGNORECASE)
INLINE_EVENT_ATTR_RE = re.compile(r"on\w+", re.IGNORECASE)


def _reject_json_constant(constant: str) -> Any:
    raise ValueError(f"Unsupported JSON constant: {constant}")


def extract_js_json_value(text: str, lhs_pattern: str, default: Any = None) -> Any:
    """Extract a JSON literal assigned after `lhs_pattern` using `JSONDecoder.raw_decode`."""
    decoder = json.JSONDecoder(parse_constant=_reject_json_constant)
    for match in re.finditer(lhs_pattern, text):
        rest = text[match.end() :].lstrip()
        if not rest:
            continue
        try:
            value, end = decoder.raw_decode(rest)
        except ValueError:
            continue
        # Reject JS identifier prefixes such as `nullables` or `InfinityLoop`.
        if end < len(rest) and (rest[end].isalnum() or rest[end] in "_$"):
            continue
        return value
    return default


def _is_login_target_url(url: str) -> bool:
    if is_logout_redirect_url(url):
        return False
    if is_login_redirect_url(url):
        return True
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host == IDENTITY_HOST:
        return True
    path = (parsed.path or "").lower()
    filename = path.rsplit("/", 1)[-1]
    return (
        any(token in path for token in ("/login", "/signin"))
        or filename.startswith(("login", "signin"))
    )


def _is_ajax_error_redirect(sample: str, match_start: int) -> bool:
    """Return True when a scripted redirect belongs to an AJAX/HTTP error handler."""
    script_open = sample.rfind("<script", 0, match_start)
    script_close = sample.rfind("</script", 0, match_start)
    prefix = sample[script_open:match_start] if script_open > script_close else sample[:match_start]
    return bool(
        re.search(
            r"\b(?:xhr|ajax|xmlhttprequest)\b|\bstatus\b\s*===?\s*40[13]\b",
            prefix,
            re.IGNORECASE,
        )
    )


def _looks_like_json_body(sample: str, content_type: str = "") -> bool:
    """Return True when a response should be treated as JSON rather than HTML/JS."""
    if "json" in content_type.lower():
        return True
    stripped = sample.lstrip("\ufeff \t\r\n")
    if stripped.startswith(("{", "[")):
        return True
    if stripped.startswith('"'):
        try:
            json.loads(stripped)
        except ValueError:
            return False
        return True
    return False


def _iter_html_attribute_spans(sample: str) -> Iterator[tuple[str, int, int]]:
    """Yield `(name, value_start, value_end)` spans for attributes in HTML start tags."""
    index = 0
    length = len(sample)
    while index < length:
        lt = sample.find("<", index)
        if lt < 0:
            return
        if sample.startswith("<!--", lt):
            end = sample.find("-->", lt + 4)
            index = length if end < 0 else end + 3
            continue
        name_start = lt + 1
        if name_start >= length or not sample[name_start].isalpha():
            end = sample.find(">", name_start)
            index = length if end < 0 else end + 1
            continue
        cursor = name_start + 1
        while cursor < length and (sample[cursor].isalnum() or sample[cursor] in ":-_"):
            cursor += 1
        while cursor < length:
            while cursor < length and sample[cursor].isspace():
                cursor += 1
            if cursor >= length:
                return
            if sample[cursor] == ">":
                cursor += 1
                break
            if sample[cursor] == "/":
                cursor += 1
                continue
            attr_start = cursor
            while cursor < length and not sample[cursor].isspace() and sample[cursor] not in "=/>":
                cursor += 1
            if cursor == attr_start:
                cursor += 1
                continue
            attr_name = sample[attr_start:cursor]
            while cursor < length and sample[cursor].isspace():
                cursor += 1
            value_start = cursor
            value_end = cursor
            if cursor < length and sample[cursor] == "=":
                cursor += 1
                while cursor < length and sample[cursor].isspace():
                    cursor += 1
                if cursor < length and sample[cursor] in "\"'":
                    quote = sample[cursor]
                    cursor += 1
                    value_start = cursor
                    close = sample.find(quote, cursor)
                    if close < 0:
                        value_end = length
                        cursor = length
                    else:
                        value_end = close
                        cursor = close + 1
                else:
                    value_start = cursor
                    while (
                        cursor < length
                        and not sample[cursor].isspace()
                        and sample[cursor] != ">"
                    ):
                        cursor += 1
                    value_end = cursor
            yield attr_name, value_start, value_end
        index = cursor


def _is_in_inline_event_attribute(sample: str, match_start: int) -> bool:
    """Return True when the JS redirect match lies inside an HTML `on*` attribute value."""
    for attr_name, value_start, value_end in _iter_html_attribute_spans(sample):
        if value_start > match_start:
            return False
        if value_start <= match_start < value_end:
            return bool(INLINE_EVENT_ATTR_RE.fullmatch(attr_name))
    return False


def _iter_safe_js_redirect_targets(sample: str, base_url: str = "") -> Iterator[str]:
    """Yield executable JS redirect targets, skipping non-redirect handlers/attributes."""
    for match in JS_REDIRECT_RE.finditer(sample):
        if _is_ajax_error_redirect(sample, match.start()):
            continue
        if _is_in_inline_event_attribute(sample, match.start()):
            continue
        target = match.group(1).strip()
        if not target:
            continue
        resolved = urljoin(base_url, target) if base_url else target
        if is_logout_redirect_url(resolved):
            continue
        yield resolved


def looks_like_login_html(html: str, base_url: str = "") -> bool:
    """Detect login redirects/forms before hidden `<script>` tags are stripped."""
    if not html:
        return False
    sample = html[:50000]
    # JS redirects often live inside `<script>`, which strip_hidden_html removes.
    # Only treat them as evidence on short redirect stubs; normal pages may contain
    # AJAX 401 handlers or logout links that refer to login routes without redirecting.
    if len(html) < JS_REDIRECT_STUB_MAX_CHARS:
        for resolved in _iter_safe_js_redirect_targets(sample, base_url):
            if _is_login_target_url(resolved):
                return True
    visible = strip_hidden_html(sample)
    return bool(LOGIN_PASSWORD_RE.search(visible) and "<form" in visible.lower())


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
        self._default_download_broker: Any = None
        self._default_download_broker_lock = threading.Lock()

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
        try:
            host = (urlparse(url).hostname or "").lower().rstrip(".")
        except ValueError:
            return False
        return (
            host == "login.microsoftonline.com"
            or host == "login.live.com"
            or host.endswith(".microsoftonline.com")
            or host.endswith(".msauth.net")
            or host.endswith(".msftauth.net")
            or host.endswith(".live.com")
        )

    @staticmethod
    def _looks_like_login_response(resp: httpx.Response) -> bool:
        host = (resp.url.host or "").lower()
        if host == IDENTITY_HOST and not is_logout_redirect_url(str(resp.url)):
            return True
        sample = resp.text[:50000] if resp.text else ""
        content_type = resp.headers.get("content-type", "").lower()
        looks_json = _looks_like_json_body(sample, content_type)
        lowered_sample = sample.lower()
        looks_html = (
            "html" in content_type
            or "<html" in lowered_sample
            or "<form" in lowered_sample
            or "<body" in lowered_sample
        )
        path = (resp.url.path or "").lower()
        if (
            host == URP_HOST
            and not looks_json
            and looks_html
            and any(token in path for token in ("/login", "/signin"))
        ):
            return True
        if looks_json:
            return False
        return looks_like_login_html(sample, str(resp.url))

    def _ensure_urp_session_response(self, resp: httpx.Response, *, context: str) -> None:
        """Raise `needs_browser_sso` for URP redirects, auth failures, or login pages."""
        if 300 <= resp.status_code < 400 or resp.status_code in (401, 403):
            raise AppError(
                "needs_browser_sso",
                f"{context}需要有效的 URP 會話（會話可能已過期或被重導向至登入）。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話。",
            )
        if self._looks_like_login_response(resp):
            raise AppError(
                "needs_browser_sso",
                f"{context}回傳登入頁面，URP 會話已過期。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話。",
            )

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
                loc = loc.strip() if isinstance(loc, str) else loc
                if not loc:
                    raise AppError(
                        "urp_fetch_failed",
                        f"讀取 URP 頁面失敗（HTTP {resp.status_code}，缺少 Location）。",
                    )
                current = urljoin(current, loc)
                continue

            if resp.status_code in (401, 403):
                raise AppError(
                    "needs_browser_sso",
                    f"URP 會話已過期或無權限（HTTP {resp.status_code}），需要重新透過瀏覽器登入。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )

            if resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"讀取 URP 頁面失敗（HTTP {resp.status_code}）。")

            if (resp.url.host or "").lower() == URP_HOST and len(resp.text) < JS_REDIRECT_STUB_MAX_CHARS:
                sample = resp.text
                content_type = resp.headers.get("content-type", "")
                if not _looks_like_json_body(sample, content_type):
                    next_url = next(
                        _iter_safe_js_redirect_targets(sample, str(resp.url)),
                        None,
                    )
                    if next_url is not None:
                        current = next_url
                        continue

            if (resp.url.host or "").lower() == IDENTITY_HOST:
                raise AppError(
                    "needs_browser_sso",
                    "CityU CAS 會話需重新透過瀏覽器登入，才能讀取 URP 教務資料。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 透過本機 Edge/Chrome 登入一次。",
                )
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
