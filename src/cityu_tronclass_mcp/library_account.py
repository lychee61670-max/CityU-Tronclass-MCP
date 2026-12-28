"""Personal CityU Library (Primo VE) account loans, requests, fines, and renewal."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .config import (
    DEFAULT_USER_AGENT,
    PRIMO_HOST,
    PRIMO_VID,
    build_ssl_context,
)
from .errors import AppError
from .http_client import (
    build_valid_cookies,
    collect_jar_keys,
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    persist_cookie_jar_updates,
    request_get_with_retry,
    request_post_with_retry,
)
from .privacy import (
    STUDENT_UID_TOKEN_RE,
    html_to_plain_text,
    is_sensitive_key,
    normalize_key_name,
    scrub_sensitive_fields,
)
from .vault import SessionVault, session_identity_digest

PRIMO_INST = "853CUM_INST"
PRIMO_LANG = "zh_TW"
PRIMO_ACCOUNT_BASE = f"https://{PRIMO_HOST}/primaws/rest/priv/myaccount"
PRIMO_ALLOWED_HOSTS = frozenset({PRIMO_HOST})
PRIMO_DROP_KEYS = frozenset(
    {
        "patronId",
        "patron_id",
        "patronName",
        "patron_name",
        "userId",
        "user_id",
        "requesterId",
        "requester_id",
        "email",
        "phone",
        "address",
    }
)
_RAW_PRIMO_SAFE_KEYS = (
    "status",
    "ok",
    "data",
    "loan",
    "loans",
    "request",
    "requests",
    "fine",
    "fines",
    "blockMessage",
    "blocksMessages",
    "blocks",
    "messages",
    "timezone",
    "historicLoans",
    "showMore",
    "hasAlerts",
    "fineSum",
    "fineType",
    "fineDate",
    "fineId",
    "fineComment",
    "currency",
    "amount",
    "sum",
    "message",
    "description",
    "type",
    "code",
    "title",
    "titleShort",
    "author",
    "year",
    "publicationDate",
    "dueDate",
    "dueTime",
    "loanDate",
    "returnDate",
    "location",
    "library",
    "libraryName",
    "mainLocation",
    "subLocation",
    "callNumber",
    "renew",
    "renewed",
    "renewStatus",
    "renewMessage",
    "canRenew",
    "id",
    "loanId",
    "requestId",
    "requestType",
    "requestDate",
    "expiryDate",
    "pickupLocation",
    "placeInQueue",
    "queuePosition",
    "canCancel",
    "holdStatus",
    "mmsId",
    "recordId",
    "count",
    "total",
    "counters",
    "overdues",
    "overdue",
    "item",
    "items",
    "details",
    "itemCategory",
)
PRIMO_SAFE_KEYS = frozenset(normalize_key_name(key) for key in _RAW_PRIMO_SAFE_KEYS)
PRIMO_SAFE_COLLAPSED = frozenset(key.replace("_", "") for key in PRIMO_SAFE_KEYS)
PRIMO_DROP_NORMALIZED = frozenset(normalize_key_name(key) for key in PRIMO_DROP_KEYS)
# Bibliographic contributor fields safe to preserve in Primo account records.
# Exemption stays scoped outside personal-owner contexts inside privacy scrubbing.
_PRIMO_EXEMPT_KEYS = frozenset({"author"})
_PRIMO_COLLECTION_META_KEYS = frozenset(
    normalize_key_name(key).replace("_", "")
    for key in ("showMore", "hasMore", "historicLoans", "timezone", "hasAlerts", "count", "total")
)
_PRIMO_SINGLE_RECORD_KEYS = frozenset(
    normalize_key_name(key).replace("_", "")
    for key in (
        # Record identifiers
        "id",
        "loanId",
        "requestId",
        "fineId",
        "recordId",
        "mmsId",
        # Titles and bibliographic details
        "title",
        "titleShort",
        "author",
        "year",
        "publicationDate",
        "callNumber",
        # Dates
        "dueDate",
        "dueTime",
        "loanDate",
        "returnDate",
        "requestDate",
        "expiryDate",
        "fineDate",
        # Record types
        "type",
        "fineType",
        "requestType",
        "itemCategory",
        # Messages
        "message",
        "description",
        "blockMessage",
        "blocksMessages",
        "renewMessage",
        "fineComment",
        # Location, renewal, and hold details
        "location",
        "library",
        "libraryName",
        "mainLocation",
        "subLocation",
        "renew",
        "renewed",
        "renewStatus",
        "canRenew",
        "pickupLocation",
        "placeInQueue",
        "queuePosition",
        "canCancel",
        "holdStatus",
    )
)
_PRIMO_AUTH_ERROR_CODES = frozenset({"401", "403", "0002", "0003", "0004"})
_PRIMO_SUCCESS_STATUS_VALUES = frozenset(
    {"ok", "success", "succeeded", "true", "active", "authenticated", "0", "1", "200"}
)
_PRIMO_ERROR_STATUS_VALUES = frozenset(
    {
        "error",
        "fail",
        "failed",
        "failure",
        "false",
        "invalid",
        "denied",
        "not_found",
        "notfound",
        "unauthorized",
        "unauthorised",
        "forbidden",
        "not_authenticated",
        "notauthenticated",
        "unauthenticated",
        "not_authorized",
        "notauthorized",
        "expired",
        "session_expired",
        "token_expired",
        "timeout",
        "timed_out",
        "session_timeout",
        "session_timed_out",
        "token_timeout",
        "token_timed_out",
        "login_timeout",
        "auth_timeout",
    }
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
    "not authorized",
    "not_authorized",
    "not authoriz",
    "not_authoriz",
    "not logged",
    "login_required",
    "login required",
    "timeout",
    "timed out",
    "not found",
    "notfound",
)
_PRIMO_AUTH_STATUS_TEXTS = frozenset(
    {
        "unauthorized",
        "unauthorised",
        "unauthenticated",
        "not authenticated",
        "not_authenticated",
        "notauthenticated",
        "not authorized",
        "not_authorized",
        "notauthorized",
        "forbidden",
        "expired",
        "session_expired",
        "token_expired",
        "auth_error",
        "authentication_error",
        "not_logged_in",
        "notloggedin",
        "login_expired",
        "login_timeout",
        "session_timeout",
        "session_timed_out",
        "token_timeout",
        "token_timed_out",
        "auth_timeout",
        "login_required",
        "authentication_required",
        "reauthentication_required",
        "authentication_expired",
        "authentication_failed",
        "invalid_session",
        "invalid_token",
        "invalid_credentials",
    }
)
_PRIMO_AUTH_MESSAGE_TOKENS = (
    "unauthorized",
    "unauthorised",
    "unauthenticated",
    "not authenticated",
    "not login",
    "not logged",
    "login required",
    "patron not logged",
    "invalid patron",
    "session expired",
    "session has expired",
    "session is expired",
    "session timeout",
    "session timed out",
    "session has timed out",
    "session is timed out",
    "login expired",
    "login has expired",
    "login is expired",
    "login timeout",
    "login timed out",
    "login has timed out",
    "expired login",
    "invalid session",
    "expired session",
    "token expired",
    "token has expired",
    "token is expired",
    "token timeout",
    "token timed out",
    "token has timed out",
    "invalid token",
    "expired token",
    "jwt expired",
    "jwt has expired",
    "jwt timed out",
    "authentication expired",
    "authentication has expired",
    "authentication timeout",
    "authentication timed out",
    "authentication has timed out",
    "auth expired",
    "auth has expired",
    "auth timeout",
    "auth timed out",
    "authentication required",
    "authentication failed",
    "reauthentication required",
    "re-authentication required",
    "please log in again",
    "please login again",
    "please sign in again",
    "please re-login",
    "please relogin",
    "must log in again",
    "must login again",
    "must sign in again",
    "invalid credentials",
    "forbidden",
    "not authorized",
    "not authorised",
    "not_authorized",
    "not_authorised",
)
_PRIMO_NEGATION_WORDS = frozenset(
    {"no", "none", "non", "not", "without", "zero", "never"}
)
_PRIMO_WORD_BOUNDARY_RE = re.compile(
    r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])"
)
_PRIMO_ALNUM_WORD_RE = re.compile(r"[a-z0-9]+")

# Normalized (lowercase, underscore-free) keys that identify a successful
# Primo account payload rather than an error envelope.
_PRIMO_DATA_RESOURCE_KEYS = frozenset(
    {
        "loan",
        "loans",
        "fine",
        "fines",
        "request",
        "requests",
        "block",
        "blocks",
        "blockmessage",
        "blocksmessage",
        "blockmessages",
        "blocksmessages",
        "messages",
        "counter",
        "counters",
        "item",
        "items",
        "result",
        "results",
        "record",
        "records",
        "personalsettings",
        "personalinfo",
        "userinfo",
        "user",
        "users",
        "member",
        "members",
        "username",
        "patronid",
        "readerid",
        "studentid",
        "account",
        "accountid",
    }
)
# Keys that can legitimately appear in an envelope-only ``data`` object.
# Numeric status/code values are only trusted when every key in ``data`` is
# part of this set (or the object is empty).
_PRIMO_DATA_ERROR_ENVELOPE_KEYS = frozenset(
    {
        "ok",
        "success",
        "status",
        "statuscode",
        "httpstatus",
        "httpcode",
        "code",
        "error",
        "errors",
        "errorcode",
        "errcode",
        "errormessage",
        "errmessage",
        "errmsg",
        "replycode",
        "replytext",
        "message",
        "detail",
        "description",
        "reason",
        "timestamp",
        "time",
        "path",
        "traceid",
        "instance",
        "requestid",
        "correlationid",
        "hasalerts",
        "showmore",
        "hasmore",
        "historicloans",
        "timezone",
        "count",
        "total",
    }
)


def _sanitize_record(value: Any, *, depth: int = 0) -> Any:
    if depth > 6:
        return "<truncated>"
    if isinstance(value, list):
        return [_sanitize_record(item, depth=depth + 1) for item in value[:200]]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            normalized = normalize_key_name(key_str)
            if normalized in PRIMO_DROP_NORMALIZED or is_sensitive_key(key_str):
                continue
            if normalized not in PRIMO_SAFE_KEYS and normalized.replace("_", "") not in PRIMO_SAFE_COLLAPSED:
                continue
            cleaned[key_str] = _sanitize_record(item, depth=depth + 1)
        return _scrub_primo_fields(cleaned)
    if isinstance(value, str):
        return _scrub_primo_fields(value)
    return value


def _scrub_primo_fields(value: Any) -> Any:
    """Apply generic privacy scrubbing while preserving safe Primo bibliographic fields."""
    return scrub_sensitive_fields(value, exempt_keys=_PRIMO_EXEMPT_KEYS)


def _primo_truthy(value: Any) -> bool:
    """Parse Primo's mixed bool/string flags without treating ``"N"`` or ``"false"`` as true."""
    if value is None:
        return False
    return value is True or str(value).strip().lower() in {"y", "yes", "true", "1"}


