"""Keycloak CAS login and browser cookie import for CityU TronClass."""

from __future__ import annotations

import math
import re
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
from .http_client import (
    build_cookie_jar,
    ensure_allowed_url,
    install_scoped_cookie_jar,
    is_valid_ascii_cookie,
    is_valid_cookie_name,
    is_valid_cookie_value,
)
from .vault import (
    SessionRecord,
    StoredCookie,
    account_key_from_identifier,
    mask_account,
    new_login_lineage_id,
)

LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_SECONDS = 60.0
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_ACCOUNT_ID_KEYS = (
    "userno",
    "username",
    "loginname",
    "loginid",
    "studentid",
    "studentno",
    "studentnumber",
    "code",
    "staffno",
    "identifier",
    "preferredusername",
    "upn",
    "userid",
)
_PROFILE_CONTAINER_KEYS = frozenset(
    {
        "user",
        "data",
        "profile",
        "account",
        "result",
        "me",
        "student",
        "patron",
        "identity",
        "info",
        "attributes",
        "claims",
    }
)
_ACCOUNT_GENERIC_ID_KEYS = frozenset({"code"})
_ACCOUNT_GENERIC_ID_CONTAINERS = frozenset(
    {
        "user",
        "users",
        "profile",
        "profiles",
        "patron",
        "patrons",
        "student",
        "students",
        "account",
        "accounts",
        "me",
        "identity",
        "member",
        "members",
        "customer",
        "customers",
    }
)
_PLACEHOLDER_IDENTIFIERS = frozenset({"none", "null", "undefined"})
_USER_PROFILE_EVIDENCE_KEYS = frozenset(
    {
        "id",
        "userid",
        "userno",
        "username",
        "loginname",
        "loginid",
        "studentid",
        "studentno",
        "studentnumber",
        "staffno",
        "identifier",
        "preferredusername",
        "upn",
        "sub",
        "name",
        "nickname",
        "displayname",
        "email",
        "avatar",
        "avatarurl",
        "avatarurlbig",
        "roles",
        "role",
        "permissions",
        "department",
        "departments",
        "school",
        "college",
        "faculty",
        "isstudent",
        "isteacher",
        "givenname",
        "familyname",
        "groups",
    }
)
_USER_PROFILE_WRAPPER_KEYS = frozenset(
    {
        "user",
        "users",
        "data",
        "profile",
        "account",
        "result",
        "me",
        "student",
        "patron",
        "identity",
        "info",
        "attributes",
        "claims",
        "member",
        "customer",
    }
)
_ERROR_FLAG_KEYS = frozenset(
    {
        "error",
        "errors",
        "errorcode",
        "errcode",
        "errormessage",
        "errormsg",
    }
)
_STATUS_CODE_KEYS = frozenset({"statuscode", "httpstatus", "httpcode"})
_ERROR_STATUS_VALUES = frozenset(
    {
        "error",
        "fail",
        "failed",
        "failure",
        "unauthorized",
        "unauthorised",
        "forbidden",
        "not_authenticated",
        "notauthenticated",
        "unauthenticated",
        "invalid",
        "denied",
        "expired",
        "session_expired",
        "token_expired",
        "not_found",
        "notfound",
        "timeout",
        "unavailable",
    }
)
_SUCCESS_STATUS_VALUES = frozenset(
    {"ok", "success", "succeeded", "true", "yes", "active", "authenticated", "authorized"}
)
_ERROR_STATUS_TOKENS = (
    "error",
    "fail",
    "unauthor",
    "forbidden",
    "denied",
    "invalid",
    "expired",
    "unauthentic",
    "not authenticated",
    "not_authenticated",
    "not authoriz",
    "not_authoriz",
    "not logged",
    "login_required",
    "login required",
    "not_found",
    "notfound",
    "unavailable",
    "timeout",
)
_STATUS_WORD_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_STATUS_ALNUM_WORD_RE = re.compile(r"[a-z0-9]+")
_STATUS_NEGATION_WORDS = frozenset({"0", "no", "none", "non", "not", "never", "without", "zero"})
_STATUS_NEGATION_ARTICLES = frozenset({"a", "an", "any"})
_STATUS_NEGATION_SUFFIXES = frozenset({"free", "none", "zero"})


