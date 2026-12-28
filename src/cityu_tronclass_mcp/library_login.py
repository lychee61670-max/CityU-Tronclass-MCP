"""Local interactive browser login for the CityU Library Primo VE account."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import Protocol
from urllib.parse import urlparse

import httpx

from .browser_login import (
    _cdp_call,
    _cdp_close_browser,
    _cdp_get_cookies,
    _cleanup_temp_dir,
    _cross_process_lock,
    _get_cdp_browser_ws,
    _is_allowed_cdp_tab_url,
    _list_cdp_pages,
    _pick_free_port,
    _prepare_browser_profile,
    _terminate_browser_tree,
    filter_allowed_cdp_cookies,
    find_system_browser,
)
from .config import (
    ALLOWED_SESSION_COOKIE_HOSTS,
    BASE_URL,
    LIBRARY_CAS_HOST,
    PRIMO_HOST,
    PRIMO_VID,
    AppPaths,
    build_ssl_context,
    resolve_paths,
)
from .errors import AppError
from .http_client import (
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    request_get_with_retry,
)
from .library_account import (
    _is_ascii_digits,
    _primo_errors_present,
    _primo_headers,
    _primo_text_is_negated_error_form,
    _primo_text_matches_status_tokens,
    _safe_url_host,
)
from .vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
    new_login_lineage_id,
)

PRIMO_ACCOUNT_URL = (
    f"https://{PRIMO_HOST}/discovery/account?vid={PRIMO_VID}&lang=zh_TW"
)
PRIMO_PERSONAL_SETTINGS_URL = (
    f"https://{PRIMO_HOST}/primaws/rest/priv/myaccount/personal_settings"
)
LIBRARY_COOKIE_HOSTS = frozenset({PRIMO_HOST, LIBRARY_CAS_HOST})
PERSISTED_LIBRARY_HOSTS = frozenset({PRIMO_HOST})
LIBRARY_VERIFY_RETRY_SECONDS = 5.0
_PRIMO_IDENTITY_KEYS = (
    "studentno",
    "studentid",
    "studentnumber",
    "studentcode",
    "userno",
    "username",
    "usercode",
    "loginname",
    "loginid",
    "login",
    "patronid",
    "patroncode",
    "patronno",
    "patron",
    "readerid",
    "readerno",
    "readercode",
    "reader",
    "borrowerid",
    "borrowerno",
    "borrower",
    "cardno",
    "cardnumber",
    "barcode",
    "preferredusername",
    "upn",
    "nameid",
    "userid",
    "identifier",
    "account",
    "accountid",
    "accountno",
    "id",
    "sub",
    # Generic "code" is commonly a shared institution/region code (e.g. "853"),
    # so it must only be used as a last-resort fallback when no real account id exists.
    "code",
)
_PRIMO_GENERIC_IDENTITY_KEYS = frozenset({"code", "id"})
_PRIMO_GENERIC_IDENTITY_CONTAINERS = frozenset(
    {
        "user",
        "users",
        "profile",
        "profiles",
        "patron",
        "patrons",
        "patroninfo",
        "student",
        "students",
        "studentinfo",
        "reader",
        "readers",
        "borrower",
        "borrowers",
        "account",
        "accounts",
        "personalsettings",
        "personalinfo",
        "userinfo",
        "identity",
        "member",
        "members",
        "customer",
        "customers",
    }
)
_PLACEHOLDER_IDENTIFIERS = frozenset({"none", "null", "undefined"})
_PRIMO_ERROR_STATUS_VALUES = frozenset(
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
        "false",
        "no",
    }
)
_PRIMO_SUCCESS_STATUS_VALUES = frozenset(
    {"ok", "success", "succeeded", "true", "active", "authenticated", "0", "1", "200"}
)
_PRIMO_ERROR_STATUS_TOKENS = (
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
)
_PRIMO_PAYLOAD_WRAPPER_KEYS = (
    "data",
    "result",
    "response",
    "payload",
    "body",
    "user",
    "users",
    "profile",
    "profiles",
    "account",
    "accounts",
    "patron",
    "patrons",
    "patroninfo",
    "student",
    "students",
    "studentinfo",
    "reader",
    "readers",
    "borrower",
    "borrowers",
    "personalsettings",
    "personalinfo",
    "userinfo",
    "identity",
    "member",
    "members",
    "customer",
    "customers",
)
_PRIMO_IDENTITY_CACHE: dict[bytes, str] = {}
_PRIMO_IDENTITY_LOCK = threading.Lock()


def _normalized_identity_key(key: str) -> str:
    return "".join(ch for ch in str(key).strip().lower() if ch.isalnum())


def _clean_primitive_identity(value: object) -> str:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return ""
    text = str(value).strip()
    if not text or text.lower() in _PLACEHOLDER_IDENTIFIERS:
        return ""
    return text


def _looks_like_student_identifier(value: str) -> bool:
    return any(ch.isalpha() for ch in value) and any(ch.isdigit() for ch in value)


def _primo_status_text_indicates_error(value: str) -> bool:
    text = value.strip().lower()
    if not text or text in _PRIMO_SUCCESS_STATUS_VALUES:
        return False
    if text in _PRIMO_ERROR_STATUS_VALUES:
        return True
    if _is_ascii_digits(text):
        number = int(text)
        return number != 0 and not (200 <= number <= 299)
    return _primo_text_matches_status_tokens(value, _PRIMO_ERROR_STATUS_TOKENS)


def _primo_http_status_text_indicates_error(value: str) -> bool:
    """Parse HTTP statusCode strings, allowing ``2xx <reason>`` values such as ``200 OK``."""
    normalized = " ".join(value.strip().casefold().split())
    if not normalized:
        return False
    if _is_ascii_digits(normalized):
        return not (200 <= int(normalized) <= 299)
    status_parts = normalized.split(" ", 1)
    if len(status_parts[0]) == 3 and _is_ascii_digits(status_parts[0]):
        code = int(status_parts[0])
        reason = status_parts[1] if len(status_parts) > 1 else ""
        if 200 <= code <= 299:
            return bool(reason) and _primo_text_matches_status_tokens(
                reason, _PRIMO_ERROR_STATUS_TOKENS
            )
        return True
    if _primo_status_text_indicates_error(value):
        return True
    return not (
        normalized in {"ok", "success"}
        or _primo_text_is_negated_error_form(value, _PRIMO_ERROR_STATUS_TOKENS)
    )


def _primo_numeric_status_indicates_error(value: int | float) -> bool:
    # 0 and 1 are common success sentinels in envelope APIs; 2xx is also success.
    if value in (0, 1):
        return False
    return not (200 <= value <= 299)


def _primo_status_value_indicates_error(value: object) -> bool:
    # Handle bool explicitly before numeric checks: False must fail and True
    # must not be mistaken for a numeric failure status.
    if isinstance(value, bool):
        return value is False
    if isinstance(value, (int, float)):
        return _primo_numeric_status_indicates_error(value)
    if isinstance(value, str):
        return _primo_status_text_indicates_error(value)
    return False


def _primo_status_value_is_explicit_success(value: object) -> bool:
    if isinstance(value, bool):
        return value is True
    if isinstance(value, (int, float)):
        return not _primo_numeric_status_indicates_error(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if not text:
            return False
        if text in _PRIMO_SUCCESS_STATUS_VALUES:
            return True
        if _is_ascii_digits(text):
            number = int(text)
            return number in (0, 1) or (200 <= number <= 299)
    return False


def _primo_node_has_username_identity(normalized: dict[str, object]) -> bool:
    for key in ("username", "preferredusername"):
        if key in normalized and _clean_primitive_identity(normalized[key]):
            return True
    return False


def _primo_payload_indicates_error(
    payload: object,
    depth: int = 0,
    *,
    identity_context: bool = False,
    success_context: bool = False,
) -> bool:
    if depth > 5 or not isinstance(payload, dict):
        return False
    normalized = {
        _normalized_identity_key(str(key)): value for key, value in payload.items()
    }
    explicit_success = False
    for key in ("error", "errors", "errorcode", "errcode", "errormessage", "errormsg"):
        if key in normalized and _primo_errors_present(normalized[key]):
            return True
    for key in ("ok", "success"):
        if key not in normalized:
            continue
        value = normalized[key]
        if value is False:
            return True
        if isinstance(value, str):
            text = value.strip().lower()
            if text in {"false", "0", "no"}:
                return True
            if text in {"true", "1", "yes", "y"}:
                explicit_success = True
        elif isinstance(value, (int, float)):
            if value == 0:
                return True
            explicit_success = True
    if "status" in normalized:
        status = normalized["status"]
        if _primo_status_value_indicates_error(status):
            return True
        if _primo_status_value_is_explicit_success(status):
            explicit_success = True
    for key in ("statuscode", "httpstatus", "httpcode"):
        if key not in normalized:
            continue
        value = normalized[key]
        if value is None or value is False:
            continue
        if isinstance(value, bool):
            return True
        if isinstance(value, (int, float)):
            if not (200 <= value <= 299):
                return True
            continue
        if isinstance(value, str):
            text = value.strip()
            if not text:
                continue
            if _primo_http_status_text_indicates_error(text):
                return True
    code = normalized.get("code")
    if code is not None and code is not False:
        code_error_context = not identity_context and (
            depth == 0
            or (
                not (success_context or explicit_success)
                and not _primo_node_has_username_identity(normalized)
            )
        )
        if isinstance(code, bool):
            if code and code_error_context:
                return True
        elif isinstance(code, (int, float)):
            if code_error_context and code != 0 and not (200 <= code <= 299):
                return True
        elif isinstance(code, str):
            text = code.strip()
            if text:
                if _is_ascii_digits(text):
                    if code_error_context:
                        number = int(text)
                        if number != 0 and not (200 <= number <= 299):
                            return True
                elif _primo_status_text_indicates_error(text):
                    return True
    for key in _PRIMO_PAYLOAD_WRAPPER_KEYS:
        value = normalized.get(key)
        child_identity_context = identity_context or key in _PRIMO_GENERIC_IDENTITY_CONTAINERS
        child_success_context = success_context or explicit_success
        if isinstance(value, dict) and _primo_payload_indicates_error(
            value,
            depth + 1,
            identity_context=child_identity_context,
            success_context=child_success_context,
        ):
            return True
        if isinstance(value, list):
            for item in value[:50]:
                if isinstance(item, dict) and _primo_payload_indicates_error(
                    item,
                    depth + 1,
                    identity_context=child_identity_context,
                    success_context=child_success_context,
                ):
                    return True
    return False


def _extract_primo_reader_id(payload: object) -> str:
    """Extract a Primo VE reader/patron identifier from nested API payloads conservatively."""
    if _primo_payload_indicates_error(payload):
        return ""
    found: dict[str, list[str]] = {}

    def _collect(node: object, depth: int, generic_allowed: bool) -> None:
        if depth > 5:
            return
        if isinstance(node, dict):
            for key, value in node.items():
                normalized = _normalized_identity_key(str(key))
                if normalized in _PRIMO_IDENTITY_KEYS and not isinstance(
                    value, (dict, list, tuple, set)
                ):
                    generic_allowed_value = (
                        normalized not in _PRIMO_GENERIC_IDENTITY_KEYS or generic_allowed
                    )
                    text = _clean_primitive_identity(value) if generic_allowed_value else ""
                    if text:
                        found.setdefault(normalized, []).append(text)
                child_generic_allowed = normalized in _PRIMO_GENERIC_IDENTITY_CONTAINERS
                if isinstance(value, (dict, list)):
                    _collect(value, depth + 1, child_generic_allowed)
        elif isinstance(node, list):
            for item in node[:100]:
                if isinstance(item, (dict, list)):
                    _collect(item, depth + 1, generic_allowed)

    _collect(payload, 0, False)
    for candidate in _PRIMO_IDENTITY_KEYS:
        valid_values = [
            value
            for value in found.get(candidate, [])
            if len(value) <= 128 and not any(ch.isspace() for ch in value)
        ]
        if not valid_values:
            continue
        # Identity key priority is authoritative; only within the first
        # populated key do we prefer a letter+digit student-like value over an
        # internal numeric id. This stops a lower-priority generic field (or a
        # nested language/institution code) from pre-empting a real patron id.
        for value in valid_values:
            if _looks_like_student_identifier(value):
                return value
        return valid_values[0]
    return ""


def _extract_reader_id_from_jwt_cookies(cookies: list[StoredCookie]) -> str:
    """Best-effort identity hint from JWT-shaped Primo cookies when settings API is unavailable."""
    return _reader_id_from_tokens([cookie.value for cookie in cookies])


def _reader_id_from_tokens(tokens: list[str]) -> str:
    for raw in tokens:
        raw = raw.strip()
        parts = raw.split(".")
        if len(parts) != 3 or not parts[1]:
            continue
        payload_part = parts[1]
        padding = "=" * (-len(payload_part) % 4)
        try:
            decoded = base64.urlsafe_b64decode(payload_part + padding)
            payload = json.loads(decoded.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, TypeError):
            continue
        if isinstance(payload, dict):
            reader_id = _extract_primo_reader_id(payload)
            if reader_id:
                return reader_id
    return ""


def _primo_session_fingerprint(cookies: list[StoredCookie], access_token: str) -> bytes:
    """Bind the identity cache to both credentials without retaining their raw values."""
    values = sorted(
        ((c.domain or "").lstrip(".").lower(), c.name, c.value, c.path or "/")
        for c in cookies
    )
    return hashlib.sha256(json.dumps([values, access_token]).encode("utf-8")).digest()


def _remember_primo_identity(cookies: list[StoredCookie], reader_id: str, *, access_token: str = "") -> None:
    key = account_key_from_identifier(reader_id) if reader_id else ""
    fingerprint = _primo_session_fingerprint(cookies, access_token)
    with _PRIMO_IDENTITY_LOCK:
        if len(_PRIMO_IDENTITY_CACHE) > 64:
            _PRIMO_IDENTITY_CACHE.clear()
        _PRIMO_IDENTITY_CACHE[fingerprint] = key


def _cached_primo_identity(cookies: list[StoredCookie], *, access_token: str = "") -> str:
    fingerprint = _primo_session_fingerprint(cookies, access_token)
    with _PRIMO_IDENTITY_LOCK:
        return _PRIMO_IDENTITY_CACHE.get(fingerprint, "")


def _fetch_primo_reader_id(
    client: httpx.Client,
    *,
    rate_limiter: object | None = None,
    circuit_breaker: object | None = None,
) -> str:
    """Read the Primo VE personal settings endpoint; failures conservatively yield ``""``."""
    try:
        resp = request_get_with_retry(
            client,
            PRIMO_PERSONAL_SETTINGS_URL,
            params={"vid": PRIMO_VID, "lang": "zh_TW"},
            rate_limiter=rate_limiter,  # type: ignore[arg-type]
            circuit_breaker=circuit_breaker,  # type: ignore[arg-type]
            record_403=False,
            max_retries=0,
        )
    except (httpx.HTTPError, AppError):
        return ""
    if resp.status_code != 200:
        return ""
    try:
        payload = resp.json()
    except (ValueError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict) or _primo_payload_indicates_error(payload):
        return ""
    return _extract_primo_reader_id(payload)


def merge_library_cookies(
    existing: SessionRecord | None,
    new_cookies: list[StoredCookie],
    *,
    library_account_key: str = "",
    library_access_token: str = "",
) -> SessionRecord:
    """Merge newly captured Primo VE cookies into the existing encrypted session record."""
    normalized_library_key = (library_account_key or "").strip()
    merged: dict[tuple[str, str, str], StoredCookie] = {}
    if existing is not None:
        for cookie in existing.cookies:
            raw_domain = str(cookie.domain or "").strip()
            domain_scoped = raw_domain.startswith(".")
            domain = raw_domain.lstrip(".").lower()
            # Remove every old Primo/CAS cookie before adding the new login set.
            if domain in LIBRARY_COOKIE_HOSTS:
                continue
            key = (cookie.name, domain, cookie.path or "/")
            stored_domain = f".{domain}" if domain_scoped and domain else (domain or cookie.domain)
            merged[key] = cookie.model_copy(update={"domain": stored_domain})
    for cookie in new_cookies:
        if not cookie.name or not cookie.value:
            continue
        raw_domain = str(cookie.domain or "").strip()
        domain_scoped = raw_domain.startswith(".")
        domain = raw_domain.lstrip(".").lower()
        if domain not in PERSISTED_LIBRARY_HOSTS:
            continue
        key = (cookie.name, domain, cookie.path or "/")
        stored_domain = f".{domain}" if domain_scoped else domain
        merged[key] = cookie.model_copy(update={"domain": stored_domain})

    if existing is None:
        return SessionRecord(
            cookies=list(merged.values()),
            auth_method="browser_sso",
            account_hint="",
            base_url=BASE_URL,
            library_account_key=normalized_library_key,
            library_access_token=library_access_token,
            login_lineage_id=new_login_lineage_id(),
        )
    existing_account_key = (existing.account_key or "").strip()
    has_non_library_cookies = any(
        (cookie.domain or "").lstrip(".").lower() not in LIBRARY_COOKIE_HOSTS
        for cookie in existing.cookies
    )
    identity_proven = bool(
        existing_account_key
        and normalized_library_key
        and existing_account_key == normalized_library_key
    )
    if (existing_account_key or has_non_library_cookies) and not identity_proven:
        # The previous TronClass/URP account could not be proven to own the new
        # Primo cookies. Drop stale TronClass cookies instead of pinning another
        # student's library session under the old account key.
        library_only_cookies = [
            cookie
            for cookie in merged.values()
            if (cookie.domain or "").lstrip(".").lower() in PERSISTED_LIBRARY_HOSTS
        ]
        return existing.model_copy(
            update={
                "cookies": library_only_cookies,
                "account_key": "",
                "account_hint": "",
                "tronclass_lineage_id": "",
                "library_lineage_id": "",
                "urp_warning": "",
                "library_account_key": normalized_library_key,
                "library_access_token": library_access_token,
            }
        )
    return existing.model_copy(
        update={
            "cookies": list(merged.values()),
            "library_account_key": normalized_library_key,
            "library_access_token": library_access_token,
        }
    )


def _sanitize_session_cookies(record: SessionRecord) -> SessionRecord:
    now = time.time()
    deduped: dict[tuple[str, str, str], StoredCookie] = {}
    for cookie in record.cookies:
        name = str(cookie.name or "").strip()
        value = str(cookie.value or "")
        raw_domain = str(cookie.domain or "").strip()
        domain_scoped = raw_domain.startswith(".")
        domain = raw_domain.lstrip(".").lower()
        if not name or not value or domain not in ALLOWED_SESSION_COOKIE_HOSTS:
            continue
        if cookie.expires is not None and cookie.expires <= now:
            continue
        path = cookie.path or "/"
        stored_domain = f".{domain}" if domain_scoped else domain
        deduped[(name, domain, path)] = cookie.model_copy(
            update={"name": name, "domain": stored_domain, "path": path}
        )
    return record.model_copy(update={"cookies": list(deduped.values())})


def _merge_preserving_existing_library(
    existing: SessionRecord | None,
    record: SessionRecord,
) -> SessionRecord:
    incoming = _sanitize_session_cookies(record)
    if not incoming.cookies:
        raise AppError(
            "invalid_session_bundle",
            "沒有有效且未過期的 Cookie 可儲存，已保留原有會話。",
        )
    if not incoming.login_lineage_id.strip():
        incoming = incoming.model_copy(update={"login_lineage_id": new_login_lineage_id()})
    now = time.time()
    incoming_has_primo = any(
        (cookie.domain or "").lstrip(".").lower() == PRIMO_HOST
        and (cookie.expires is None or cookie.expires > now)
        for cookie in incoming.cookies
        if cookie.name and cookie.value
    )
    if incoming_has_primo:
        # Validate the incoming Primo identity before the empty-vault shortcut so a
        # first import into an empty vault enforces the same conflict rules as an
        # existing one, while a proven same-account bundle is kept intact.
        incoming_account = (incoming.account_key or "").strip()
        incoming_library_key = (incoming.library_account_key or "").strip()
        if incoming_account and incoming_library_key != incoming_account:
            # Unverified/conflicting library identity on a TronClass-bound import:
            # drop the Primo cookies rather than risk cross-account contamination.
            safe_cookies = [
                cookie
                for cookie in incoming.cookies
                if (cookie.domain or "").lstrip(".").lower() != PRIMO_HOST
            ]
            if not safe_cookies:
                raise AppError(
                    "invalid_session_bundle",
                    "會話包中的圖書館身分與 TronClass 帳號不一致，已拒絕匯入。",
                )
            return incoming.model_copy(
                update={
                    "cookies": safe_cookies,
                    "library_account_key": "",
                    "library_access_token": "",
                    "library_lineage_id": "",
                }
            )
        # A new import/login already carries newer Primo cookies; old local ones must not win.
        return incoming
    incoming = incoming.model_copy(update={"library_access_token": ""})
    if existing is None:
        return incoming
    library_cookies = [
        cookie
        for cookie in existing.cookies
        if (cookie.domain or "").lstrip(".").lower() in PERSISTED_LIBRARY_HOSTS
        and cookie.name
        and cookie.value
        and (cookie.expires is None or cookie.expires > now)
    ]
    if not library_cookies:
        return incoming.model_copy(update={"library_account_key": ""})
    existing_key = (existing.library_account_key or "").strip()
    incoming_key = (incoming.account_key or "").strip()
    # Only inherit library cookies when exact hashed account identity is proven.
    # Masked hints collide and identity-less legacy records cannot be trusted.
    same_account = bool(existing_key and incoming_key and existing_key == incoming_key)
    if not same_account:
        # Never carry another student's library session into a different account.
        return incoming.model_copy(update={"library_account_key": ""})
    merged = merge_library_cookies(
        incoming,
        library_cookies,
        library_account_key=existing_key,
        library_access_token=existing.library_access_token,
    )
    carry_updates: dict[str, object] = {}
    if not (merged.library_lineage_id or "").strip() and (existing.library_lineage_id or "").strip():
        carry_updates["library_lineage_id"] = existing.library_lineage_id
    elif not (merged.library_lineage_id or "").strip() and (existing.login_lineage_id or "").strip():
        carry_updates["library_lineage_id"] = existing.login_lineage_id
    if (
        not (merged.tronclass_lineage_id or "").strip()
        and (incoming.login_lineage_id or "").strip()
    ):
        carry_updates["tronclass_lineage_id"] = incoming.login_lineage_id
    if carry_updates:
        merged = merged.model_copy(update=carry_updates)
    return merged


def attach_existing_library_cookies(
    vault: SessionVault,
    record: SessionRecord,
) -> SessionRecord:
    """Keep previously captured Primo VE cookies when refreshing TronClass/URP login."""
    try:
        existing = vault.load()
    except Exception:
        # A damaged/old vault must not abort an otherwise successful fresh browser login,
        # but the incoming record still needs the same sanitize/conflict checks as an
        # empty vault instead of being returned raw.
        if not isinstance(record, SessionRecord):
            return record
        existing = None
    return _merge_preserving_existing_library(existing, record)


def save_preserving_library(
    vault: SessionVault,
    record: SessionRecord,
    *,
    expected_logout_epoch: str | None = None,
) -> SessionRecord:
    """Atomically preserve existing Primo VE cookies while saving a refreshed session."""
    if hasattr(vault, "merge_and_save"):
        if expected_logout_epoch is not None:
            return vault.merge_and_save(
                lambda existing: _merge_preserving_existing_library(existing, record),
                expected_logout_epoch=expected_logout_epoch,
            )
        return vault.merge_and_save(lambda existing: _merge_preserving_existing_library(existing, record))
    merged = attach_existing_library_cookies(vault, record)
    vault.save(merged)
    return merged


def _is_allowed_library_tab(url: str) -> bool:
    try:
        return _is_allowed_cdp_tab_url(url)
    except ValueError:
        return False


def _primo_page_token(page_ws: str) -> str:
    """Read only the Primo application's session token, with an in-page origin check."""
    expression = (
        f"location.origin === 'https://{PRIMO_HOST}' && location.pathname.startsWith('/discovery/')"
        " ? sessionStorage.getItem('primoExploreJwt') : null"
    )
    try:
        reply = _cdp_call(page_ws, "Runtime.evaluate", {"expression": expression, "returnByValue": True})
        encoded = reply["result"]["result"].get("value")
        if not isinstance(encoded, str):
            return ""
        token = json.loads(encoded)
        if not isinstance(token, str):
            return ""
        _primo_headers(token)
        return token
    except (AppError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def _verify_primo_cookies(cookies: list[StoredCookie], *, access_token: str = "") -> bool:
    """Confirm the captured Primo cookies access the private account, not an anonymous session."""
    now = time.time()
    primo_cookies = [
        c
        for c in cookies
        if c.domain.lstrip(".").lower() == PRIMO_HOST
        and c.name
        and c.value
        and (c.expires is None or c.expires > now)
    ]
    if not primo_cookies:
        return False
    jar = httpx.Cookies()
    for c in primo_cookies:
        jar.set(c.name, c.value, domain=c.domain.lstrip("."), path=c.path or "/")
    url = f"https://{PRIMO_HOST}/primaws/rest/priv/myaccount/counters"
    rate_limiter = get_shared_rate_limiter(PRIMO_HOST, rpm=30)
    circuit_breaker = get_shared_circuit_breaker(PRIMO_HOST)
    try:
        with httpx.Client(
            cookies=jar,
            headers=_primo_headers(access_token),
            timeout=10.0,
            follow_redirects=False,
            verify=build_ssl_context(),
            trust_env=False,
        ) as client:
            resp = request_get_with_retry(
                client,
                url,
                params={"vid": PRIMO_VID, "lang": "zh_TW"},
                rate_limiter=rate_limiter,
                circuit_breaker=circuit_breaker,
                record_403=False,
                max_retries=0,
            )
            if resp.status_code != 200:
                return False
            try:
                payload = resp.json()
            except (ValueError, json.JSONDecodeError):
                return False
            if not isinstance(payload, dict):
                return False
            normalized_payload = {
                _normalized_identity_key(str(key)): value
                for key, value in payload.items()
            }
            if _primo_payload_indicates_error(payload):
                return False
            if _primo_status_value_indicates_error(normalized_payload.get("status")):
                return False
            ok_value = normalized_payload.get("ok")
            if ok_value is False or (
                isinstance(ok_value, str) and ok_value.strip().lower() in {"false", "0", "no"}
            ):
                return False
            errors_value = normalized_payload.get("errors")
            if _primo_errors_present(errors_value):
                return False
            data_value = normalized_payload.get("data")
            if not isinstance(data_value, dict) and not _primo_like_truthy(ok_value):
                return False
            reader_id = _fetch_primo_reader_id(
                client,
                rate_limiter=rate_limiter,
                circuit_breaker=circuit_breaker,
            )
            if not reader_id:
                reader_id = (
                    _reader_id_from_tokens([access_token])
                    if access_token else _extract_reader_id_from_jwt_cookies(primo_cookies)
                )
            _remember_primo_identity(cookies, reader_id, access_token=access_token)
            return True
    except (httpx.HTTPError, AppError):
        return False


def _primo_like_truthy(value: object) -> bool:
    if value is None or isinstance(value, (dict, list)):
        return False
    return value is True or str(value).strip().lower() in {"y", "yes", "true", "1"}


def _select_library_page_ws(pages: list[dict[str, object]]) -> tuple[str, bool]:
    """Return `(best_page_ws, on_primo_page)` across open CDP page targets."""
    primo_account_ws = ""
    primo_any_ws = ""
    fallback_ws = ""
    on_primo_page = False
    for page in pages:
        url = str(page.get("url") or "")
        ws_url = str(page.get("webSocketDebuggerUrl") or "")
        try:
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower()
            path = parsed.path or ""
        except ValueError:
            continue
        if host == PRIMO_HOST:
            on_primo_page = True
            if ws_url and path.startswith("/discovery/account") and not primo_account_ws:
                primo_account_ws = ws_url
            elif ws_url and not primo_any_ws:
                primo_any_ws = ws_url
        elif ws_url and not fallback_ws:
            fallback_ws = ws_url
    return primo_account_ws or primo_any_ws or fallback_ws, on_primo_page


class LibraryLoginCommit(Protocol):
    """Commit a verified library login merger under the caller's locking rules."""

    def __call__(
        self,
        merger: Callable[[SessionRecord | None], SessionRecord],
        *,
        expected_logout_epoch: str,
    ) -> SessionRecord: ...


def login_library_via_browser(
    *,
    timeout_seconds: int = 240,
    browser_path: str = "",
    ephemeral: bool | None = None,
    paths: AppPaths | None = None,
    vault: SessionVault | None = None,
    commit: LibraryLoginCommit | None = None,
) -> SessionRecord:
    """Open a local browser for interactive Primo VE login and store encrypted cookies.

    ``commit`` runs after the browser and its profile lock have been released. It
    must atomically persist the merger with ``expected_logout_epoch`` enforced.
    When omitted, the session vault's ``merge_and_save`` is used directly.
    """
    resolved_paths = paths or (vault.paths if vault is not None else resolve_paths())
    session_vault = vault or SessionVault(resolved_paths)
    login_epoch = session_vault.logout_epoch()
    browser = find_system_browser(browser_path)
    port = _pick_free_port()
    profile_dir, cleanup_profile = _prepare_browser_profile(
        ephemeral=ephemeral,
        paths=resolved_paths,
    )
    proc: subprocess.Popen[bytes] | None = None
    latest_page_ws = ""
    verified_cookies: list[StoredCookie] = []
    verified_library_key = ""
    verified_token = ""
    lock_context = (
        contextlib.nullcontext()
        if cleanup_profile
        else _cross_process_lock(profile_dir.parent / ".browser-profile.lock")
    )

    with lock_context:
        try:
            cmd = [
                str(browser),
                f"--remote-debugging-port={port}",
                f"--user-data-dir={profile_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-session-crashed-bubble",
                "--disable-restore-session-state",
                "--new-window",
                PRIMO_ACCOUNT_URL,
            ]
            popen_kwargs: dict[str, object] = {
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform != "win32":
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **popen_kwargs)  # type: ignore[arg-type]

            deadline = time.monotonic() + max(30, timeout_seconds)
            last_primo_cookies: list[StoredCookie] = []
            last_attempt_fp: tuple[tuple[str, str, str], ...] | None = None
            last_attempt_at = 0.0
            last_token = ""
            verified = False

            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise AppError("browser_closed", "瀏覽器在完成圖書館登入前已關閉。")
                try:
                    pages = _list_cdp_pages(port)
                except Exception:
                    pages = []
                for page in pages:
                    page_url = str(page.get("url") or "")
                    if not _is_allowed_library_tab(page_url):
                        host = _safe_url_host(page_url) or page_url
                        raise AppError(
                            "unexpected_browser_target",
                            f"偵測到登入瀏覽器開啟非預期頁面（{host}），為保護會話已中止。",
                        )

                page_ws, on_primo_page = _select_library_page_ws(pages)
                if page_ws:
                    latest_page_ws = page_ws
                browser_ws = _get_cdp_browser_ws(port)

                raw_cookies: list[dict[str, object]] = []
                for ws_candidate in (browser_ws, latest_page_ws):
                    if not ws_candidate:
                        continue
                    try:
                        fetched = _cdp_get_cookies(ws_candidate)
                        if fetched:
                            raw_cookies = fetched
                            break
                    except Exception:
                        continue

                candidate_cookies = filter_allowed_cdp_cookies(
                    raw_cookies,
                    allowed_hosts=PERSISTED_LIBRARY_HOSTS,
                )
                if candidate_cookies:
                    last_primo_cookies = candidate_cookies

                cookie_fp = tuple(
                    sorted((c.name, c.value, c.path) for c in candidate_cookies)
                )
                if candidate_cookies and on_primo_page:
                    token = _primo_page_token(page_ws) if page_ws else ""
                    now_mono = time.monotonic()
                    retry_ready = (
                        token != last_token
                        or cookie_fp != last_attempt_fp
                        or (now_mono - last_attempt_at) >= LIBRARY_VERIFY_RETRY_SECONDS
                    )
                    if retry_ready:
                        last_attempt_fp = cookie_fp
                        last_attempt_at = now_mono
                        last_token = token
                        auth = {"access_token": token} if token else {}
                        if _verify_primo_cookies(candidate_cookies, **auth):
                            verified_token = token
                            verified_cookies = candidate_cookies
                            verified_library_key = _cached_primo_identity(candidate_cookies, **auth)
                            verified = True
                            break
                time.sleep(1.0)

            if not verified:
                if last_primo_cookies:
                    raise AppError(
                        "library_login_timeout",
                        "已取得 Primo Cookie，但尚未完成登入或會話驗證。",
                        hint="請在瀏覽器完成 CityU 登入後重試 `login-library`。",
                    )
                raise AppError(
                    "login_timeout",
                    "等候圖書館 Primo VE 登入或會話驗證逾時，請重試。",
                    hint="請在開啟的瀏覽器視窗輸入 CityU 學號與 URP 密碼完成登入。",
                )
        finally:
            _cdp_close_browser(_get_cdp_browser_ws(port), latest_page_ws)
            _terminate_browser_tree(proc)
            if cleanup_profile:
                _cleanup_temp_dir(str(profile_dir))

    def _merge_login(existing: SessionRecord | None) -> SessionRecord:
        merged = merge_library_cookies(
            existing,
            verified_cookies,
            library_account_key=verified_library_key,
            library_access_token=verified_token,
        )
        updates: dict[str, object] = {
            "login_lineage_id": new_login_lineage_id(),
            "library_lineage_id": new_login_lineage_id(),
        }
        if not (merged.tronclass_lineage_id or "").strip():
            has_tronclass_cookies = any(
                (cookie.domain or "").lstrip(".").lower() != PRIMO_HOST
                and (cookie.domain or "").lstrip(".").lower() != LIBRARY_CAS_HOST
                for cookie in merged.cookies
            )
            if has_tronclass_cookies and (merged.login_lineage_id or "").strip():
                updates["tronclass_lineage_id"] = merged.login_lineage_id
        return merged.model_copy(update=updates)

    def _default_commit(
        merger: Callable[[SessionRecord | None], SessionRecord],
        *,
        expected_logout_epoch: str,
    ) -> SessionRecord:
        return session_vault.merge_and_save(
            merger,
            expected_logout_epoch=expected_logout_epoch,
        )

    commit_fn = commit or _default_commit
    return commit_fn(_merge_login, expected_logout_epoch=login_epoch)