def _primo_errors_present(value: Any) -> bool:
    """Return whether a Primo ``errors`` field carries an actual error payload."""
    if value is None or value is False:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        text = value.strip().casefold()
        if text in {"", "false", "no", "none", "null"}:
            return False
        # Ex Libris uses zero-filled success codes such as ``"0000"``.
        return re.fullmatch(r"0+(?:\.0+)?", text) is None
    if isinstance(value, (list, tuple, dict, set, frozenset)):
        return bool(value)
    return bool(value)


def _primo_auth_failure(error_code: str, error_message: str) -> bool:
    """Classify only explicit authentication codes/phrases as re-login failures."""
    normalized_code = error_code.strip().casefold()
    if normalized_code in _PRIMO_AUTH_ERROR_CODES:
        return True
    if normalized_code.replace(" ", "_") in _PRIMO_AUTH_STATUS_TEXTS:
        return True
    normalized_message = " ".join(error_message.casefold().split())
    if normalized_message.replace(" ", "_") in _PRIMO_AUTH_STATUS_TEXTS:
        return True
    if normalized_message.strip(" .:;!") in _PRIMO_AUTH_STATUS_TEXTS:
        return True
    return _primo_text_matches_status_tokens(error_message, _PRIMO_AUTH_MESSAGE_TOKENS)


def _primo_status_words(text: str) -> list[str]:
    """Split status/error text into lowercase words, splitting camelCase and separators."""
    spaced = _PRIMO_WORD_BOUNDARY_RE.sub(" ", text)
    return _PRIMO_ALNUM_WORD_RE.findall(spaced.casefold())


def _primo_text_matches_status_tokens(text: str, tokens: tuple[str, ...]) -> bool:
    """Match error tokens on word boundaries while ignoring negated forms.

    This keeps phrases such as ``session expired``, ``token expired`` and
    ``not_authorized`` as errors while rejecting substring false positives like
    ``no_errors`` and ``unexpired``.
    """
    words = _primo_status_words(text)
    if not words:
        return False
    for token in tokens:
        token_words = _primo_status_words(token)
        if not token_words:
            continue
        length = len(token_words)
        for index in range(len(words) - length + 1):
            if not all(
                words[index + offset].startswith(token_words[offset])
                for offset in range(length)
            ):
                continue
            if (
                index > 0
                and token_words[0] not in _PRIMO_NEGATION_WORDS
                and words[index - 1] in _PRIMO_NEGATION_WORDS
            ):
                continue
            return True
    return False


def _primo_text_is_negated_error_form(
    text: str, tokens: tuple[str, ...] = _PRIMO_ERROR_STATUS_TOKENS
) -> bool:
    """Return whether ``text`` only names a negated error word (e.g. ``no_errors``, ``unexpired``)."""
    words = _primo_status_words(text)
    if not words:
        return False
    for token in tokens:
        token_words = _primo_status_words(token)
        if len(token_words) != 1:
            continue
        stem = token_words[0]
        for index, word in enumerate(words):
            if word.startswith(f"un{stem}"):
                return True
            if (
                index > 0
                and word.startswith(stem)
                and words[index - 1] in _PRIMO_NEGATION_WORDS
            ):
                return True
    return False


def _primo_flag_indicates_failure(value: Any) -> bool:
    """Return whether a Primo ``ok``/``success`` flag explicitly signals failure."""
    if value is None:
        return False
    if isinstance(value, bool):
        return value is False
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        return value.strip().casefold() in {"false", "0", "no"}
    return False


def _is_ascii_digits(value: str) -> bool:
    """Return whether ``value`` is a non-empty string of ASCII decimal digits."""
    return value.isascii() and value.isdigit()