def _status_words(text: str) -> list[str]:
    spaced = _STATUS_WORD_BOUNDARY_RE.sub(" ", text)
    return _STATUS_ALNUM_WORD_RE.findall(spaced.casefold())


def _status_error_match_state(value: str) -> tuple[bool, bool]:
    """Return (has_unnegated_error, has_negated_error) for status/error text."""
    words = _status_words(value)
    if not words:
        return False, False
    has_negated = False
    for token in _ERROR_STATUS_TOKENS:
        token_words = _status_words(token)
        if not token_words:
            continue
        length = len(token_words)
        for index in range(len(words) - length + 1):
            if not all(
                words[index + offset].startswith(token_words[offset])
                for offset in range(length)
            ):
                continue
            if token_words[0] not in _STATUS_NEGATION_WORDS:
                prev_index = index - 1
                if prev_index >= 0 and words[prev_index] in _STATUS_NEGATION_WORDS:
                    has_negated = True
                    continue
                if (
                    prev_index >= 1
                    and words[prev_index] in _STATUS_NEGATION_ARTICLES
                    and words[prev_index - 1] in _STATUS_NEGATION_WORDS
                ):
                    has_negated = True
                    continue
                if (
                    index + length < len(words)
                    and words[index + length] in _STATUS_NEGATION_SUFFIXES
                ):
                    has_negated = True
                    continue
            return True, has_negated
    if not has_negated:
        for token in _ERROR_STATUS_TOKENS:
            token_words = _status_words(token)
            if len(token_words) != 1:
                continue
            stem = token_words[0]
            for word in words:
                if any(
                    word.startswith(prefix) and word[len(prefix):].startswith(stem)
                    for prefix in ("un", "non", "no")
                ):
                    has_negated = True
    return False, has_negated


def _parse_ascii_signed_int(text: str) -> int | None:
    candidate = text.strip()
    if not candidate:
        return None
    digits = candidate[1:] if candidate[0] in "+-" else candidate
    if not digits or not digits.isascii() or not digits.isdigit():
        return None
    return int(candidate)


def _split_http_status_reason(text: str) -> tuple[int, str] | None:
    normalized = " ".join(text.strip().split())
    if not normalized:
        return None
    parts = normalized.split(" ", 1)
    if len(parts) != 2:
        return None
    number = _parse_ascii_signed_int(parts[0])
    if number is None:
        return None
    reason = parts[1].strip()
    if not reason:
        return None
    return number, reason


def _explicit_normalize_key(key: str) -> str:
    return "".join(ch for ch in str(key).strip().lower() if ch.isalnum())


def _clean_account_identifier(value: object) -> str:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return ""
    text = str(value).strip()
    if not text or text.lower() in _PLACEHOLDER_IDENTIFIERS:
        return ""
    return text


def _extract_account_identifier(payload: object) -> str:
    """Extract a stable student/account identifier from TronClass profile payloads."""
    if not isinstance(payload, dict) or _payload_indicates_error(payload):
        return ""
    found: dict[str, list[str]] = {}

    def _collect(node: object, depth: int, generic_allowed: bool) -> None:
        if depth > 5:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                normalized = _explicit_normalize_key(str(key))
                if normalized in _ACCOUNT_ID_KEYS and not isinstance(
                    value, (dict, list, tuple, set)
                ):
                    generic_allowed_value = (
                        normalized not in _ACCOUNT_GENERIC_ID_KEYS or generic_allowed
                    )
                    text = _clean_account_identifier(value) if generic_allowed_value else ""
                    if text:
                        found.setdefault(normalized, []).append(text)
                if normalized in _PROFILE_CONTAINER_KEYS and isinstance(
                    value, (dict, list)
                ):
                    _collect(
                        value,
                        depth + 1,
                        normalized in _ACCOUNT_GENERIC_ID_CONTAINERS,
                    )
        elif isinstance(node, list):
            for item in node[:100]:
                if isinstance(item, (dict, list)):
                    _collect(item, depth + 1, generic_allowed)

    _collect(payload, 0, False)
    for candidate in _ACCOUNT_ID_KEYS:
        for value in found.get(candidate, []):
            if len(value) <= 128 and not any(ch.isspace() for ch in value):
                return value
    return ""


