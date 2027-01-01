"""Shared base HTTP session & CAS SSO navigation for URP portal modules."""

from __future__ import annotations

import json
import posixpath
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import (
    ALLOWED_AUTH_HOSTS,
    DEFAULT_URP_RPM,
    DEFAULT_USER_AGENT,
    IDENTITY_HOST,
    TRONCLASS_HOST,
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
from .tronclass import TronClassClient, _skip_js_regex_literal
from .vault import SessionRecord, SessionVault, session_identity_digest

JS_REDIRECT_RE = re.compile(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]")
JS_REDIRECT_STUB_MAX_CHARS = 2000
LOGIN_PASSWORD_RE = re.compile(r"""<input[^>]+type\s*=\s*["']password["']""", re.IGNORECASE)
INLINE_EVENT_ATTR_RE = re.compile(r"on\w+", re.IGNORECASE)
_ICAN_PORTAL_APP_KEYWORDS = ("服務申請", "服务申请", "service application")
_URP_SSO_HINT = (
    "請執行 `cityu-tronclass-mcp login-browser` 重新整理 TronClass、Keycloak 與 URP 會話後再試。"
)
SCRIPT_BLOCK_RE = re.compile(
    r"(<script\b[^>]*>)(.*?)(</script\s*>)",
    re.IGNORECASE | re.DOTALL,
)


def _reject_json_constant(constant: str) -> Any:
    raise ValueError(f"Unsupported JSON constant: {constant}")


def _strip_js_comments_in_code(code: str) -> str:
    """Blank out JS comments while preserving string contents and newlines."""
    chars = list(code)
    index = 0
    quote = ""
    length = len(chars)
    while index < length:
        char = chars[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "\"'`":
            quote = char
            index += 1
            continue
        if char == "/" and index + 1 < length:
            # Do not treat an escaped slash (common in URL regex literals) as
            # the start of a comment.
            if index > 0 and chars[index - 1] == "\\":
                index += 1
                continue
            next_char = chars[index + 1]
            if next_char == "/":
                chars[index] = " "
                chars[index + 1] = " "
                index += 2
                while index < length and chars[index] not in "\r\n":
                    chars[index] = " "
                    index += 1
                continue
            if next_char == "*":
                chars[index] = " "
                chars[index + 1] = " "
                index += 2
                while index < length:
                    if (
                        chars[index] == "*"
                        and index + 1 < length
                        and chars[index + 1] == "/"
                    ):
                        chars[index] = " "
                        chars[index + 1] = " "
                        index += 2
                        break
                    if chars[index] not in "\r\n":
                        chars[index] = " "
                    index += 1
                continue
            # A quote inside a regex must not hide comments later in the script.
            regex_end = _skip_js_regex_literal(code, index)
            if regex_end is not None:
                index = regex_end
                continue
        index += 1
    return "".join(chars)


def _strip_js_comments(text: str) -> str:
    """Strip comments from inline scripts, or from the whole snippet when it is plain JS."""
    matches = list(SCRIPT_BLOCK_RE.finditer(text))
    if not matches:
        return _strip_js_comments_in_code(text)
    parts: list[str] = []
    last = 0
    for match in matches:
        parts.append(text[last : match.start()])
        parts.append(match.group(1))
        parts.append(_strip_js_comments_in_code(match.group(2)))
        parts.append(match.group(3))
        last = match.end()
    parts.append(text[last:])
    return "".join(parts)


def extract_js_json_value(text: str, lhs_pattern: str, default: Any = None) -> Any:
    """Extract a JSON literal assigned after `lhs_pattern` using `JSONDecoder.raw_decode`."""
    decoder = json.JSONDecoder(parse_constant=_reject_json_constant)
    cleaned_text = _strip_js_comments(text)
    for match in re.finditer(lhs_pattern, cleaned_text):
        rest = cleaned_text[match.end() :].lstrip()
        if not rest:
            continue
        try:
            value, end = decoder.raw_decode(rest)
        except ValueError:
            continue
        # Reject JS identifier prefixes such as `nullables` or `InfinityLoop`.
        if end < len(rest) and (rest[end].isalnum() or rest[end] in "_$"):
            continue
        if value is None and default is not None:
            continue
        return value
    return default


def resolve_urp_target(base: str, target: str) -> str:
    try:
        resolved = urljoin(base, target.strip())
        _ = urlparse(resolved).port
        return resolved
    except ValueError as exc:
        raise AppError("urp_fetch_failed", "URP 重新導向網址格式無效。") from exc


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


def _safe_https_url(url: str) -> tuple[str, str] | None:
    """Return (host, raw_path) for a safe HTTPS URL on the default port."""
    if not isinstance(url, str) or url != url.strip():
        return None
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url):
        return None
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() != "https" or port not in (None, 443):
        return None
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        return None
    if not host:
        return None
    return host, parsed.path or "/"


def _normalize_url_path(raw_path: str) -> str:
    decoded = raw_path or "/"
    for _ in range(3):
        next_decoded = unquote(decoded).replace("\\", "/")
        if next_decoded == decoded:
            break
        decoded = next_decoded
    normalized = posixpath.normpath(decoded)
    if not normalized.startswith("/"):
        normalized = f"/{normalized}"
    if normalized != "/":
        normalized = "/" + normalized.lstrip("/")
    return normalized.lower()


def _urp_https_path(url: str) -> str | None:
    """Return a normalized path for an HTTPS URP URL, or None for unsafe/other URLs."""
    safe = _safe_https_url(url)
    if safe is None or safe[0] != URP_HOST:
        return None
    return _normalize_url_path(safe[1])


def _is_ican_url(url: str) -> bool:
    path = _urp_https_path(url)
    return path is not None and (path == "/urp/ican" or path.startswith("/urp/ican/"))


def _path_looks_like_logout(path: str) -> bool:
    normalized = _normalize_url_path(path)
    return is_logout_redirect_url(f"https://{URP_HOST}{normalized}")


def _is_urp_login_url(url: str) -> bool:
    path = _urp_https_path(url)
    if path is None or (path != "/urp" and not path.startswith("/urp/")):
        return False
    return "/login" in path or "/signin" in path


def _is_urp_portal_url(url: str) -> bool:
    path = _urp_https_path(url)
    if path is None or (path != "/urp" and not path.startswith("/urp/")):
        return False
    if "/login" in path or "/signin" in path or _path_looks_like_logout(path):
        return False
    return not is_logout_redirect_url(url)


def _is_strict_ican_bridge_url(url: str) -> bool:
    safe = _safe_https_url(url)
    if safe is None:
        return False
    host, raw_path = safe
    return host == URP_HOST and raw_path == "/soffice/IdentityLogin.aspx"


def _is_ican_bootstrap_redirect_url(url: str) -> bool:
    safe = _safe_https_url(url)
    if safe is None:
        return False
    host, raw_path = safe
    if host not in {URP_HOST, IDENTITY_HOST}:
        return False
    return not (
        is_logout_redirect_url(url)
        or _path_looks_like_logout(_normalize_url_path(raw_path))
    )


def _ican_portal_sso_error(message: str) -> AppError:
    return AppError(
        "needs_browser_sso",
        message,
        hint=_URP_SSO_HINT,
    )


def _has_visible_password_field(resp: httpx.Response) -> bool:
    if not resp.text:
        return False
    visible = strip_hidden_html(resp.text[:50000])
    return bool(LOGIN_PASSWORD_RE.search(visible))


class _IcanPortalLoginRequired(Exception):
    """Internal signal that a URP ICAN request reached the login flow."""


def _is_ajax_error_redirect(sample: str, match_start: int) -> bool:
    """Return True when a scripted redirect belongs to an AJAX/HTTP error handler."""
    script_open = -1
    script_close = -1
    for tag in re.finditer(r"<(/?)script\b", sample[:match_start], re.IGNORECASE):
        if tag.group(1):
            script_close = tag.start()
        else:
            script_open = tag.start()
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


def _iter_resolved_js_redirect_targets(sample: str, base_url: str = "") -> Iterator[str]:
    """Yield executable JS redirect targets, skipping non-redirect handlers/attributes."""
    for match in JS_REDIRECT_RE.finditer(sample):
        if _is_ajax_error_redirect(sample, match.start()):
            continue
        if _is_in_inline_event_attribute(sample, match.start()):
            continue
        target = match.group(1).strip()
        if not target:
            continue
        resolved = resolve_urp_target(base_url, target)
        yield resolved


def _iter_safe_js_redirect_targets(sample: str, base_url: str = "") -> Iterator[str]:
    """Yield JS redirect targets after filtering out logout/sign-out endpoints."""
    for resolved in _iter_resolved_js_redirect_targets(sample, base_url):
        if is_logout_redirect_url(resolved):
            continue
        yield resolved


def _is_js_logout_stub(html: str) -> bool:
    """Recognize a standalone logout instruction, never a page's sign-out control."""
    if len(html) >= JS_REDIRECT_STUB_MAX_CHARS or "window.location.href" not in html:
        return False
    soup = BeautifulSoup(html, "html.parser")
    if (soup.body or soup).get_text(strip=True):
        return False
    for script in soup.find_all("script"):
        if script.find_parent(["template", "noscript"]) is not None:
            continue
        code = _strip_js_comments_in_code(str(script.string or "")).strip().rstrip(";").strip()
        match = JS_REDIRECT_RE.fullmatch(code)
        if match and is_logout_redirect_url(match.group(1).strip()):
            return True
    return False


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
    def _session_client(self, *, expected_session: str | None = None) -> Iterator[httpx.Client]:
        record = self._load_record()
        if expected_session is not None and (
            session_identity_digest(record, URP_HOST, TRONCLASS_HOST) != expected_session
        ):
            raise AppError("confirmation_mismatch", "會話已變更，請重新預覽研討室預約。")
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
        # A redirect can be a normal part of the portal handshake. Only use
        # terminal evidence, never an intermediate hop or a bare permission error.
        last: httpx.Response | None = None

        def observe(response: httpx.Response) -> None:
            nonlocal last
            last = response

        with httpx.Client(**kwargs) as client:  # type: ignore[arg-type]
            client.event_hooks["response"].append(observe)
            try:
                yield client
            except AppError:
                if last is not None and self._session_rejected(last):
                    self.vault.record_session_check(record, URP_HOST, valid=False)
                raise
            else:
                # Some submissions interpret their final response after leaving
                # this context. A login page or redirect is never proof of success.
                if last is not None:
                    if self._session_rejected(last):
                        self.vault.record_session_check(record, URP_HOST, valid=False)
                    elif (
                        last.url.host == URP_HOST
                        and last.status_code == 200
                        and last.request.method == "GET"
                        and not last.extensions.get("cityu_urp_inconclusive")
                    ):
                        self.vault.record_session_check(record, URP_HOST, valid=True)
            finally:
                # A local refresh failure must not change the result of a completed request.
                with suppress(AppError, OSError):
                    persist_cookie_jar_updates(self.vault, record, client.cookies.jar, sent_keys=sent_keys)

    @staticmethod
    def _mark_inconclusive(response: httpx.Response) -> None:
        """Some parsers can return a useful empty result without proving authentication."""
        response.extensions["cityu_urp_inconclusive"] = True

    @staticmethod
    def _json_denies_session(response: httpx.Response) -> bool:
        """An explicit login rejection can arrive as a business error with HTTP 200."""
        if response.url.host != URP_HOST or response.status_code != 200:
            return False
        try:
            payload = response.json()
        except ValueError:
            return False
        from .auth import _envelope_denies_session

        return isinstance(payload, dict) and _envelope_denies_session(payload)

    def _session_rejected(self, response: httpx.Response) -> bool:
        if response.url.host not in {URP_HOST, IDENTITY_HOST}:
            return False
        if response.status_code == 401:
            return True
        if 300 <= response.status_code < 400:
            location = response.headers.get("location", "").strip()
            try:
                target = urljoin(str(response.url), location)
                return bool(location) and (is_logout_redirect_url(target) or _is_login_target_url(target))
            except ValueError:
                return False
        if response.status_code != 200:
            return False
        try:
            return self._json_denies_session(response) or self._looks_like_login_response(response)
        except AppError:
            # Observing a malformed page must not replace the caller's error.
            return False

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
        return looks_like_login_html(sample, str(resp.url)) or _is_js_logout_stub(sample)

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

    def _follow_urp_url(
        self,
        client: httpx.Client,
        url: str,
        *,
        max_hops: int = 12,
        allowed_target: Callable[[str], bool] | None = None,
    ) -> httpx.Response:
        current = url
        for _ in range(max_hops):
            if is_logout_redirect_url(current):
                raise AppError("needs_browser_sso", "URP 會話已失效，請重新登入。")
            if self._is_interactive_sso_host(current):
                raise AppError(
                    "needs_browser_sso",
                    "URP 教務會話已過期並被重導向至微軟統一身份認證。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 透過本機 Edge/Chrome 重新整理會話。",
                )
            self._ensure_allowed_host(current)
            if allowed_target is not None and not allowed_target(current):
                if _is_login_target_url(current):
                    raise AppError("needs_browser_sso", "登入已失效，請重新登入。")
                raise AppError("disallowed_host", "重新導向的目的頁不在此操作的允許範圍內。")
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
                current = resolve_urp_target(current, loc)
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
        parsed = urlparse(resolve_urp_target("", app_url))
        service_values = parse_qs(parsed.query).get("service", [])
        if (parsed.hostname or "").lower() == IDENTITY_HOST and service_values:
            service_url = service_values[0]
            self._ensure_allowed_host(service_url)
            return self._follow_urp_url(client, service_url)
        return self._follow_urp_url(client, app_url)

    @staticmethod
    def _resolve_ican_bridge_url(app_url: Any) -> str:
        if not isinstance(app_url, str) or not app_url:
            raise _ican_portal_sso_error(
                "TronClass 應用中心未提供有效的「服務申請」入口網址。"
            )
        if _is_strict_ican_bridge_url(app_url):
            return app_url
        try:
            parsed = urlparse(app_url)
            host = (parsed.hostname or "").lower()
            service_values = parse_qs(parsed.query).get("service", [])
            safe_app = _safe_https_url(app_url)
        except ValueError as exc:
            raise _ican_portal_sso_error(
                "TronClass 應用中心入口網址格式無效。"
            ) from exc
        if (
            safe_app is not None
            and host == IDENTITY_HOST
            and len(service_values) == 1
            and _is_strict_ican_bridge_url(service_values[0])
        ):
            return service_values[0]
        raise _ican_portal_sso_error(
            "TronClass「服務申請」入口未指向有效的 URP IdentityLogin 橋接網址。"
        )

    def _follow_ican_handoff_url(
        self,
        client: httpx.Client,
        url: str,
        *,
        max_hops: int = 12,
    ) -> httpx.Response:
        current = url
        for _ in range(max_hops):
            if self._is_interactive_sso_host(current) or not _is_ican_bootstrap_redirect_url(current):
                raise _ican_portal_sso_error(
                    "URP 入口登入流程被導向至未授權或需互動式登入的網址，已停止跟隨。"
                )
            if _is_urp_login_url(current):
                raise _ican_portal_sso_error(
                    "URP 入口登入流程仍要求登入，需要透過瀏覽器重新登入。"
                )
            resp = self._request_get(client, current)

            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                loc = loc.strip() if isinstance(loc, str) else loc
                if not loc:
                    raise _ican_portal_sso_error("URP 入口登入流程缺少重導向網址。")
                if is_logout_redirect_url(loc):
                    raise _ican_portal_sso_error(
                        "URP 入口登入流程被導向至登出頁面，已停止跟隨。"
                    )
                if loc.startswith(":///"):
                    loc = loc[1:]
                try:
                    next_url = urljoin(current, loc)
                except ValueError as exc:
                    raise _ican_portal_sso_error(
                        "URP 入口登入流程的重導向網址格式異常。"
                    ) from exc
                if is_logout_redirect_url(next_url):
                    raise _ican_portal_sso_error(
                        "URP 入口登入流程被導向至登出頁面，已停止跟隨。"
                    )
                if (
                    self._is_interactive_sso_host(next_url)
                    or not _is_ican_bootstrap_redirect_url(next_url)
                ):
                    raise _ican_portal_sso_error(
                        "URP 入口登入流程被導向至未授權網址，已停止跟隨。"
                    )
                if _is_urp_login_url(next_url):
                    raise _ican_portal_sso_error(
                        "URP 入口登入流程仍要求登入，需要透過瀏覽器重新登入。"
                    )
                current = next_url
                continue

            if resp.status_code in (401, 403):
                raise _ican_portal_sso_error("URP 入口登入流程需要重新透過瀏覽器登入。")
            if resp.status_code >= 400:
                raise _ican_portal_sso_error(
                    f"URP 入口登入流程未成功建立新門戶會話（HTTP {resp.status_code}）。"
                )
            if self._looks_like_login_response(resp) or _has_visible_password_field(resp):
                raise _ican_portal_sso_error(
                    "URP 入口登入流程返回登入頁面，需要透過瀏覽器重新登入。"
                )
            if (resp.url.host or "").lower() == URP_HOST and len(resp.text) < JS_REDIRECT_STUB_MAX_CHARS:
                sample = resp.text
                content_type = resp.headers.get("content-type", "")
                if not _looks_like_json_body(sample, content_type):
                    raw_targets = list(
                        _iter_resolved_js_redirect_targets(sample, str(resp.url))
                    )
                    if raw_targets:
                        for target in raw_targets:
                            if is_logout_redirect_url(target):
                                raise _ican_portal_sso_error(
                                    "URP IdentityLogin 的 JS 重導向指向登出頁面，已停止跟隨。"
                                )
                        for target in raw_targets:
                            if self._is_interactive_sso_host(target) or not _is_urp_portal_url(target):
                                raise _ican_portal_sso_error(
                                    "URP IdentityLogin 的 JS 重導向目標不在允許的新門戶路徑內。"
                                )
                        if len(raw_targets) > 1:
                            raise _ican_portal_sso_error(
                                "URP IdentityLogin 返回多個不一致的 JS 重導向目標，已停止跟隨。"
                            )
                        current = raw_targets[0]
                        continue
            if resp.status_code != 200 or not _is_urp_portal_url(str(resp.url)):
                raise _ican_portal_sso_error(
                    "URP 入口登入流程未返回有效的新門戶頁面，需要透過瀏覽器重新登入。"
                )
            return resp
        raise _ican_portal_sso_error("URP 入口登入流程重導向次數過多。")

    def _bootstrap_ican_portal_session(self, client: httpx.Client) -> None:
        """Open the Service Application app entry to seed URP NINJA portal cookies."""
        tc = self._get_tronclass()
        try:
            app_url = tc.find_campus_app_url(_ICAN_PORTAL_APP_KEYWORDS)
        except AppError as exc:
            if exc.code == "not_authenticated":
                raise _ican_portal_sso_error(
                    "建立 URP 新門戶會話失敗：TronClass 或統一認證會話已過期。"
                ) from exc
            if exc.code == "needs_browser_sso" and "login-browser" not in (exc.hint or "").lower():
                raise AppError(
                    exc.code,
                    exc.message,
                    hint=_URP_SSO_HINT,
                    details=exc.details,
                ) from exc
            raise
        if not app_url:
            raise AppError(
                "urp_app_not_found",
                "在 TronClass 應用中心找不到「服務申請」入口或啟動連結。",
                hint=(
                    "請執行 `cityu-tronclass-mcp login-browser` 重新登入，"
                    "並確認帳號可在 TronClass 應用中心看到「服務申請」。"
                ),
            )
        start_url = self._resolve_ican_bridge_url(app_url)
        self._follow_ican_handoff_url(client, start_url)

    def _follow_ican_url_once(
        self,
        client: httpx.Client,
        url: str,
        *,
        max_hops: int,
        allow_portal_bootstrap: bool,
    ) -> httpx.Response:
        current = url
        for _ in range(max_hops):
            if self._is_interactive_sso_host(current):
                raise AppError(
                    "needs_browser_sso",
                    "URP 教務會話已過期並被重導向至微軟統一身份認證。",
                    hint=_URP_SSO_HINT,
                )
            if not _is_ican_bootstrap_redirect_url(current):
                raise _ican_portal_sso_error(
                    "URP 新門戶被導向至登出或未授權網址，已停止跟隨。"
                )
            resp = self._request_get(client, current)

            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                loc = loc.strip() if isinstance(loc, str) else loc
                if not loc:
                    raise AppError(
                        "urp_fetch_failed",
                        f"讀取 URP 頁面失敗（HTTP {resp.status_code}，缺少 Location）。",
                    )
                if is_logout_redirect_url(loc):
                    raise _ican_portal_sso_error("URP 會話被重導向至登出頁面，需要重新登入。")
                if loc.startswith(":///"):
                    loc = loc[1:]
                try:
                    next_url = urljoin(current, loc)
                except ValueError as exc:
                    raise AppError(
                        "urp_fetch_failed",
                        "讀取 URP 頁面失敗（重導向網址格式異常）。",
                    ) from exc
                if is_logout_redirect_url(next_url):
                    raise _ican_portal_sso_error("URP 會話被重導向至登出頁面，需要重新登入。")
                if self._is_interactive_sso_host(next_url):
                    raise AppError(
                        "needs_browser_sso",
                        "URP 教務會話已過期並被重導向至微軟統一身份認證。",
                        hint=_URP_SSO_HINT,
                    )
                if not _is_ican_bootstrap_redirect_url(next_url):
                    raise _ican_portal_sso_error(
                        "URP 新門戶被導向至未授權網址，已停止跟隨。"
                    )
                if _is_urp_login_url(next_url):
                    if allow_portal_bootstrap:
                        raise _IcanPortalLoginRequired()
                    raise _ican_portal_sso_error(
                        "URP 新門戶會話仍未建立，需要透過瀏覽器重新登入。"
                    )
                current = next_url
                continue

            if resp.status_code in (401, 403):
                raise AppError(
                    "needs_browser_sso",
                    f"URP 會話已過期或無權限（HTTP {resp.status_code}），需要重新透過瀏覽器登入。",
                    hint=_URP_SSO_HINT,
                )
            if resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"讀取 URP 頁面失敗（HTTP {resp.status_code}）。")

            if (resp.url.host or "").lower() == URP_HOST and len(resp.text) < JS_REDIRECT_STUB_MAX_CHARS:
                sample = resp.text
                content_type = resp.headers.get("content-type", "")
                if not _looks_like_json_body(sample, content_type):
                    raw_targets = list(
                        _iter_resolved_js_redirect_targets(sample, str(resp.url))
                    )
                    if raw_targets:
                        for target in raw_targets:
                            if is_logout_redirect_url(target):
                                raise _ican_portal_sso_error(
                                    "URP 會話被重導向至登出頁面，需要重新登入。"
                                )
                        for target in raw_targets:
                            if self._is_interactive_sso_host(target):
                                raise AppError(
                                    "needs_browser_sso",
                                    "URP 教務會話已過期並被重導向至微軟統一身份認證。",
                                    hint=_URP_SSO_HINT,
                                )
                            if not _is_ican_bootstrap_redirect_url(target):
                                raise _ican_portal_sso_error(
                                    "URP 新門戶被導向至未授權網址，已停止跟隨。"
                                )
                        if len(raw_targets) > 1:
                            raise _ican_portal_sso_error(
                                "URP 新門戶返回多個不一致的 JS 重導向目標，已停止跟隨。"
                            )
                        next_url = raw_targets[0]
                        if _is_urp_login_url(next_url):
                            if allow_portal_bootstrap:
                                raise _IcanPortalLoginRequired()
                            raise _ican_portal_sso_error(
                                "URP 新門戶會話仍未建立，需要透過瀏覽器重新登入。"
                            )
                        current = next_url
                        continue

            if (resp.url.host or "").lower() == IDENTITY_HOST:
                raise AppError(
                    "needs_browser_sso",
                    "CityU CAS 會話需重新透過瀏覽器登入，才能讀取 URP 教務資料。",
                    hint=_URP_SSO_HINT,
                )
            if self._looks_like_login_response(resp) or _has_visible_password_field(resp):
                if _is_urp_portal_url(str(resp.url)):
                    if allow_portal_bootstrap:
                        raise _IcanPortalLoginRequired()
                    raise _ican_portal_sso_error(
                        "URP 新門戶會話仍未建立，需要透過瀏覽器重新登入。"
                    )
                raise AppError(
                    "needs_browser_sso",
                    "URP 回傳登入頁面，會話已過期。",
                    hint=_URP_SSO_HINT,
                )
            return resp
        raise AppError("too_many_redirects", "開啟 URP 頁面時重導向次數過多。")

    def _follow_ican_url(
        self,
        client: httpx.Client,
        url: str,
        *,
        max_hops: int = 12,
    ) -> httpx.Response:
        """Follow an ICAN URL, bootstrapping once only after a URP login response."""
        if not _is_ican_url(url):
            return self._follow_urp_url(client, url, max_hops=max_hops)
        try:
            return self._follow_ican_url_once(
                client,
                url,
                max_hops=max_hops,
                allow_portal_bootstrap=True,
            )
        except _IcanPortalLoginRequired:
            pass
        self._bootstrap_ican_portal_session(client)
        return self._follow_ican_url_once(
            client,
            url,
            max_hops=max_hops,
            allow_portal_bootstrap=False,
        )