def _primo_numeric_hint(value: int | float) -> str:
    """Render a numeric Primo status/code without converting ints through float."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _primo_status_is_error_text(text: str) -> bool:
    normalized = " ".join(text.strip().casefold().split())
    if not normalized or normalized in _PRIMO_SUCCESS_STATUS_VALUES:
        return False
    if normalized in _PRIMO_ERROR_STATUS_VALUES:
        return True
    if _is_ascii_digits(normalized):
        number = int(normalized)
        return number != 0 and not (200 <= number <= 299)
    return _primo_text_matches_status_tokens(text, _PRIMO_ERROR_STATUS_TOKENS)


def _primo_status_error_hint(value: Any) -> tuple[bool, str, bool]:
    """Return ``(is_error, hint, code_like)`` for a top-level ``status`` value."""
    if value is None:
        return False, "", False
    if isinstance(value, bool):
        return (not value), "", False
    if isinstance(value, (int, float)):
        if value in (0, 1) or 200 <= value <= 299:
            return False, "", True
        hint = _primo_numeric_hint(value)
        return True, hint, True
    if isinstance(value, str):
        text = value.strip()
        normalized = " ".join(text.casefold().split())
        if not normalized or normalized in _PRIMO_SUCCESS_STATUS_VALUES:
            return False, "", False
        if _is_ascii_digits(normalized):
            number = int(normalized)
            if number in (0, 1) or 200 <= number <= 299:
                return False, "", True
            return True, normalized, True
        if normalized in _PRIMO_ERROR_STATUS_VALUES or _primo_text_matches_status_tokens(
            text, _PRIMO_ERROR_STATUS_TOKENS
        ):
            hint = normalized if _primo_auth_failure("", normalized) else ""
            return True, hint, False
        return False, "", False
    normalized = str(value).strip().casefold()
    if normalized in _PRIMO_ERROR_STATUS_VALUES:
        hint = normalized if _primo_auth_failure("", normalized) else ""
        return True, hint, False
    return False, "", False


def _primo_http_status_error_hint(value: Any) -> tuple[bool, str, bool]:
    """Return ``(is_error, hint, code_like)`` for ``statusCode``/``httpStatus``/``httpCode``."""
    if value is None or value is False:
        return False, "", False
    if isinstance(value, bool):
        return True, "", False
    if isinstance(value, (int, float)):
        if 200 <= value <= 299:
            return False, "", True
        hint = _primo_numeric_hint(value)
        return True, hint, True
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False, "", False
        if _is_ascii_digits(text):
            if 200 <= int(text) <= 299:
                return False, "", True
            return True, text, True
        normalized = " ".join(text.casefold().split())
        status_parts = normalized.split(" ", 1)
        if len(status_parts[0]) == 3 and _is_ascii_digits(status_parts[0]):
            code = int(status_parts[0])
            reason = status_parts[1] if len(status_parts) > 1 else ""
            if 200 <= code <= 299:
                if reason and _primo_text_matches_status_tokens(
                    reason, _PRIMO_ERROR_STATUS_TOKENS
                ):
                    return True, normalized, False
                return False, "", True
            return True, normalized, False
        if _primo_status_is_error_text(text):
            return True, normalized, False
        if normalized in {"ok", "success"} or _primo_text_is_negated_error_form(text):
            return False, "", False
        return True, normalized, False
    return False, "", False


def _primo_generic_code_error_hint(value: Any) -> tuple[bool, str]:
    """Return ``(is_error, code)`` for a top-level generic ``code`` field."""
    if value is None or value is False:
        return False, ""
    if isinstance(value, bool):
        return (True, "") if value else (False, "")
    if isinstance(value, (int, float)):
        if value == 0 or 200 <= value <= 299:
            return False, ""
        return True, _primo_numeric_hint(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False, ""
        if _is_ascii_digits(text):
            number = int(text)
            if number == 0 or 200 <= number <= 299:
                return False, ""
            return True, text
        normalized = " ".join(text.casefold().split())
        if normalized in _PRIMO_ERROR_STATUS_VALUES or _primo_text_matches_status_tokens(
            text, _PRIMO_ERROR_STATUS_TOKENS
        ):
            return True, normalized
        return False, ""
    return False, ""


_PRIMO_ERROR_MESSAGE_KEYS = (
    "errorMessage",
    "errMessage",
    "errMsg",
    "message",
    "detail",
    "description",
    "reason",
)


def _extract_primo_error_detail(value: Any) -> tuple[str, str]:
    """Extract ``(code, message)`` from a Primo error value or error object."""
    if isinstance(value, (list, tuple)):
        if not value:
            return "", ""
        return _extract_primo_error_detail(value[0])
    if isinstance(value, dict):
        _, raw_code = _pick_first_pair(
            value,
            "errorCode",
            "errCode",
            "code",
            "status",
            "error",
        )
        _, raw_message = _pick_first_pair(value, *_PRIMO_ERROR_MESSAGE_KEYS)
        code = str(raw_code).strip() if raw_code not in (None, "") else ""
        message = str(raw_message).strip() if raw_message not in (None, "") else ""
        return code, message
    if value in (None, ""):
        return "", ""
    if isinstance(value, bool):
        return "", ""
    if isinstance(value, (int, float)):
        return "", str(value)
    return "", str(value).strip()


def _parse_money(value: Any) -> float | None:
    """Parse a numeric amount, tolerating commas and currency prefixes/suffixes."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if not isinstance(value, str):
        return None
    cleaned = value.strip().replace(",", "").replace("，", "")
    if not cleaned:
        return None
    match = re.search(r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)", cleaned)
    if not match:
        return None
    try:
        number = float(match.group(0))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _resolve_fine_amount(item: dict[str, Any]) -> tuple[float | None, Any]:
    """Return ``(parsed_amount, raw_value)`` trying all fine amount aliases in order."""
    fallback_raw: Any = None
    for key in ("fineSum", "fine_sum", "finesum", "amount", "sum"):
        found, raw = _lookup_ci(item, key)
        if not found or raw is None:
            continue
        if isinstance(raw, str) and not raw.strip():
            continue
        if isinstance(raw, float) and not math.isfinite(raw):
            continue
        if fallback_raw is None:
            fallback_raw = raw
        parsed = _parse_money(raw)
        if parsed is not None:
            return parsed, raw
    return None, fallback_raw