def _error_field_is_populated(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {
            "",
            "0",
            "false",
            "no",
            "none",
            "null",
            "undefined",
        }:
            return False
        has_error, has_negated = _status_error_match_state(value)
        return has_error or not has_negated
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return bool(value)


def _status_code_indicates_error(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False
        normalized = " ".join(text.lower().split())
        if normalized in _SUCCESS_STATUS_VALUES:
            return False
        if normalized in _ERROR_STATUS_VALUES:
            return True
        number = _parse_ascii_signed_int(text)
        if number is not None:
            return not (200 <= number <= 299)
        status_line = _split_http_status_reason(text)
        if status_line is not None:
            number, reason = status_line
            if not (200 <= number <= 299):
                return True
            return _status_text_indicates_error(reason)
        has_error, has_negated = _status_error_match_state(text)
        # Unknown non-empty status labels are treated conservatively as errors;
        # only explicit success or negated-error phrases are accepted.
        return has_error or not has_negated
    if isinstance(value, (int, float)):
        return not (200 <= value <= 299)
    return True


def _status_text_indicates_error(value: str) -> bool:
    text = value.strip()
    if not text:
        return False
    normalized = " ".join(text.lower().split())
    if normalized in _SUCCESS_STATUS_VALUES:
        return False
    if normalized in _ERROR_STATUS_VALUES:
        return True
    number = _parse_ascii_signed_int(text)
    if number is not None:
        return _numeric_status_indicates_error(number)
    status_line = _split_http_status_reason(text)
    if status_line is not None:
        number, reason = status_line
        if _numeric_status_indicates_error(number):
            return True
        return _status_text_indicates_error(reason)
    has_error, _has_negated = _status_error_match_state(text)
    return has_error


def _numeric_status_indicates_error(value: int | float) -> bool:
    # 0 and 1 are common success sentinels in envelope APIs; 2xx is success.
    if value in (0, 1):
        return False
    return value < 0 or value >= 300


def _envelope_denies_session(payload: dict[str, Any], depth: int = 0) -> bool:
    """Identify explicit login rejection in an error envelope, never in profile or course rows."""
    if depth > 5:
        return False
    for field, value in payload.items():
        key = _explicit_normalize_key(field)
        if key in {"data", "error", "errors", "response", "payload", "body", "result"}:
            children = value[:50] if key == "errors" and isinstance(value, list) else [value]
            for item in children:
                if isinstance(item, dict) and _envelope_denies_session(item, depth + 1):
                    return True
                if key == "errors" and isinstance(item, str) and item.strip().casefold() == "invalid session":
                    return True
        if not isinstance(value, (str, int, float)):
            continue
        text = str(value).strip().casefold()
        if key in {"authenticated", "isauthenticated"} and text in {"false", "0", "no"}:
            return True
        if key in _STATUS_CODE_KEYS or key in {"code", "status", "error", "errorcode", "errcode"}:
            if text in {"not_authenticated", "unauthorized", "session expired"}:
                return True
            if text and text.split(maxsplit=1)[0] == "401":
                return True
    return False


def _payload_indicates_error(
    payload: dict[str, Any],
    depth: int = 0,
    *,
    identity_context: bool = False,
) -> bool:
    if depth > 5 or not isinstance(payload, dict):
        return False
    normalized = {
        _explicit_normalize_key(str(key)): value for key, value in payload.items()
    }
    for key in _ERROR_FLAG_KEYS:
        if key in normalized and _error_field_is_populated(normalized[key]):
            return True
    for key in _STATUS_CODE_KEYS:
        if key in normalized and _status_code_indicates_error(normalized[key]):
            return True
    for key in ("success", "ok", "authenticated", "isauthenticated"):
        if key not in normalized:
            continue
        value = normalized[key]
        if value is False:
            return True
        if isinstance(value, str) and value.strip().lower() in {"false", "0", "no"}:
            return True
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value == 0:
            return True
    if "status" in normalized:
        value = normalized["status"]
        if isinstance(value, bool):
            if value is False:
                return True
        elif (
            isinstance(value, (int, float)) and _numeric_status_indicates_error(value)
        ) or (isinstance(value, str) and _status_text_indicates_error(value)):
            return True
    if "code" in normalized:
        value = normalized["code"]
        if not identity_context:
            if isinstance(value, bool):
                if value is True:
                    return True
            elif isinstance(value, (int, float)) and value != 0 and not (200 <= value <= 299):
                return True
        if isinstance(value, str):
            text = value.strip()
            if text:
                number = _parse_ascii_signed_int(text)
                if number is not None:
                    if not identity_context and number != 0 and not (200 <= number <= 299):
                        return True
                else:
                    status_line = _split_http_status_reason(text)
                    if status_line is not None:
                        number, reason = status_line
                        if (
                            not identity_context
                            and number != 0
                            and not (200 <= number <= 299)
                        ):
                            return True
                        if _status_text_indicates_error(reason):
                            return True
                    elif _status_text_indicates_error(text):
                        return True
    for key in _USER_PROFILE_WRAPPER_KEYS | {
        "response",
        "payload",
        "body",
    }:
        value = normalized.get(key)
        child_identity_context = identity_context or key in _ACCOUNT_GENERIC_ID_CONTAINERS
        if isinstance(value, dict) and _payload_indicates_error(
            value, depth + 1, identity_context=child_identity_context
        ):
            return True
        if isinstance(value, list):
            for item in value[:50]:
                if isinstance(item, dict) and _payload_indicates_error(
                    item, depth + 1, identity_context=child_identity_context
                ):
                    return True
    return False


def _has_meaningful_profile_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        text = value.strip()
        return bool(text) and text.lower() not in {"none", "null", "undefined"}
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return True


def _looks_like_user_profile(payload: dict[str, Any], depth: int = 0) -> bool:
    if depth > 4 or not payload or _payload_indicates_error(payload):
        return False
    if _extract_account_identifier(payload):
        return True
    normalized = {
        _explicit_normalize_key(str(key)): value for key, value in payload.items()
    }
    for key in _USER_PROFILE_EVIDENCE_KEYS:
        if key in normalized and _has_meaningful_profile_value(normalized[key]):
            return True
    for key in _USER_PROFILE_WRAPPER_KEYS:
        if key not in normalized:
            continue
        value = normalized[key]
        if isinstance(value, dict) and _looks_like_user_profile(value, depth + 1):
            return True
        if isinstance(value, list) and any(
            isinstance(item, dict) and _looks_like_user_profile(item, depth + 1)
            for item in value[:20]
        ):
            return True
    return False


def _looks_like_semester_payload(payload: dict[str, Any]) -> bool:
    normalized = {
        _explicit_normalize_key(str(key)): value for key, value in payload.items()
    }
    return isinstance(normalized.get("semesters"), list)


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
    stored: dict[tuple[str, str, str], StoredCookie] = {}
    now = time.time()
    cookie: Cookie
    for cookie in client.cookies.jar:
        raw_domain = str(cookie.domain or "").strip()
        host = raw_domain.lstrip(".").lower()
        if host not in ALLOWED_AUTH_HOSTS:
            continue
        if not cookie.name or not cookie.value:
            continue
        if not is_valid_ascii_cookie(cookie.name, cookie.value):
            continue
        expires = int(cookie.expires) if cookie.expires is not None else None
        if expires is not None and expires <= now:
            continue
        path = cookie.path or "/"
        domain = f".{host}" if raw_domain.startswith(".") and host else (host or TRONCLASS_HOST)
        key = (cookie.name, host or TRONCLASS_HOST, path)
        # Defensive last-write-wins for duplicate host/domain buckets in a raw jar;
        # KeycloakCasAuth installs a scope-reconciling jar before any request.
        stored[key] = StoredCookie(
            name=cookie.name,
            value=cookie.value,
            domain=domain,
            path=path,
            expires=expires,
        )
    return list(stored.values())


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
    if _CONTROL_CHAR_RE.search(raw_header.strip(" \r\n")):
        raise AppError(
            "invalid_cookie",
            "Cookie 內容包含非法的控制字元（如 CR/LF 或 Tab）。",
        )
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
        if not text:
            raise AppError("invalid_cookie", "未提供任何 Cookie 內容。")

    cookies: list[StoredCookie] = []
    seen: set[str] = set()
    for part in text.split(";"):
        piece = part.strip()
        if not piece:
            continue
        if "=" not in piece:
            raise AppError("invalid_cookie", "Cookie 片段缺少 `name=value` 格式。")
        name, value = piece.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not is_valid_cookie_name(name):
            raise AppError("invalid_cookie", "Cookie 名稱含有非法字元。")
        if not is_valid_cookie_value(value):
            raise AppError("invalid_cookie", "Cookie 數值包含非 ASCII 或控制字元。")
        if not value or name in seen:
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
        client = httpx.Client(**kwargs)
        install_scoped_cookie_jar(client)
        return client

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
        fallback_payload: dict[str, Any] | None = None
        for path in ("/api/user", "/api/users/me", "/api/my-semesters"):
            try:
                resp = client.get(f"{self.base_url}{path}", headers={"Accept": "application/json"})
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"驗證會話失敗：{type(exc).__name__}") from exc

            if resp.status_code == 200:
                try:
                    payload = resp.json()
                except ValueError:
                    continue
                if isinstance(payload, dict):
                    if _payload_indicates_error(payload):
                        continue
                    if path == "/api/my-semesters":
                        if not _looks_like_semester_payload(payload):
                            continue
                    elif not _looks_like_user_profile(payload):
                        continue
                    if _extract_account_identifier(payload):
                        return payload
                    if fallback_payload is None:
                        fallback_payload = payload
        if fallback_payload is not None:
            return fallback_payload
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

            raw_account = _extract_account_identifier(profile) or clean_user
            account_hint = mask_account(raw_account)
            lineage_id = new_login_lineage_id()
            return SessionRecord(
                cookies=cookies,
                auth_method="keycloak_cas",
                account_hint=account_hint,
                account_key=account_key_from_identifier(raw_account),
                base_url=self.base_url,
                login_lineage_id=lineage_id,
                tronclass_lineage_id=lineage_id,
            )

    def import_cookie_header(self, cookie_header: str, *, verify: bool = True) -> SessionRecord:
        cookies = parse_cookie_header(cookie_header)
        jar = build_cookie_jar(cookies, allowed_hosts=ALLOWED_AUTH_HOSTS)

        account_hint = ""
        raw_account = ""
        if verify:
            with self._make_client(cookies=jar) as client:
                profile = self._verify_session(client)
                raw_account = _extract_account_identifier(profile)
                account_hint = mask_account(raw_account)
                extracted = _extract_cookies_from_client(client)
                if not extracted:
                    # Verification-time Set-Cookie deletions/expiry left no usable
                    # cookie; never resurrect the pre-verification header cookies.
                    raise AppError(
                        "auth_no_cookies",
                        "登入完成但未取得可用的 TronClass 會話 Cookie。",
                    )
                cookies = extracted

        lineage_id = new_login_lineage_id()
        return SessionRecord(
            cookies=cookies,
            auth_method="cookie_import",
            account_hint=account_hint,
            account_key=account_key_from_identifier(raw_account),
            base_url=self.base_url,
            login_lineage_id=lineage_id,
            tronclass_lineage_id=lineage_id,
        )