def _primo_explicit_error_text(value: Any) -> bool:
    """Return whether a string explicitly signals an authentication/error state."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or text.isdigit():
        return False
    normalized = " ".join(text.casefold().split())
    if not normalized or normalized in _PRIMO_SUCCESS_STATUS_VALUES:
        return False
    if normalized in _PRIMO_ERROR_STATUS_VALUES:
        return True
    if _primo_auth_failure("", normalized):
        return True
    return _primo_text_matches_status_tokens(text, _PRIMO_ERROR_STATUS_TOKENS)


def _primo_explicit_error_code_present(value: Any) -> bool:
    """Return whether a scalar top-level errorCode value signals a real error."""
    if value is None or value is False:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, (int, float)):
        return value != 0 and not (200 <= value <= 299)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False
        normalized = " ".join(text.casefold().split())
        if normalized in {
            "false",
            "no",
            "ok",
            "success",
            "none",
            "null",
        }:
            return False
        if re.fullmatch(r"0+(?:\.0+)?", normalized):
            return False
        if _is_ascii_digits(normalized):
            number = int(normalized)
            return number != 0 and not (200 <= number <= 299)
        return not _primo_text_is_negated_error_form(text)
    return False


def _primo_explicit_status_value(value: Any) -> bool:
    if isinstance(value, bool):
        return value is False
    return _primo_explicit_error_text(value)


def _primo_explicit_http_status_value(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or text.isdigit():
        return False
    normalized = " ".join(text.casefold().split())
    if normalized in _PRIMO_SUCCESS_STATUS_VALUES or normalized in {"ok", "success"}:
        return False
    return _primo_http_status_error_hint(value)[0]


def _primo_error_object_has_explicit_signal(value: dict[str, Any], *, depth: int = 0) -> bool:
    """Inspect an explicit nested ``error`` object without scanning business records."""
    if depth > 2:
        return False
    for flag_key in ("ok", "success"):
        found, flag_value = _lookup_ci(value, flag_key)
        if found and _primo_flag_indicates_failure(flag_value):
            return True
    found, status_value = _lookup_ci(value, "status")
    if found and _primo_explicit_status_value(status_value):
        return True
    for status_key in ("statusCode", "httpStatus", "httpCode"):
        found, status_value = _lookup_ci(value, status_key)
        if found and _primo_explicit_http_status_value(status_value):
            return True
    for code_key in ("errorCode", "errCode", "code"):
        found, code_value = _lookup_ci(value, code_key)
        if found and _primo_explicit_error_text(code_value):
            return True
    for text_key in _PRIMO_ERROR_MESSAGE_KEYS:
        found, text_value = _lookup_ci(value, text_key)
        if found and _primo_errors_present(text_value):
            return True
    found, errors_value = _lookup_ci(value, "errors")
    if found and _primo_errors_present(errors_value):
        return True
    found, nested_error = _lookup_ci(value, "error")
    if found:
        if isinstance(nested_error, dict):
            return _primo_error_object_has_explicit_signal(nested_error, depth=depth + 1)
        if _primo_errors_present(nested_error):
            return True
    return False


_PRIMO_ERROR_MESSAGE_MAX_CHARS = 400
_PRIMO_NAME_PROTECTED_WORDS = frozenset(
    {
        "account",
        "active",
        "already",
        "allowed",
        "are",
        "authenticated",
        "authorized",
        "be",
        "been",
        "being",
        "blocked",
        "borrowed",
        "can",
        "cannot",
        "could",
        "denied",
        "did",
        "do",
        "does",
        "due",
        "exceeded",
        "exceeds",
        "expired",
        "fee",
        "fees",
        "fine",
        "fines",
        "had",
        "has",
        "have",
        "in",
        "inactive",
        "is",
        "library",
        "limit",
        "limits",
        "loan",
        "loans",
        "logged",
        "maximum",
        "may",
        "might",
        "minimum",
        "must",
        "not",
        "found",
        "exists",
        "off",
        "on",
        "out",
        "overdue",
        "please",
        "quota",
        "reached",
        "renew",
        "renewal",
        "renewed",
        "record",
        "records",
        "missing",
        "required",
        "returned",
        "service",
        "shall",
        "should",
        "suspended",
        "user",
        "was",
        "were",
        "will",
        "would",
        "auth",
        "authentication",
        "error",
        "failed",
        "false",
        "forbidden",
        "id",
        "invalid",
        "login",
        "logout",
        "name",
        "no",
        "number",
        "ok",
        "patron",
        "reader",
        "session",
        "sign",
        "signin",
        "student",
        "success",
        "timeout",
        "timed",
        "token",
        "true",
        "unauthorized",
        "unauthenticated",
    }
)
_PRIMO_PII_VALUE_KEYS = frozenset(
    normalize_key_name(key).replace("_", "")
    for key in (
        "patronId",
        "patronName",
        "patronNo",
        "userId",
        "userName",
        "userCode",
        "userNo",
        "requesterId",
        "requesterName",
        "readerId",
        "readerName",
        "studentId",
        "studentNo",
        "studentNumber",
        "studentName",
        "displayName",
        "fullName",
        "chineseName",
        "nameEn",
        "nameZh",
        "nameCn",
        "loginName",
        "preferredUsername",
        "barcode",
        "cardNo",
        "accountId",
        "identifier",
        "email",
        "phone",
        "address",
        "name",
    )
)
_PRIMO_LABELED_ID_RE = re.compile(
    r"(?P<label>"
    r"學號|学号|學生編號|学生编号|"
    r"Student\s*(?:No\.?|ID|Number)|"
    r"Patron\s*(?:No\.?|ID|Number)|"
    r"Reader\s*(?:No\.?|ID|Number)"
    r")\s*[:：]\s*(?P<value>[^\s,.;，；|()\[\]{}\n\r]+)",
    re.IGNORECASE,
)
_PRIMO_LABELED_NAME_STOPWORDS = frozenset(
    {
        "are",
        "authenticated",
        "authorized",
        "be",
        "been",
        "being",
        "blocked",
        "can",
        "cannot",
        "contact",
        "could",
        "denied",
        "did",
        "do",
        "does",
        "expired",
        "exceeded",
        "failed",
        "had",
        "has",
        "have",
        "invalid",
        "is",
        "logged",
        "might",
        "must",
        "no",
        "not",
        "please",
        "reached",
        "required",
        "shall",
        "should",
        "suspended",
        "was",
        "were",
        "without",
    }
)
_PRIMO_LABELED_NAME_STOPWORD_PATTERN = (
    "(?:" + "|".join(sorted(_PRIMO_LABELED_NAME_STOPWORDS)) + ")"
)
_PRIMO_LABELED_NAME_RE = re.compile(
    r"(?P<label>"
    r"(?i:學生姓名|学生姓名|中文姓名|英文姓名|姓名|"
    r"Student\s*Name|Patron\s*Name|Reader\s*Name|User\s*Name|"
    r"Full\s*Name|Display\s*Name|Chinese\s*Name|English\s*Name)|"
    r"(?<![A-Za-z0-9_\s-])(?i:Name)"
    r")\s*[:：]\s*(?P<value>"
    r"[\u3400-\u9fff·•]{2,8}"
    r"|[A-Za-z][A-Za-z.'’-]*"
    rf"(?:\s+(?!{_PRIMO_LABELED_NAME_STOPWORD_PATTERN}\b)[A-Za-z][A-Za-z.'’-]*)*"
    r")",
    re.IGNORECASE,
)
_PRIMO_UNLABELED_NAME_RE = re.compile(
    r"(?P<label>(?i:Patron|Student|Reader)|讀者|读者|用戶|用户|學生|学生)\s+"
    r"(?P<value>"
    r"[\u3400-\u9fff·•]{2,8}"
    r"|[A-Za-z][A-Za-z.'’-]*"
    r"(?:\s+[A-Za-z][A-Za-z.'’-]*){0,3}"
    r")"
)
_PRIMO_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
)


def _primo_pii_scalars(value: Any) -> list[str]:
    if isinstance(value, str):
        cleaned = value.strip()
        if (
            2 <= len(cleaned) <= 128
            and cleaned.casefold() not in {"none", "null", "undefined", "n/a"}
        ):
            return [cleaned]
        return []
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        text = str(value)
        return [text] if len(text) >= 4 else []
    if isinstance(value, (list, tuple)):
        scalars: list[str] = []
        for item in value[:20]:
            scalars.extend(_primo_pii_scalars(item))
        return scalars
    return []


def _collect_primo_pii_values(
    value: Any,
    *,
    depth: int = 0,
    found: set[str] | None = None,
) -> set[str]:
    if found is None:
        found = set()
    if depth > 5:
        return found
    if isinstance(value, dict):
        for key, item in value.items():
            key_str = str(key)
            normalized = normalize_key_name(key_str)
            if (
                normalized in PRIMO_DROP_NORMALIZED
                or normalized.replace("_", "") in _PRIMO_PII_VALUE_KEYS
                or is_sensitive_key(key_str)
            ):
                for scalar in _primo_pii_scalars(item):
                    found.add(scalar)
            if isinstance(item, (dict, list, tuple)):
                _collect_primo_pii_values(item, depth=depth + 1, found=found)
    elif isinstance(value, (list, tuple)):
        for item in value[:50]:
            _collect_primo_pii_values(item, depth=depth + 1, found=found)
    return found


def _primo_is_auth_or_status_phrase(value: str) -> bool:
    normalized = " ".join(value.casefold().split())
    if not normalized:
        return True
    if normalized in _PRIMO_SUCCESS_STATUS_VALUES or normalized in _PRIMO_ERROR_STATUS_VALUES:
        return True
    if normalized.replace(" ", "_") in _PRIMO_AUTH_STATUS_TEXTS:
        return True
    return _primo_text_matches_status_tokens(value, _PRIMO_AUTH_MESSAGE_TOKENS)


def _redact_primo_known_values(text: str, values: set[str]) -> str:
    cleaned = text
    for candidate in sorted(values, key=len, reverse=True):
        if (
            not candidate
            or candidate.casefold() == "redacted"
            or _primo_is_auth_or_status_phrase(candidate)
        ):
            continue
        escaped = re.escape(candidate)
        if re.fullmatch(r"[A-Za-z0-9_.@+-]+", candidate):
            pattern = rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])"
            cleaned = re.sub(pattern, "<redacted>", cleaned, flags=re.IGNORECASE)
        else:
            cleaned = re.sub(escaped, "<redacted>", cleaned, flags=re.IGNORECASE)
    return cleaned


def _replace_primo_labeled_pii(match: re.Match[str]) -> str:
    return f"{match.group('label')}：<redacted>"


def _replace_primo_unlabeled_name(match: re.Match[str]) -> str:
    label = match.group("label")
    value = match.group("value")
    cjk_match = re.match(r"[\u3400-\u9fff·•]{2,8}", value)
    if cjk_match:
        return f"{label} <redacted>{value[cjk_match.end():]}"
    words = list(re.finditer(r"[A-Za-z][A-Za-z.'’-]*", value))
    selected: list[re.Match[str]] = []
    for index, word_match in enumerate(words):
        word = word_match.group(0)
        key = word.casefold().strip(".'’-")
        if key in _PRIMO_NAME_PROTECTED_WORDS:
            if (
                index == 0
                and word[0].isupper()
                and key in {"may", "will"}
                and len(words) > 1
            ):
                next_key = words[1].group(0).casefold().strip(".'’-")
                if next_key not in _PRIMO_NAME_PROTECTED_WORDS:
                    selected.append(word_match)
                    continue
            break
        selected.append(word_match)
    if not selected:
        return match.group(0)
    if len(selected) == 1 and selected[0].group(0).casefold() in {"may", "will"}:
        return match.group(0)
    prefix_end = selected[-1].end()
    return f"{label} <redacted>{value[prefix_end:]}"


def _redact_primo_inline_pii(text: str, known_values: set[str]) -> str:
    cleaned = _redact_primo_known_values(text, known_values)
    cleaned = _PRIMO_LABELED_ID_RE.sub(_replace_primo_labeled_pii, cleaned)
    cleaned = _PRIMO_LABELED_NAME_RE.sub(_replace_primo_labeled_pii, cleaned)
    cleaned = STUDENT_UID_TOKEN_RE.sub("<redacted>", cleaned)
    cleaned = _PRIMO_EMAIL_RE.sub("<redacted>", cleaned)
    if _primo_is_auth_or_status_phrase(cleaned):
        return cleaned
    return _PRIMO_UNLABELED_NAME_RE.sub(_replace_primo_unlabeled_name, cleaned)


def _sanitize_primo_error_message(
    value: Any,
    *,
    payloads: tuple[dict[str, Any], ...] = (),
) -> str:
    if value is None:
        return ""
    raw = str(value).strip()
    if not raw:
        return ""
    plain = html_to_plain_text(raw, max_chars=0)
    cleaned = scrub_sensitive_fields(plain)
    if not isinstance(cleaned, str):
        cleaned = str(cleaned)
    known_values: set[str] = set()
    for mapping in payloads:
        if isinstance(mapping, dict):
            known_values.update(_collect_primo_pii_values(mapping))
    cleaned = _redact_primo_inline_pii(cleaned, known_values)
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return ""
    if len(cleaned) > _PRIMO_ERROR_MESSAGE_MAX_CHARS:
        cleaned = cleaned[: _PRIMO_ERROR_MESSAGE_MAX_CHARS - 3].rstrip() + "..."
    return cleaned


def _classify_primo_error_fields(
    payload: dict[str, Any],
    *,
    explicit_only: bool = False,
    redaction_context: dict[str, Any] | None = None,
) -> tuple[bool, str, str]:
    """Classify error fields in one mapping.

    ``explicit_only`` is used for ``data`` objects that may also contain normal
    account resources. It ignores ambiguous numeric status/code fields there
    and only honours explicit failure flags, auth/error strings, error lists
    and error objects carrying a concrete error message.

    ``redaction_context`` optionally supplies the enclosing payload so nested
    Primo error messages can redact known patron PII before being returned.
    """
    failed = False
    code = ""
    message = ""

    def record_code(candidate: str) -> None:
        nonlocal code
        if candidate and not code:
            code = candidate

    def record_message(candidate: str) -> None:
        nonlocal message
        if candidate and not message:
            message = candidate

    for flag_key in ("ok", "success"):
        flag_found, flag_value = _lookup_ci(payload, flag_key)
        if flag_found and _primo_flag_indicates_failure(flag_value):
            failed = True

    status_found, status_value = _lookup_ci(payload, "status")
    if status_found and (not explicit_only or _primo_explicit_status_value(status_value)):
        status_error, hint, code_like = _primo_status_error_hint(status_value)
        if status_error:
            failed = True
            if code_like:
                record_code(hint)
            else:
                record_message(hint)

    for status_key in ("statusCode", "httpStatus", "httpCode"):
        key_found, key_value = _lookup_ci(payload, status_key)
        if not key_found:
            continue
        if explicit_only and not _primo_explicit_http_status_value(key_value):
            continue
        status_error, hint, code_like = _primo_http_status_error_hint(key_value)
        if status_error:
            failed = True
            if code_like:
                record_code(hint)
            else:
                record_message(hint)

    generic_code_found, generic_code_value = _lookup_ci(payload, "code")
    if generic_code_found and (not explicit_only or _primo_explicit_error_text(generic_code_value)):
        code_error, hint = _primo_generic_code_error_hint(generic_code_value)
        if code_error:
            failed = True
            record_code(hint)

    for key in ("errors", "error"):
        found, value = _lookup_ci(payload, key)
        if not found or not _primo_errors_present(value):
            continue
        if (
            explicit_only
            and key == "error"
            and isinstance(value, dict)
            and not _primo_error_object_has_explicit_signal(value)
        ):
            continue
        failed = True
        detail_code, detail_message = _extract_primo_error_detail(value)
        record_code(detail_code)
        record_message(detail_message)

    for key in ("errorCode", "errCode"):
        found, value = _lookup_ci(payload, key)
        if not found:
            continue
        if isinstance(value, dict):
            if explicit_only:
                if _primo_error_object_has_explicit_signal(value):
                    failed = True
                    detail_code, detail_message = _extract_primo_error_detail(value)
                    record_code(detail_code)
                    record_message(detail_message)
                continue
            if _primo_errors_present(value):
                failed = True
                detail_code, detail_message = _extract_primo_error_detail(value)
                record_code(detail_code)
                record_message(detail_message)
            continue
        if explicit_only:
            if _primo_explicit_error_code_present(value):
                failed = True
                record_code(str(value).strip())
            continue
        if not _primo_errors_present(value):
            continue
        failed = True
        if isinstance(value, (list, tuple)):
            detail_code, detail_message = _extract_primo_error_detail(value)
            record_code(detail_code)
            record_message(detail_message)
        else:
            record_code(str(value).strip())

    for key in ("errorMessage", "errMessage", "errMsg"):
        found, value = _lookup_ci(payload, key)
        if not found:
            continue
        if isinstance(value, dict):
            if explicit_only:
                if _primo_error_object_has_explicit_signal(value):
                    failed = True
                    detail_code, detail_message = _extract_primo_error_detail(value)
                    record_code(detail_code)
                    record_message(detail_message)
                continue
            if _primo_errors_present(value):
                failed = True
                detail_code, detail_message = _extract_primo_error_detail(value)
                record_code(detail_code)
                record_message(detail_message)
            continue
        if not _primo_errors_present(value):
            continue
        failed = True
        if isinstance(value, (list, tuple)):
            detail_code, detail_message = _extract_primo_error_detail(value)
            record_code(detail_code)
            if detail_message:
                record_message(detail_message)
        # Scalar errorMessage is resolved after reply-text fallback to preserve P1-20 priority.

    if not failed:
        return False, "", ""

    reply_code_found, reply_code = _lookup_ci(payload, "reply-code")
    reply_text_found, reply_text = _lookup_ci(payload, "reply-text")
    if not code and reply_code_found and reply_code not in (None, ""):
        code = str(reply_code).strip()
    if not message and reply_text_found and reply_text not in (None, ""):
        message = str(reply_text).strip()
    if not message:
        _, raw_message = _pick_first_pair(payload, *_PRIMO_ERROR_MESSAGE_KEYS)
        if raw_message not in (None, ""):
            message = str(raw_message).strip()
    if message:
        contexts = (
            (payload,)
            if redaction_context is None
            else (payload, redaction_context)
        )
        message = _sanitize_primo_error_message(message, payloads=contexts)
    return True, code, message


def _classify_primo_error(payload: dict[str, Any]) -> tuple[bool, str, str]:
    """Detect HTTP-200 Primo error envelopes case- and underscore-insensitively."""
    failed, code, message = _classify_primo_error_fields(payload)
    if failed:
        return True, code, message

    found_data, data = _lookup_ci(payload, "data")
    if not found_data or not isinstance(data, dict):
        return False, "", ""

    normalized_keys = {
        normalize_key_name(str(key)).replace("_", "") for key in data
    }
    has_resource_key = any(key in _PRIMO_DATA_RESOURCE_KEYS for key in normalized_keys)
    envelope_only = (
        not has_resource_key
        and normalized_keys <= _PRIMO_DATA_ERROR_ENVELOPE_KEYS
    )
    return _classify_primo_error_fields(
        data,
        explicit_only=not envelope_only,
        redaction_context=payload,
    )


def _pick_first_pair(mapping: dict[str, Any], *keys: str) -> tuple[bool, Any]:
    for key in keys:
        found, value = _lookup_ci(mapping, key)
        if found and value not in (None, ""):
            return True, value
    return False, None


def _lookup_ci(mapping: dict[str, Any], key: str) -> tuple[bool, Any]:
    """Look up a key ignoring case and underscore/camelCase spelling differences."""
    target = normalize_key_name(key).replace("_", "")
    for candidate, value in mapping.items():
        if normalize_key_name(str(candidate)).replace("_", "") == target:
            return True, value
    return False, None


def _pick_first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        found, val = _lookup_ci(mapping, key)
        if found and val not in (None, ""):
            return val
    return None


def _has_alerts_in(value: Any, *, depth: int = 0) -> bool:
    """Find a truthy hasAlerts flag at any shallow response layer."""
    if depth > 3:
        return False
    if isinstance(value, list):
        return any(_has_alerts_in(item, depth=depth + 1) for item in value)
    if not isinstance(value, dict):
        return False
    found, raw = _lookup_ci(value, "hasAlerts")
    if found and _primo_truthy(raw):
        return True
    return any(
        _has_alerts_in(item, depth=depth + 1)
        for item in value.values()
        if isinstance(item, (dict, list))
    )


def _extract_items(data: Any, candidate_keys: tuple[str, ...], *, depth: int = 0) -> list[Any]:
    if isinstance(data, list):
        return data
    if not isinstance(data, dict) or depth > 3:
        return []
    for key in candidate_keys:
        found, value = _lookup_ci(data, key)
        if not found:
            continue
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            # blockMessage can be either a collection or an individual message.
            if any(isinstance(_lookup_ci(value, nested)[1], (list, dict)) for nested in candidate_keys):
                return _extract_items(value, candidate_keys, depth=depth + 1)
            fields = {normalize_key_name(str(k)).replace("_", ""): v for k, v in value.items()}
            only_collection_metadata = fields.keys() <= _PRIMO_COLLECTION_META_KEYS
            has_business_field = any(
                name in _PRIMO_SINGLE_RECORD_KEYS
                and (name not in candidate_keys or (isinstance(field, str) and field.strip()))
                for name, field in fields.items()
            )
            if value and not only_collection_metadata and has_business_field:
                # Primo may return a single object where its list endpoint otherwise
                # returns an array (for example {"loans": {"loan": {...}}}).
                return [value]
    return []


def _normalize_loan_id(value: Any) -> str:
    """Trim a loan identifier for display and exact response matching."""
    if value is None:
        return ""
    return str(value).strip()


def _extract_loan_id(item: dict[str, Any]) -> str:
    """Return a trimmed loan identifier, preferring loanId over generic id."""
    for key in ("loanId", "id"):
        found, value = _lookup_ci(item, key)
        if not found or value is None:
            continue
        normalized = _normalize_loan_id(value)
        if normalized:
            return normalized
    return ""


def _extract_renewal_status(item: dict[str, Any]) -> Any:
    """Return Primo's raw renewal outcome flag from renewed or renewStatus."""
    return _pick_first(item, "renewed", "renewStatus")


_PRIMO_RENEWAL_SUCCESS_VALUES = frozenset(
    {"y", "yes", "true", "1", "renewed", "success", "succeeded", "ok"}
)


def _primo_renewal_succeeded(value: Any) -> bool:
    """Parse Primo's renewal outcome flag, allowing its verbose success words.

    Renewal responses may report ``renewStatus`` as ``RENEWED``, ``SUCCESS``,
    ``SUCCEEDED`` or ``OK`` instead of ``Y``/``YES``/``TRUE``/``1``. Keep this
    vocabulary scoped to the renewal result: ``_primo_truthy`` is still shared
    by ``canRenew``, ``hasAlerts`` and pagination flags that must stay strict.
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value).strip().casefold() in _PRIMO_RENEWAL_SUCCESS_VALUES


def _format_loan(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    sanitized = _sanitize_record(item)
    if not isinstance(sanitized, dict) or not sanitized:
        return {}
    loan_id = _extract_loan_id(sanitized)
    title = _pick_first(sanitized, "title", "titleShort", "title_short", "titleshort")
    due_date = _pick_first(sanitized, "dueDate", "due_date", "duedate")
    loan_date = _pick_first(sanitized, "loanDate", "loan_date", "loandate")
    location = _pick_first(
        sanitized,
        "location",
        "library",
        "libraryName",
        "library_name",
        "mainLocation",
        "main_location",
        "subLocation",
        "sub_location",
        "sublocation",
    )
    call_number = _pick_first(sanitized, "callNumber", "call_number", "callnumber")
    can_renew_found, can_renew_value = _lookup_ci(sanitized, "canRenew")
    if not can_renew_found or can_renew_value is None:
        can_renew_value = _pick_first(sanitized, "renew")
    can_renew = _primo_truthy(can_renew_value)
    output: dict[str, Any] = {
        "loan_id": loan_id,
        "title": str(title or ""),
        "author": str(_pick_first(sanitized, "author") or ""),
        "due_date": str(due_date or ""),
        "loan_date": str(loan_date or ""),
        "status": str(_pick_first(sanitized, "status") or ""),
        "location": str(location or ""),
        "call_number": str(call_number or ""),
        "can_renew": can_renew,
        "renewed": _extract_renewal_status(sanitized),
        "details": sanitized,
    }
    return output


def _format_request(item: Any) -> Any:
    sanitized = _sanitize_record(item)
    if not isinstance(sanitized, dict):
        return sanitized
    req_id = _pick_first(sanitized, "requestId", "request_id", "id")
    formatted: dict[str, Any] = {
        **sanitized,
        "id": str(req_id) if req_id is not None else "",
        "request_id": str(req_id) if req_id is not None else "",
        "title": str(_pick_first(sanitized, "title", "titleShort", "title_short") or ""),
        "status": str(_pick_first(sanitized, "status", "holdStatus", "hold_status") or ""),
        "pickup_location": str(
            _pick_first(sanitized, "pickupLocation", "pickup_location", "location", "library") or ""
        ),
        "request_date": str(_pick_first(sanitized, "requestDate", "request_date") or ""),
        "expiry_date": str(_pick_first(sanitized, "expiryDate", "expiry_date") or ""),
        "place_in_queue": _pick_first(sanitized, "placeInQueue", "place_in_queue", "queuePosition"),
    }
    return formatted


def _format_fine(item: Any) -> Any:
    sanitized = _sanitize_record(item)
    if not isinstance(sanitized, dict):
        return sanitized
    fine_id = _pick_first(sanitized, "fineId", "fine_id", "id")
    parsed_amount, _ = _resolve_fine_amount(sanitized)
    formatted: dict[str, Any] = {
        **sanitized,
        "fine_id": str(fine_id) if fine_id is not None else "",
        "title": str(_pick_first(sanitized, "title", "titleShort", "title_short") or ""),
        "fine_type": str(_pick_first(sanitized, "fineType", "fine_type", "type") or ""),
        "fine_date": str(_pick_first(sanitized, "fineDate", "fine_date") or ""),
        "amount": parsed_amount,
    }
    return formatted


def _safe_url_host(url: Any, *, base_url: str = "") -> str:
    """Return a lowercased URL hostname, safely ignoring malformed URLs."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        target = urljoin(base_url, raw) if base_url else raw
        parsed = urlparse(target)
        return (parsed.hostname or "").lower()
    except ValueError:
        return ""


def _renew_result_unknown_error(message: str) -> AppError:
    """Build the error for a non-idempotent renewal whose outcome is unknown."""
    return AppError(
        "library_renew_result_unknown",
        message,
        hint="請先重新查詢目前借閱清單確認狀態，勿立即重複續借。",
    )


def _validate_batch_receipt(loans: list[dict[str, Any]], expected_loan_ids: set[str]) -> None:
    """Reject ambiguous rows before counting any of the confirmed renewals."""
    seen: set[str] = set()
    for loan in loans:
        loan_id = _extract_loan_id(loan)
        if not loan_id or loan_id in seen:
            raise _renew_result_unknown_error("圖書館續借回應缺少借閱編號或編號重複，無法確認結果。")
        seen.add(loan_id)
        outcomes: dict[bool, Any] = {}
        # Check every spelling, not only the first matching alias. A generic
        # id is a fallback and may describe a different object than loanId.
        for field, value in loan["details"].items():
            key = normalize_key_name(field).replace("_", "")
            if key == "loanid" and _normalize_loan_id(value) not in {"", loan_id}:
                raise _renew_result_unknown_error("圖書館續借回應含有互相矛盾的借閱編號。")
            if key not in {"renewed", "renewstatus"} or value in (None, ""):
                continue
            if _primo_renewal_succeeded(value):
                outcomes.setdefault(True, value)
            elif str(value).strip().casefold() in {"n", "no", "false", "0", "failed", "denied"}:
                outcomes.setdefault(False, value)
            else:
                raise _renew_result_unknown_error("圖書館回傳無法識別的續借狀態，無法確認結果。")
        if len(outcomes) != 1:
            raise _renew_result_unknown_error("圖書館續借回應缺少狀態或狀態互相矛盾，無法確認結果。")
        # The validated alias may follow an empty one. Expose the same raw
        # status that will be counted instead of resolving the aliases again.
        loan["renewed"] = next(iter(outcomes.values()))
    if seen != expected_loan_ids:
        raise _renew_result_unknown_error("圖書館續借回應與已確認的借閱清單不符，無法確認全部續借結果。")


def _primo_headers(access_token: str = "") -> dict[str, str]:
    """Headers for the dedicated, non-redirecting Primo private account client."""
    headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"}
    if access_token:
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", access_token):
            raise AppError("library_login_required", "圖書館會話無效，請重新執行 login-library。")
        headers["Authorization"] = f"Bearer {access_token}"
    return headers


class LibraryAccountClient:
    """Read/renew client for the authenticated Primo VE personal account."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.vault = vault or SessionVault()
        self.timeout = timeout
        self._transport = transport
        self.rate_limiter = get_shared_rate_limiter(PRIMO_HOST, rpm=30)
        self.circuit_breaker = get_shared_circuit_breaker(PRIMO_HOST)

    def _build_client(self) -> httpx.Client:
        return self._build_client_for_record(self.vault.load())

    def _build_client_for_record(self, record: Any) -> httpx.Client:
        jar = (
            build_valid_cookies(record, allowed_hosts={PRIMO_HOST})
            if record is not None
            else httpx.Cookies()
        )
        if not jar.jar:
            raise AppError(
                "library_not_authenticated",
                "尚未登入圖書館個人帳戶（Primo VE），或會話已過期。",
                hint=(
                    "請在本機終端執行 `cityu-tronclass-mcp login-library`，"
                    "在開啟的瀏覽器視窗輸入學校帳號密碼完成圖書館登入。"
                ),
            )
        kwargs: dict[str, Any] = {
            "cookies": jar,
            "headers": _primo_headers(record.library_access_token),
            "timeout": self.timeout,
            "follow_redirects": False,
            "verify": build_ssl_context(),
            "trust_env": False,
        }
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        retry: bool = True,
        expected_session: str | None = None,
    ) -> tuple[Any, str]:
        url = f"{PRIMO_ACCOUNT_BASE}/{path.lstrip('/')}"
        ensure_allowed_url(url, allowed_hosts=PRIMO_ALLOWED_HOSTS, error_code="disallowed_library_host")
        merged_params = {"vid": PRIMO_VID, "lang": PRIMO_LANG}
        if params:
            merged_params.update({k: v for k, v in params.items() if v is not None})
        record = self.vault.load()
        # Check the exact record used to build this request, after token consumption.
        if expected_session is not None and session_identity_digest(record, PRIMO_HOST) != expected_session:
            raise AppError(
                "confirmation_mismatch", "圖書館會話已變更，未提交續借。", hint="請重新預覽並確認續借項目。"
            )
        with self._build_client_for_record(record) as client:
            sent_keys = collect_jar_keys(client.cookies)
            try:
                if method == "GET":
                    resp = request_get_with_retry(
                        client,
                        url,
                        params=merged_params,
                        rate_limiter=self.rate_limiter,
                        circuit_breaker=self.circuit_breaker,
                        record_403=False,
                    )
                else:
                    resp = request_post_with_retry(
                        client,
                        url,
                        params=merged_params,
                        json_body=json_body if json_body is not None else {},
                        headers={"Accept": "application/json", "Content-Type": "application/json"},
                        rate_limiter=self.rate_limiter,
                        circuit_breaker=self.circuit_breaker,
                        record_403=False,
                        max_retries=2 if retry else 0,
                    )
            except httpx.HTTPError as exc:
                if method == "POST" and not isinstance(exc, httpx.ConnectError):
                    raise AppError(
                        "library_renew_result_unknown",
                        "提交續借時連線中斷，無法確認圖書館是否已處理。",
                        hint="請先重新查詢目前借閱清單確認，勿立即重複續借。",
                    ) from exc
                raise AppError("network_error", f"連線至圖書館系統失敗：{type(exc).__name__}") from exc
            finally:
                if record is not None:
                    persist_cookie_jar_updates(
                        self.vault,
                        record,
                        client.cookies.jar,
                        sent_keys=sent_keys,
                    )

        if 300 <= resp.status_code < 400:
            location = str(resp.headers.get("location") or "")
            try:
                base_url = str(resp.url)
            except (RuntimeError, ValueError):
                base_url = ""
            loc_host = _safe_url_host(location, base_url=base_url)
            raise AppError(
                "library_login_required",
                "圖書館個人帳戶會話已過期，需要重新登入。",
                hint=(
                    "請執行 `cityu-tronclass-mcp login-library` 重新登入 Primo VE；"
                    f"重導向網域：{loc_host or '未提供'}"
                ),
            )
        if resp.status_code in (401, 403):
            raise AppError(
                "library_login_required",
                "圖書館個人帳戶會話已失效或權限不足。",
                hint="請執行 `cityu-tronclass-mcp login-library` 重新登入 Primo VE。",
            )
        if resp.status_code >= 400:
            if method == "POST" and resp.status_code in (502, 504):
                raise _renew_result_unknown_error(
                    f"圖書館續借服務暫時無法確認結果（HTTP {resp.status_code}），"
                    "本次續借可能已處理。"
                )
            raise AppError(
                "library_fetch_failed",
                f"圖書館系統回傳 HTTP {resp.status_code}。",
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            if method == "POST":
                raise _renew_result_unknown_error(
                    "圖書館續借回應不是有效 JSON，無法確認續借是否成功。"
                ) from exc
            raise AppError("invalid_json", "圖書館系統回傳非 JSON 資料。") from exc
        if not isinstance(payload, dict):
            if method == "POST":
                raise _renew_result_unknown_error(
                    "圖書館續借回應格式異常，無法確認續借是否成功。"
                )
            raise AppError(
                "unexpected_upstream_schema",
                "圖書館系統回傳格式異常（最外層不是 JSON 物件）。",
            )
        failed, error_code, error_message = _classify_primo_error(payload)
        if failed:
            if _primo_auth_failure(error_code, error_message):
                raise AppError(
                    "library_login_required",
                    "圖書館個人帳戶尚未登入或登入已失效。",
                    hint="請執行 `cityu-tronclass-mcp login-library` 重新登入 Primo VE。",
                )
            raise AppError(
                "library_request_failed",
                error_message or "圖書館系統拒絕了本次操作。",
            )
        found_data, data = _lookup_ci(payload, "data")
        if not found_data or not isinstance(data, dict):
            if method == "POST":
                raise _renew_result_unknown_error(
                    "圖書館續借回應缺少有效資料，無法確認續借是否成功。"
                )
            raise AppError(
                "unexpected_upstream_schema",
                "圖書館系統回傳格式異常（缺少 data 物件）。",
            )
        return payload, resp.url.path

    def get_loans(self, *, loan_type: str = "active", bulk: int = 50, offset: int = 1) -> dict[str, Any]:
        """Read current or historic Primo VE loans."""
        normalized = (loan_type or "active").strip().lower()
        if normalized not in {"active", "history"}:
            raise AppError("invalid_loan_type", "loan_type 僅支援 `active` 或 `history`。")
        safe_bulk = max(1, min(bulk, 100))
        safe_offset = max(1, offset)
        payload, path = self._request(
            "loans",
            params={
                "inst": PRIMO_INST,
                "type": normalized,
                "bulk": safe_bulk,
                "offset": safe_offset,
            },
        )
        _, data = _lookup_ci(payload, "data")
        found_loans, raw_loans = _lookup_ci(data, "loans") if isinstance(data, dict) else (False, None)
        loans_node = raw_loans if found_loans else data
        items_raw = _extract_items(data, ("loan", "loans"))
        loans = [loan for loan in (_format_loan(item) for item in items_raw) if loan]
        found_showmore, showmore = (
            _lookup_ci(loans_node, "showMore") if isinstance(loans_node, dict) else (False, None)
        )
        if not found_showmore and isinstance(loans_node, dict):
            found_showmore, showmore = _lookup_ci(loans_node, "hasMore")
        if not found_showmore and isinstance(data, dict) and data is not loans_node:
            for meta_key in ("showMore", "hasMore"):
                found_showmore, showmore = _lookup_ci(data, meta_key)
                if found_showmore:
                    break
        if isinstance(showmore, list):
            has_more = bool(showmore) and _primo_truthy(showmore[0])
        else:
            has_more = found_showmore and _primo_truthy(showmore)
        found_historic, historic_value = (
            _lookup_ci(loans_node, "historicLoans")
            if isinstance(loans_node, dict)
            else (False, None)
        )
        if not found_historic and isinstance(data, dict) and data is not loans_node:
            found_historic, historic_value = _lookup_ci(data, "historicLoans")
        historic_loans_available = found_historic and _primo_truthy(historic_value)
        raw_timezone: Any = (
            _pick_first(loans_node, "timezone") if isinstance(loans_node, dict) else ""
        )
        if raw_timezone in (None, "") and isinstance(data, dict) and data is not loans_node:
            raw_timezone = _pick_first(data, "timezone") or raw_timezone
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "loan_type": normalized,
            "count": len(loans),
            "has_more": has_more,
            "timezone": scrub_sensitive_fields(raw_timezone),
            "historic_loans_available": historic_loans_available,
            "has_alerts": _has_alerts_in(payload),
            "loans": loans,
            "source_path": path,
        }

    def _get_collection(
        self,
        endpoint: str,
        *,
        candidate_keys: tuple[str, ...],
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload, path = self._request(endpoint, params=params)
        _, data = _lookup_ci(payload, "data")
        items = _extract_items(data, candidate_keys)
        sanitized_items = [_sanitize_record(item) for item in items]
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "count": len(sanitized_items),
            "items": sanitized_items,
            "details": _sanitize_record(data),
            "has_alerts": _has_alerts_in(payload),
            "source_path": path,
        }

    def get_requests(self) -> dict[str, Any]:
        """Read active library requests."""
        result = self._get_collection(
            "requests",
            candidate_keys=("request", "requests"),
        )
        result["items"] = [_format_request(item) for item in (result.get("items") or [])]
        return result

    def get_fines(self) -> dict[str, Any]:
        """Read library fines."""
        result = self._get_collection("fines", candidate_keys=("fine", "fines"))
        fines = [_format_fine(item) for item in (result.get("items") or [])]
        result["items"] = fines
        # A summary may be the only balance supplied. Never add it to the details.
        details = result["details"]
        summary = _pick_first(details, "fines") if isinstance(details, dict) else None
        balance = None
        if isinstance(summary, dict):
            balance, _ = _resolve_fine_amount(summary)
            result["currency"] = _pick_first(summary, "currency")
        if balance is None:
            amounts = [
                fine["amount"] for fine in fines if isinstance(fine, dict) and fine["amount"] is not None
            ]
            balance = sum(amounts) if amounts else None
        result["total_fines"] = round(balance, 2) if balance is not None else None
        return result

    def get_blocks(self) -> dict[str, Any]:
        """Read library account blocks/messages."""
        return self._get_collection(
            "blocks_messages",
            candidate_keys=("blockmessage", "blocksmessages", "blocks", "messages"),
        )

    def get_counters(self) -> dict[str, Any]:
        """Read library account counters (loans/requests/fines counts)."""
        payload, path = self._request("counters")
        _, data = _lookup_ci(payload, "data")
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "counters": _sanitize_record(data),
            "source_path": path,
        }

    def get_account(
        self,
        *,
        section: str = "summary",
        loan_type: str = "active",
        bulk: int = 50,
        offset: int = 1,
    ) -> dict[str, Any]:
        """Return an account summary or a specific section (`loans`, `requests`, `fines`, `blocks`)."""
        normalized = (section or "summary").strip().lower()
        allowed = {"summary", "loans", "requests", "fines", "blocks", "all"}
        if normalized not in allowed:
            raise AppError(
                "invalid_section",
                f"不支援的圖書館帳戶區段：{section}",
                hint="請使用 summary、loans、requests、fines、blocks 或 all。",
            )
        output: dict[str, Any] = {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "section": normalized,
        }
        if normalized == "loans":
            output["loans"] = self.get_loans(loan_type=loan_type, bulk=bulk, offset=offset)
            return output
        if normalized == "requests":
            output["requests"] = self.get_requests()
            return output
        if normalized == "fines":
            output["fines"] = self.get_fines()
            return output
        if normalized == "blocks":
            output["blocks"] = self.get_blocks()
            return output

        output["counters"] = self.get_counters()
        if normalized in {"summary", "all"}:
            output["loans"] = self.get_loans(loan_type=loan_type, bulk=bulk, offset=offset)
        if normalized == "all":
            output["requests"] = self.get_requests()
            output["fines"] = self.get_fines()
            output["blocks"] = self.get_blocks()
        return output

    def _fetch_all_active_loans(self) -> list[dict[str, Any]]:
        """Fetch every active-loans page so renew_all previews cover the whole list."""
        collected: list[dict[str, Any]] = []
        seen_markers: set[tuple[str, ...]] = set()
        offset = 1
        max_pages = 50
        for _ in range(max_pages):
            page = self.get_loans(loan_type="active", bulk=100, offset=offset)
            page_loans = list(page.get("loans") or [])
            added = 0
            for loan in page_loans:
                if not isinstance(loan, dict):
                    continue
                marker_id = str(loan.get("loan_id") or "").strip()
                marker = (
                    (marker_id,)
                    if marker_id
                    else (
                        str(loan.get("title") or ""),
                        str(loan.get("due_date") or ""),
                        str(loan.get("loan_date") or ""),
                    )
                )
                if marker in seen_markers:
                    continue
                seen_markers.add(marker)
                collected.append(loan)
                added += 1
            if not page.get("has_more"):
                return collected
            if not page_loans or added == 0:
                raise AppError(
                    "library_renew_preview_incomplete",
                    "圖書館借閱清單分頁未完整取得，無法安全預覽全部續借項目，已拒絕續借。",
                    hint="請稍後重試；為避免誤續未預覽館藏，本次未提交任何續借。",
                )
            offset += 1
        raise AppError(
            "library_renew_preview_incomplete",
            "圖書館借閱清單超過安全分頁上限，無法完整預覽全部續借項目，已拒絕續借。",
            hint="請先分批手動續借，或稍後再試。",
        )

    def _find_active_loan(self, loan_id: str) -> dict[str, Any] | None:
        """Search active-loans pages for one loan, stopping as soon as it is found."""
        target_id = _normalize_loan_id(loan_id)
        if not target_id:
            return None
        seen_markers: set[tuple[str, str, str, str]] = set()
        offset = 1
        max_pages = 50
        for _ in range(max_pages):
            page = self.get_loans(loan_type="active", bulk=100, offset=offset)
            page_loans = [loan for loan in (page.get("loans") or []) if isinstance(loan, dict)]
            target = next(
                (loan for loan in page_loans if _extract_loan_id(loan) == target_id),
                None,
            )
            if target is not None:
                return target
            if not page.get("has_more"):
                return None
            added = 0
            for loan in page_loans:
                marker = (
                    str(loan.get("loan_id") or "").strip(),
                    str(loan.get("title") or ""),
                    str(loan.get("due_date") or ""),
                    str(loan.get("loan_date") or ""),
                )
                if marker in seen_markers:
                    continue
                seen_markers.add(marker)
                added += 1
            if not page_loans or added == 0:
                raise AppError(
                    "library_renew_preview_incomplete",
                    "圖書館借閱清單分頁未完整取得，無法確認目標借閱項目是否存在，已拒絕續借。",
                    hint="請稍後重試；本次尚未提交任何續借。",
                )
            offset += 1
        raise AppError(
            "library_renew_preview_incomplete",
            "圖書館借閱清單超過安全分頁上限，無法確認目標借閱項目是否存在，已拒絕續借。",
            hint="請稍後重試；本次尚未提交任何續借。",
        )

    def renew_loans(
        self,
        *,
        loan_id: str = "",
        renew_all: bool = False,
        submit: bool = True,
        expected_loan_ids: list[str] | None = None,
        expected_session: str | None = None,
    ) -> dict[str, Any]:
        """Renew one loan or all renewable loans without automatic retries.

        Batch submissions require the confirmed preview's IDs in expected_loan_ids.
        Only the caller knows which loans were approved, as Primo takes no ID list.
        """
        cleaned_id = _normalize_loan_id(loan_id)
        if renew_all and cleaned_id:
            raise AppError("invalid_input", "請勿同時提供 loan_id 與 renew_all。")
        if not renew_all and not cleaned_id:
            raise AppError(
                "invalid_input",
                "請提供要續借的 loan_id，或設定 renew_all=true 續借全部可續借項目。",
            )
        if not submit:
            if renew_all:
                loans = self._fetch_all_active_loans()
                targets = [loan for loan in loans if loan.get("can_renew")]
                if not targets:
                    raise AppError("no_renewable_loans", "目前沒有可續借的館藏。")
                if any(not _extract_loan_id(loan) for loan in targets):
                    raise AppError(
                        "library_renew_preview_incomplete",
                        "圖書館回傳的可續借項目缺少 loan_id，無法綁定續借範圍，已拒絕續借。",
                        hint="請稍後重試；為避免誤續未預覽館藏，本次未提交任何續借。",
                    )
                action = "renew_all"
            else:
                target = self._find_active_loan(cleaned_id)
                if target is None:
                    raise AppError("loan_not_found", f"找不到借閱項目：{cleaned_id}")
                if not target.get("can_renew"):
                    raise AppError("loan_not_renewable", "此借閱項目目前不可續借。")
                targets = [target]
                action = "renew_one"
            return {
                "ok": True,
                "status": "preview",
                "action": action,
                "loan_id": cleaned_id,
                "fetched_at": datetime.now(UTC).isoformat(),
                "loans": targets,
                "submitted": False,
                "message": "已核對目前借閱狀態，尚未提交續借；請向使用者確認後再提供確認令牌提交。",
            }
        if renew_all:
            confirmed_ids = {_normalize_loan_id(value) for value in expected_loan_ids or ()}
            if not confirmed_ids or "" in confirmed_ids:
                raise AppError(
                    "library_renew_preview_incomplete",
                    "缺少已確認的完整借閱編號清單，未提交全部續借請求。",
                    hint="請先預覽並確認全部可續借項目。",
                )
            payload, path = self._request(
                "renew_all_loans",
                method="POST",
                json_body={"lang": PRIMO_LANG},
                retry=False,
                expected_session=expected_session,
            )
            action = "renew_all"
        else:
            payload, path = self._request(
                "renew_loans",
                method="POST",
                json_body={"id": cleaned_id, "lang": PRIMO_LANG},
                retry=False,
                expected_session=expected_session,
            )
            action = "renew_one"
        _, data = _lookup_ci(payload, "data")
        items_raw = _extract_items(data, ("loan", "loans"))
        renewed_items = [_format_loan(item) for item in items_raw]
        if renew_all:
            _validate_batch_receipt(renewed_items, confirmed_ids)
            scoped_items = renewed_items
        else:
            scoped_items = [
                loan for loan in renewed_items if _extract_loan_id(loan) == cleaned_id
            ]
            if not scoped_items:
                raise AppError(
                    "library_renew_result_unknown",
                    f"續借回應中找不到目標借閱項目（{cleaned_id}），無法確認續借結果。",
                    hint="請先重新查詢目前借閱清單確認狀態，勿立即重複續借。",
                )
        renewed_ok = [
            loan
            for loan in scoped_items
            if _primo_renewal_succeeded(loan["renewed"])
        ]
        not_renewed_count = len(scoped_items) - len(renewed_ok)
        return {
            "ok": True,
            "action": action,
            "loan_id": cleaned_id,
            "fetched_at": datetime.now(UTC).isoformat(),
            "renewed_count": len(renewed_ok),
            "not_renewed_count": not_renewed_count,
            "all_renewed": not_renewed_count == 0 and bool(scoped_items),
            "loans": scoped_items,
            "details": _sanitize_record(data),
            "source_path": path,
            "message": (
                "已提交全部續借請求；"
                + (
                    "全部項目續借成功。"
                    if not not_renewed_count and scoped_items
                    else f"其中 {len(renewed_ok)} 項續借成功、{not_renewed_count} 項未成功。"
                )
                if renew_all
                else (
                    "續借成功。"
                    if renewed_ok
                    else "已提交續借請求，但圖書館未核准續借；請查看 renewed 欄位。"
                )
            ),
        }
