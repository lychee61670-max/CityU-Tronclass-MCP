"""Read-only TronClass API client for City University of Macau."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from .attendance import build_course_attendance
from .config import APPS_PANEL_BASE_URL, TRONCLASS_HOST
from .errors import AppError
from .http_client import TronClassHttpClient, build_valid_cookies
from .privacy import html_to_plain_text, normalize_key_name, sanitize_path_identifiers, scrub_private_text
from .privacy import scrub_sensitive_fields as _scrub_sensitive_fields

LOAD_APPS_UID_RE = re.compile(r"loadApps\([^,]+,\s*[^,]+,\s*['\"]([^'\"]+)['\"]")
INTERNAL_USER_ID_RE = re.compile(
    r"<script\b[^>]*>(?:(?!</script\s*>).)*?\bglobalData\b\s*=\s*\{"
    r"(?:(?!</script\s*>).)*?(?:\"user\"|'user'|\buser\b)\s*:\s*\{"
    r"(?:(?!</script\s*>).)*?(?:\"id\"|'id'|\bid\b)\s*:\s*['\"]?(\d+)",
    re.DOTALL | re.IGNORECASE,
)
SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.DOTALL | re.IGNORECASE)
GLOBAL_DATA_ASSIGN_RE = re.compile(
    r"(?<![\w$.])(?:window\s*\.\s*)?\bglobalData\b(?![\w$])\s*=(?![=>])"
)
_JS_STATEMENT_KEYWORD_RE = re.compile(
    r"(?:var|let|const|function|class|if|for|while|return)\b"
)
_JS_IDENTIFIER_ASSIGNMENT_RE = re.compile(r"[A-Za-z_$][\w$]*\s*=(?![=>])")
ROLLCALL_SAFE_FIELDS = (
    "rollcall_id",
    "id",
    "course_id",
    "course_name",
    "course_code",
    "title",
    "name",
    "status",
    "is_active",
    "active",
    "start_time",
    "started_at",
    "started_time",
    "start_at",
    "end_time",
    "ended_at",
    "created_at",
    "updated_at",
)
USER_PROFILE_SAFE_FIELDS = frozenset(
    {
        "college",
        "created_at",
        "department",
        "departments",
        "faculty",
        "institution",
        "is_active",
        "is_student",
        "is_teacher",
        "language",
        "last_login_at",
        "locale",
        "org",
        "organization",
        "role",
        "roles",
        "school",
        "status",
        "theme",
        "time_zone",
        "timezone",
        "updated_at",
    }
)
ROLLCALL_SAFE_COURSE_FIELDS = ("id", "course_id", "name", "course_name", "code", "course_code")
DEFAULT_APP_CACHE_TTL_SECONDS = 1800
ATTENDANCE_PAGE_SIZE = 100
MAX_ATTENDANCE_PAGE_SIZE = 100
MAX_ATTENDANCE_PAGES = 1000
MAX_ATTENDANCE_RECORDS = 5000
COURSES_PAGE_SIZE = 100
MAX_COURSES_PAGE_SIZE = 100
MAX_COURSES_PAGES = 100
MAX_COURSES_ITEMS = 5000
DISCUSSION_CATEGORY_FIELDS = (
    "id,title,activity(id,sort,module_id,syllabus_id,start_time,end_time,is_started,is_closed,"
    "data,can_show_score,score_percentage,title,prerequisites,submit_by_group,group_set_id,"
    "group_set_name,imported_from,completion_criterion_key,published,is_in_progress,"
    "completion_criterion,score_item_group_id,score_item_scored),referrer_type"
)
DISCUSSION_TOPIC_FIELDS = (
    "id,title,created_by(id,name,nickname,comment),group_id,created_at,updated_at,content,"
    "read_replies(reply_id),reply_count,unread_reply_count,like_count,current_user_read,"
    "current_user_liked,in_common_category,enrollments(roles,aliases),has_matched_replies,uploads"
)
DISCUSSION_TOPIC_DETAIL_FIELDS = (
    "id,title,created_by(id,name,nickname,avatar_big_url),created_at,updated_at,content,"
    "category_id,read_replies(reply_id),reply_count,unread_reply_count,group_id,like_count,"
    "current_user_liked,in_common_category,uploads,enrollments({},roles,aliases)"
)
LEARNING_METRIC_FIELDS = (
    "attendance",
    "classroom_count",
    "classroom_percentage",
    "complete_bulletin_count",
    "complete_courseware_count",
    "complete_homework_count",
    "complete_interaction_count",
    "exam_percentage",
    "feedback_count",
    "feedback_percentage",
    "forum_percentage",
    "group_rollcall_count",
    "group_rollcall_percentage",
    "homework_percentage",
    "interaction_percentage",
    "performance_rank",
    "race_answer_count",
    "race_answer_percentage",
    "rollcall",
    "should_participated_interaction_count",
    "should_submitted_exam_count",
    "should_submitted_forum_count",
    "should_submitted_homework_count",
    "should_viewed_bulletin_count",
    "should_viewed_courseware_count",
    "submission",
    "vote_count",
    "vote_percentage",
)
VIDEO_VISIT_SAFE_FIELDS = (
    "video_id",
    "id",
    "video_name",
    "title",
    "courseware_id",
    "material_id",
    "duration",
    "watched",
    "watch_time",
    "watch_count",
    "progress",
    "progress_percentage",
    "completed",
    "is_completed",
    "last_viewed_at",
    "last_view_time",
    "created_at",
    "updated_at",
)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _safe_urlparse(value: str) -> Any | None:
    if not value:
        return None
    try:
        return urlparse(value)
    except ValueError:
        return None


def _ensure_dict(data: Any, context: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AppError(
            "unexpected_upstream_schema",
            f"TronClass {context} 回傳非預期的資料結構（{type(data).__name__}）。",
        )
    return data


def _declared_page_count(
    payload: dict[str, Any],
    *,
    requested_page_size: int | None = None,
    page_records: list[Any] | None = None,
) -> int:
    raw_pages = payload.get("pages")
    if raw_pages is None:
        raw_pages = payload.get("total_pages")
    if raw_pages is not None:
        return max(1, _optional_nonnegative_int(raw_pages) or 1)

    total = _optional_nonnegative_int(payload.get("total"))
    if total is None or total <= 0:
        return 1
    effective_page_size = _effective_page_size(
        payload,
        requested_page_size=requested_page_size,
        page_records=page_records,
    )
    return max(1, (total + effective_page_size - 1) // effective_page_size)


def _optional_nonnegative_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, float):
        if not value.is_integer():
            return None
        parsed = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text.isascii() or not text.isdigit():
            return None
        try:
            parsed = int(text)
        except ValueError:  # Python bounds conversions of very long numeric strings.
            return None
    else:
        return None
    return parsed if parsed >= 0 else None


def _single_response_complete(payload: dict[str, Any], rows: list[Any]) -> bool:
    """Reject evidence of missing rows even on endpoints that usually return a single list."""
    if any(not isinstance(row, dict) for row in rows):
        return False
    for meta in (payload, payload.get("meta") or {}, payload.get("pagination") or {}):
        if not isinstance(meta, dict):
            return False
        for name in ("total", "total_count", "totalCount"):
            if name in meta and _optional_nonnegative_int(meta[name]) != len(rows):
                return False
        for name in ("pages", "total_pages", "totalPages", "page"):
            if name in meta and _optional_nonnegative_int(meta[name]) not in ({0, 1} if not rows else {1}):
                return False
        for name in ("has_more", "hasMore", "truncated", "next_page", "nextPage"):
            if meta.get(name) not in (None, "", False, "0", "false"):
                return False
    return True


def _declared_page_size(payload: dict[str, Any]) -> int | None:
    for key in ("page_size", "pageSize"):
        declared = _optional_nonnegative_int(payload.get(key))
        if declared is not None and declared > 0:
            return declared
    return None


def _verified_course_id(requested: int, *sources: dict[str, Any]) -> int | None:
    """Only attribute a result to a course when the response supplies its ID."""
    verified = None
    for source in sources:
        course_id = _optional_nonnegative_int(source.get("course_id"))
        if not course_id:
            continue
        if course_id != requested:
            raise AppError("course_mismatch", "TronClass 回傳的課程與指定課程不一致，請核對課程及活動或分類 ID。")
        verified = course_id
    return verified


def _effective_page_size(
    payload: dict[str, Any],
    *,
    requested_page_size: int | None = None,
    page_records: list[Any] | None = None,
) -> int:
    declared = _declared_page_size(payload)
    if declared is not None:
        total = _optional_nonnegative_int(payload.get("total"))
        observed = len(page_records) if isinstance(page_records, list) else 0
        if total is not None and 0 < observed < total:
            return observed
        return declared
    if requested_page_size is not None and requested_page_size > 0:
        if page_records is not None and 0 < len(page_records) < requested_page_size:
            return len(page_records)
        return requested_page_size
    if page_records is not None and len(page_records) > 0:
        return len(page_records)
    return 1


def _rollcall_record_identity(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    for key in ("rollcall_id", "student_rollcall_id", "id"):
        if key not in item:
            continue
        value = item.get(key)
        if value is None or isinstance(value, bool):
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _dedupe_rollcall_records(records: list[Any]) -> list[Any]:
    seen: set[str] = set()
    deduped: list[Any] = []
    for item in records:
        identity = _rollcall_record_identity(item)
        if identity is not None:
            if identity in seen:
                continue
            seen.add(identity)
        deduped.append(item)
    return deduped


def _course_record_identity(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    for key in ("id", "course_id"):
        if key not in item:
            continue
        value = item.get(key)
        if value is None or isinstance(value, bool):
            continue
        text = str(value).strip()
        if text:
            return text
    return None


def _declared_course_page_count(
    payload: dict[str, Any],
    requested_page_size: int,
    page_records: list[Any],
) -> int:
    if payload.get("pages") is not None or payload.get("total_pages") is not None:
        return _declared_page_count(payload)
    total = _optional_nonnegative_int(payload.get("total"))
    if total is None or total <= 0:
        return 1
    if total <= len(page_records):
        return 1
    effective_page_size = _effective_page_size(
        payload,
        requested_page_size=requested_page_size,
        page_records=page_records,
    )
    return max(1, (total + effective_page_size - 1) // effective_page_size)


def _sanitize_rollcall(item: Any) -> dict[str, Any]:
    """Return only non-signin metadata from a TronClass active rollcall row."""
    if not isinstance(item, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key in ROLLCALL_SAFE_FIELDS:
        if key in item:
            cleaned[key] = _scrub_sensitive_fields(item[key])
    course = item.get("course")
    if isinstance(course, dict):
        safe_course = {
            k: _scrub_sensitive_fields(course[k])
            for k in ROLLCALL_SAFE_COURSE_FIELDS
            if k in course
        }
        if safe_course:
            cleaned["course"] = safe_course
    return cleaned


def _checked_listing(
    data: Any, context: str, *, course_id: int | None = None, course_detail: bool = False
) -> dict[str, Any]:
    """A successful HTTP status can still carry a rejection or an empty envelope."""
    from .auth import _payload_indicates_error

    payload = _ensure_dict(data, context)
    # A course's own "code" can be a numeric catalog identifier, not an
    # HTTP response code. Explicit success and error flags still apply.
    if _payload_indicates_error(payload, identity_context=course_detail):
        raise AppError("upstream_error", f"TronClass {context}回傳錯誤，無法核對資料。")
    if course_id is not None:
        _verified_course_id(course_id, payload)
        if course_detail and "id" in payload and _optional_nonnegative_int(payload["id"]) != course_id:
            raise AppError("course_mismatch", "TronClass 回傳的課程詳情與指定課程不一致。")
    return payload


def _discussion_id(value: Any) -> int:
    parsed = _optional_nonnegative_int(value)
    if not parsed:
        raise AppError("unexpected_upstream_schema", "TronClass 討論識別碼格式有誤。")
    return parsed


def _discussion_metadata(
    sources: tuple[dict[str, Any], ...], keys: tuple[str, ...], label: str, gaps: list[str]
) -> int | None:
    """Keep pagination and association metadata scalar and consistent across aliases."""
    values = {
        _optional_nonnegative_int(source[key])
        for source in sources
        for key in keys
        if source.get(key) is not None
    }
    if None in values:
        gaps.append(f"invalid_{label}")
        values.discard(None)
    if len(values) > 1:
        gaps.append(f"conflicting_{label}")
        return None
    return next(iter(values), None)


def _page_continuation(sources: tuple[dict[str, Any], ...], gaps: list[str]) -> bool | None:
    """Check continuation hints without using a string's Python truth value."""
    flags: set[bool] = set()
    for source in sources:
        for key in ("has_more", "hasMore"):
            value = source.get(key)
            if value is None:
                continue
            flag = str(value).strip().casefold()
            if flag in {"true", "1", "false", "0"}:
                flags.add(flag in {"true", "1"})
            elif "invalid_has_more" not in gaps:
                gaps.append("invalid_has_more")
    if len(flags) > 1:
        gaps.append("conflicting_has_more")
        return None
    return next(iter(flags), None)


def _course_page_consistent(
    payload: dict[str, Any], page: int, pages: int, row_count: int, totals: set[int]
) -> bool:
    """Validate every page without extending the fetch based on untrusted hints."""
    sources = [payload]
    for key in ("meta", "pagination"):
        if key in payload:
            if not isinstance(payload[key], dict):
                return False
            sources.append(payload[key])
    gaps: list[str] = []
    more = _page_continuation(tuple(sources), gaps)
    if gaps or (more is not None and more != (page < pages)):
        return False
    for source in sources:
        for key in ("page", "current_page", "currentPage"):
            if key in source and _optional_nonnegative_int(source[key]) != page:
                return False
        for key in ("pages", "total_pages", "totalPages"):
            if key in source:
                count = _optional_nonnegative_int(source[key])
                if count != pages and not (count == 0 and page == pages == 1 and not row_count):
                    return False
        for key in ("total", "total_count", "totalCount"):
            if key in source:
                total = _optional_nonnegative_int(source[key])
                if total is None:
                    return False
                totals.add(total)
        for key in ("page_size", "pageSize"):
            if key in source and (_optional_nonnegative_int(source[key]) or 0) < max(row_count, 1):
                return False
        if source.get("truncated") not in (None, False, "", "false", "0"):
            return False
        for key in ("next_page", "nextPage"):
            if key not in source:
                continue
            value = source[key]
            if page < pages:
                if _optional_nonnegative_int(value) != page + 1:
                    return False
            elif value not in (None, False, "", "false", "0"):
                return False
    return len(totals) <= 1


def _check_topic_id(item: dict[str, Any], requested: int) -> None:
    if "topic_id" in item and _discussion_id(item["topic_id"]) != requested:
        raise AppError("topic_mismatch", "TronClass 回傳的主題或回覆與指定主題不一致。")


def _discussion_deleted(item: dict[str, Any]) -> bool:
    return any(
        value == 1 or (isinstance(value, str) and value.strip().casefold() in {"true", "1", "yes"})
        for value in (item.get("is_deleted"), item.get("deleted"))
    )


def _discussion_fields(item: dict[str, Any], *, topic: bool) -> dict[str, Any]:
    """Copy only supported scalar values, rejecting embedded identity objects."""
    output: dict[str, Any] = {}
    numeric = ("like_count",)
    flags = ("is_deleted",)
    if topic:
        numeric += ("group_id", "activity_id", "category_id", "reply_count", "unread_reply_count")
        flags += ("has_matched_replies", "is_pinned", "is_essence", "is_closed")
    else:
        numeric += ("topic_id",)
    for key in numeric:
        if key in item:
            output[key] = _optional_nonnegative_int(item[key])
    for key in flags:
        if isinstance(item.get(key), bool):
            output[key] = item[key]
    for key in ("created_at", "updated_at"):
        value = item.get(key)
        if isinstance(value, str):
            output[key] = scrub_private_text(value[:100])
        elif type(value) in (float, int):
            output[key] = value
    text_fields = ("title", "content") if topic else ("content",)
    for key in text_fields:
        if isinstance(item.get(key), str):
            output[key] = scrub_private_text(html_to_plain_text(item[key], max_chars=4000))
    if isinstance(item.get("uploads"), list):
        output["attachment_count"] = len(item["uploads"])
    return output


def _sanitize_discussion_topic(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    output: dict[str, Any] = {}
    if "id" in item or "topic_id" in item:
        output["topic_id"] = _discussion_id(item.get("id", item.get("topic_id")))
        _check_topic_id(item, output["topic_id"])
    if _discussion_deleted(item):
        return {**output, "is_deleted": True}
    output.update(_discussion_fields(item, topic=True))
    return output


def _sanitize_discussion_reply(
    item: Any, *, topic_id: int, gaps: list[str], depth: int = 0
) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    _check_topic_id(item, topic_id)
    output: dict[str, Any] = {}
    if item.get("id") is not None:
        output["reply_id"] = _discussion_id(item["id"])
    if _discussion_deleted(item):
        return {**output, "is_deleted": True}
    output.update(_discussion_fields(item, topic=False))
    comments = item.get("comments")
    if isinstance(comments, list) and comments and depth >= 2:
        gaps.append("truncated_comments")
        output["comments"] = []
    elif isinstance(comments, list):
        output["comments"] = [
            entry
            for entry in (
                _sanitize_discussion_reply(comment, topic_id=topic_id, gaps=gaps, depth=depth + 1)
                for comment in comments
            )
            if entry
        ]
        if len(output["comments"]) != len(comments):
            gaps.append("invalid_comment")
    elif comments is not None:
        gaps.append("invalid_comment")
    return output


def _select_learning_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: _scrub_sensitive_fields(raw[key])
        for key in LEARNING_METRIC_FIELDS
        if key in raw
    }


def _extract_group_list(data: Any) -> list[Any]:
    """Return the first list-valued groups field, tolerating explicit ``null`` values."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in ("application_groups", "groups"):
        candidate = data.get(key)
        if isinstance(candidate, list):
            return candidate
    for candidate in data.values():
        if isinstance(candidate, list):
            return candidate
    return []


def _skip_js_string(source: str, start: int) -> int:
    quote = source[start]
    index = start + 1
    length = len(source)
    while index < length:
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return length


_JS_REGEX_PREFIX_CHARS = frozenset("=([{,;:?&|!+-*%^~<>")
_JS_REGEX_PREFIX_KEYWORDS = frozenset(
    {
        "await",
        "case",
        "delete",
        "do",
        "else",
        "in",
        "instanceof",
        "new",
        "of",
        "return",
        "throw",
        "typeof",
        "void",
        "yield",
    }
)


def _js_regex_allowed(source: str, start: int) -> bool:
    """Return whether a ``/`` at ``start`` begins a regex literal rather than division."""
    index = start - 1
    while index >= 0:
        if source[index].isspace():
            index -= 1
            continue
        if index > 0 and source[index - 1 : index + 1] == "*/":
            opening = source.rfind("/*", 0, index - 1)
            if opening >= 0:
                index = opening - 1
                continue
        break
    if index < 0:
        return True
    char = source[index]
    if char.isalnum() or char in "_$":
        end = index + 1
        while index >= 0 and (source[index].isalnum() or source[index] in "_$"):
            index -= 1
        return source[index + 1 : end] in _JS_REGEX_PREFIX_KEYWORDS
    if char in "+-" and index > 0 and source[index - 1] == char:
        return False
    return char in _JS_REGEX_PREFIX_CHARS


def _skip_js_regex_literal(source: str, start: int) -> int | None:
    """Return the end offset of a regex literal at ``start``, or ``None`` for division."""
    if start >= len(source) or source[start] != "/" or not _js_regex_allowed(source, start):
        return None
    index = start + 1
    length = len(source)
    in_class = False
    while index < length:
        char = source[index]
        if char in "\r\n":
            return None
        if char == "\\":
            index += 2
            continue
        if in_class:
            if char == "]":
                in_class = False
        elif char == "[":
            in_class = True
        elif char == "/":
            index += 1
            while index < length and (source[index].isalnum() or source[index] in "_$"):
                index += 1
            return index
        index += 1
    return None


def _skip_js_comment(source: str, start: int) -> int | None:
    if source.startswith("//", start):
        newline = source.find("\n", start + 2)
        return len(source) if newline < 0 else newline + 1
    if source.startswith("/*", start):
        closing = source.find("*/", start + 2)
        return len(source) if closing < 0 else closing + 2
    return None


def _skip_js_whitespace_and_comments(source: str, start: int) -> int:
    length = len(source)
    index = start
    while index < length:
        if source[index].isspace():
            index += 1
            continue
        comment_end = _skip_js_comment(source, index)
        if comment_end is not None:
            index = comment_end
            continue
        break
    return index


def _mask_js_comments_and_strings(source: str) -> str:
    """Replace JS comments/strings with spaces while preserving source offsets."""
    chars = list(source)
    index = 0
    length = len(source)
    while index < length:
        comment_end = _skip_js_comment(source, index)
        if comment_end is not None:
            for pos in range(index, comment_end):
                if chars[pos] not in "\r\n":
                    chars[pos] = " "
            index = comment_end
            continue
        if source[index] in "\"'`":
            end = max(_skip_js_string(source, index), index + 1)
            for pos in range(index, min(end, length)):
                if chars[pos] not in "\r\n":
                    chars[pos] = " "
            index = end
            continue
        regex_end = _skip_js_regex_literal(source, index)
        if regex_end is not None:
            for pos in range(index, min(regex_end, length)):
                if chars[pos] not in "\r\n":
                    chars[pos] = " "
            index = regex_end
            continue
        index += 1
    return "".join(chars)


def _strip_js_comments(source: str) -> str:
    parts: list[str] = []
    index = 0
    length = len(source)
    while index < length:
        comment_end = _skip_js_comment(source, index)
        if comment_end is not None:
            parts.append(" ")
            index = comment_end
            continue
        if source[index] in "\"'`":
            end = max(_skip_js_string(source, index), index + 1)
            parts.append(source[index:end])
            index = end
            continue
        regex_end = _skip_js_regex_literal(source, index)
        if regex_end is not None:
            parts.append(source[index:regex_end])
            index = regex_end
            continue
        parts.append(source[index])
        index += 1
    return "".join(parts).strip()


def _skip_js_value(source: str, start: int) -> int:
    length = len(source)
    index = start
    pairs = {"{": "}", "[": "]", "(": ")"}
    stack: list[str] = []
    while index < length:
        comment_end = _skip_js_comment(source, index)
        if comment_end is not None:
            index = comment_end
            continue
        char = source[index]
        if char in "\"'`":
            index = _skip_js_string(source, index)
            continue
        regex_end = _skip_js_regex_literal(source, index)
        if regex_end is not None:
            index = regex_end
            continue
        if not stack and char in ",}":
            return index
        if char in pairs:
            stack.append(pairs[char])
            index += 1
            continue
        if stack and char == stack[-1]:
            stack.pop()
        index += 1
    return index


def _js_object_bounds(source: str, open_index: int) -> tuple[int, int] | None:
    if open_index >= len(source) or source[open_index] != "{":
        return None
    depth = 0
    index = open_index
    length = len(source)
    while index < length:
        comment_end = _skip_js_comment(source, index)
        if comment_end is not None:
            index = comment_end
            continue
        char = source[index]
        if char in "\"'`":
            index = _skip_js_string(source, index)
            continue
        regex_end = _skip_js_regex_literal(source, index)
        if regex_end is not None:
            index = regex_end
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return open_index + 1, index
        index += 1
    return None


def _extract_balanced_js_object(source: str, open_index: int) -> str | None:
    bounds = _js_object_bounds(source, open_index)
    if bounds is None:
        return None
    return source[bounds[0] : bounds[1]]


def _iter_js_object_bodies(source: str) -> list[str]:
    """Return top-level object literal bodies in an expression, skipping nested literals."""
    bodies: list[str] = []
    index = 0
    length = len(source)
    while index < length:
        comment_end = _skip_js_comment(source, index)
        if comment_end is not None:
            index = comment_end
            continue
        char = source[index]
        if char in "\"'`":
            index = max(_skip_js_string(source, index), index + 1)
            continue
        regex_end = _skip_js_regex_literal(source, index)
        if regex_end is not None:
            index = regex_end
            continue
        if char == "{":
            bounds = _js_object_bounds(source, index)
            if bounds is None:
                break
            bodies.append(source[bounds[0] : bounds[1]])
            index = bounds[1] + 1
            continue
        index += 1
    return bodies


def _extract_js_assignment_rhs(source: str, start: int) -> str:
    index = _skip_js_whitespace_and_comments(source, start)
    if index >= len(source):
        return ""
    if source[index] == "{":
        bounds = _js_object_bounds(source, index)
        if bounds is None:
            return source[index:]
        return source[index : bounds[1] + 1]

    pairs = {"{": "}", "[": "]", "(": ")"}
    stack: list[str] = []
    begin = index
    length = len(source)
    while index < length:
        if not stack and source[index] in "\r\n":
            next_index = _skip_js_whitespace_and_comments(source, index + 1)
            if (
                _JS_STATEMENT_KEYWORD_RE.match(source, next_index)
                or _JS_IDENTIFIER_ASSIGNMENT_RE.match(source, next_index)
            ):
                break
            index += 1
            continue
        comment_end = _skip_js_comment(source, index)
        if comment_end is not None:
            if not stack and any(char in "\r\n" for char in source[index:comment_end]):
                next_index = _skip_js_whitespace_and_comments(source, comment_end)
                if (
                    _JS_STATEMENT_KEYWORD_RE.match(source, next_index)
                    or _JS_IDENTIFIER_ASSIGNMENT_RE.match(source, next_index)
                ):
                    break
            index = comment_end
            continue
        char = source[index]
        if char in "\"'`":
            index = _skip_js_string(source, index)
            continue
        regex_end = _skip_js_regex_literal(source, index)
        if regex_end is not None:
            index = regex_end
            continue
        if not stack and char in ";}":
            break
        if char in pairs:
            stack.append(pairs[char])
            index += 1
            continue
        if stack and char == stack[-1]:
            stack.pop()
        index += 1
    return source[begin:index].strip()


def _iter_js_object_members(body: str) -> list[tuple[str, str]]:
    members: list[tuple[str, str]] = []
    index = 0
    length = len(body)
    while index < length:
        index = _skip_js_whitespace_and_comments(body, index)
        if index < length and body[index] == ",":
            index += 1
            continue
        if index >= length:
            break
        key: str | None = None
        if body[index] in "\"'`":
            quote = body[index]
            end = _skip_js_string(body, index)
            if end > index + 1 and end <= length and body[end - 1] == quote:
                key = body[index + 1 : end - 1]
            else:
                key = body[index + 1 : end]
            index = end
        else:
            match = re.match(r"[A-Za-z_$][\w$]*", body[index:])
            if not match:
                next_index = _skip_js_value(body, index)
                index = max(next_index, index + 1)
                continue
            key = match.group(0)
            index += len(key)
        index = _skip_js_whitespace_and_comments(body, index)
        if index >= length or body[index] != ":":
            next_index = _skip_js_value(body, index)
            index = max(next_index, index + 1)
            continue
        index += 1
        index = _skip_js_whitespace_and_comments(body, index)
        value_start = index
        value_end = _skip_js_value(body, index)
        members.append((key, body[value_start:value_end].strip()))
        index = max(value_end, value_start + 1)
    return members


def _parse_user_id_value(raw_value: str) -> str | None:
    cleaned = _strip_js_comments(raw_value).strip()
    raw_id = cleaned.strip("\"'`").strip()
    if raw_id.isascii() and raw_id.isdigit() and int(raw_id) > 0:
        return raw_id
    return None


def _extract_user_id_from_value(raw_value: str) -> tuple[bool, str | None]:
    cleaned = _strip_js_comments(raw_value).strip()
    if not cleaned:
        return True, None
    if cleaned.startswith("{"):
        bounds = _js_object_bounds(cleaned, 0)
        if bounds is None:
            return True, None
        body = cleaned[bounds[0] : bounds[1]]
        for user_key, user_value in _iter_js_object_members(body):
            if user_key == "id":
                return True, _parse_user_id_value(user_value)
        return True, None

    for body in _iter_js_object_bodies(cleaned):
        for user_key, user_value in _iter_js_object_members(body):
            if user_key != "id":
                continue
            parsed = _parse_user_id_value(user_value)
            if parsed is not None:
                return True, parsed
    return True, None


def _extract_global_user_id(html_text: str) -> tuple[bool, str | None]:
    """Return ``(globalData.user present, numeric id)`` from a single script block."""
    user_found = False
    for block_match in SCRIPT_BLOCK_RE.finditer(html_text or ""):
        script = block_match.group(1)
        masked = _mask_js_comments_and_strings(script)
        for assignment in GLOBAL_DATA_ASSIGN_RE.finditer(masked):
            rhs = _extract_js_assignment_rhs(script, assignment.end())
            if not rhs:
                continue
            for global_body in _iter_js_object_bodies(rhs):
                for key, value in _iter_js_object_members(global_body):
                    if key != "user":
                        continue
                    user_found = True
                    _, parsed_id = _extract_user_id_from_value(value)
                    if parsed_id is not None:
                        return True, parsed_id
    return user_found, None


class TronClassClient:
    """High-level read-only wrapper over CityU TronClass REST endpoints."""

    def __init__(
        self,
        http_client: TronClassHttpClient,
        *,
        app_cache_ttl_seconds: int = DEFAULT_APP_CACHE_TTL_SECONDS,
    ) -> None:
        self.http = http_client
        self._app_cache_ttl = max(0, app_cache_ttl_seconds)
        self._cache_lock = threading.Lock()
        self._cached_uid: tuple[str, float, Any] | None = None
        self._cached_internal_uid: tuple[str, float, Any] | None = None
        self._cached_permissions: tuple[Any, str, float, Any] | None = None
        self._announcement_page_sizes: dict[tuple[Any, int], int] = {}

    def _session_cache_key(self) -> Any:
        vault = getattr(self.http, "vault", None)
        if vault is None:
            return None
        try:
            record = vault.load()
        except Exception:
            return None
        if record is None:
            return None
        # Use the same expiry, ASCII and domain-scope rules as outgoing requests.
        cookies = list(build_valid_cookies(record, allowed_hosts={TRONCLASS_HOST}).jar)
        state = getattr(vault, "_session_state", None)
        if not cookies or (
            callable(state) and state(record, TRONCLASS_HOST, cookies) in {"invalid", "expired", "missing"}
        ):
            self.invalidate_cache()
            return None
        cookie_parts = sorted((c.name, c.domain, c.path, c.value) for c in cookies)
        cookie_digest = hashlib.sha256(json.dumps(cookie_parts).encode("utf-8")).hexdigest()
        return (
            getattr(record, "saved_at", ""),
            getattr(record, "auth_method", ""),
            getattr(record, "account_hint", ""),
            getattr(record, "tronclass_lineage_id", "")
            or getattr(record, "login_lineage_id", ""),
            getattr(record, "account_key", ""),
            cookie_digest,
        )

    def invalidate_cache(self) -> None:
        """Clear cached student UIDs and Application Center permissions."""
        with self._cache_lock:
            self._cached_uid = None
            self._cached_internal_uid = None
            self._cached_permissions = None
            self._announcement_page_sizes.clear()

    def get_user_profile(self) -> dict[str, Any]:
        for path in ("/api/user", "/api/users/me"):
            try:
                data, source_url = self.http.get_json(path)
                selected: dict[str, Any] = {}
                if isinstance(data, dict):
                    selected = {
                        str(key): value
                        for key, value in data.items()
                        if normalize_key_name(str(key)) in USER_PROFILE_SAFE_FIELDS
                    }
                return {
                    "ok": True,
                    "source_url": source_url,
                    "fetched_at": _now_iso(),
                    "user": _scrub_sensitive_fields(selected, parent_key="user"),
                }
            except AppError as exc:
                if exc.code == "not_found":
                    continue
                raise
        raise AppError("not_found", "找不到個人基本資料端點。")

    def list_semesters(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/my-semesters")
        payload = _ensure_dict(data, "學期列表")
        semesters = payload.get("semesters")
        if not isinstance(semesters, list):
            raise AppError("unexpected_upstream_schema", "TronClass 學期列表缺少 semesters 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(semesters),
            "semesters": _scrub_sensitive_fields(semesters),
        }

    def verify_session(self, *, include_local_path: bool = False) -> dict[str, Any]:
        """Report probe success only for the login that is still current."""
        semesters = self.list_semesters()
        status = self.http.vault.status(include_local_path=include_local_path)
        if status.get("tronclass_state") != "verified":
            raise AppError("auth_verify_failed", "無法核實目前的 TronClass 會話，請重新驗證。")
        return {**status, "verified_online": True, "semester_count": semesters["count"]}

    def list_academic_years(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/my-academic-years")
        payload = _ensure_dict(data, "學年列表")
        years = payload.get("academic_years")
        if not isinstance(years, list):
            raise AppError("unexpected_upstream_schema", "TronClass 學年列表缺少 academic_years 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(years),
            "academic_years": _scrub_sensitive_fields(years),
        }

    def list_courses(
        self,
        *,
        status: str = "ongoing",
        semester_id: int = 0,
        page_size: int = COURSES_PAGE_SIZE,
    ) -> dict[str, Any]:
        conditions: dict[str, Any] = {}
        if status and status != "all":
            conditions["status"] = status
        if semester_id > 0:
            conditions["semester_id"] = semester_id
        base_params: dict[str, Any] = {}
        if conditions:
            base_params["conditions"] = json.dumps(conditions, ensure_ascii=False)
        safe_page_size = max(1, min(page_size, MAX_COURSES_PAGE_SIZE))

        all_courses: list[Any] = []
        seen_course_ids: set[str] = set()
        totals: set[int] = set()
        consistent = True
        seen_page_fingerprints: set[str] = set()
        source_url = ""
        declared_pages = 1
        page = 1
        while page <= declared_pages:
            page_params = dict(base_params)
            page_params["page"] = page
            page_params["page_size"] = safe_page_size
            data, page_source_url = self.http.get_json("/api/my-courses", params=page_params)
            if page == 1:
                source_url = page_source_url
            payload = _checked_listing(data, "課程列表")
            page_courses = payload.get("courses")
            if not isinstance(page_courses, list):
                raise AppError("unexpected_upstream_schema", "TronClass 課程列表缺少 courses 陣列。")
            if page == 1:
                declared_pages = _declared_course_page_count(
                    payload, safe_page_size, page_courses
                )
                if declared_pages > MAX_COURSES_PAGES:
                    raise AppError(
                        "unexpected_upstream_schema",
                        f"TronClass 課程列表宣稱共 {declared_pages} 頁，超出安全上限。",
                    )
                declared_total = _optional_nonnegative_int(payload.get("total"))
                if declared_total is not None and declared_total > MAX_COURSES_ITEMS:
                    raise AppError(
                        "unexpected_upstream_schema",
                        f"TronClass 課程列表宣稱共 {declared_total} 門課程，超出安全上限。",
                    )
            if not _course_page_consistent(payload, page, declared_pages, len(page_courses), totals):
                consistent = False
            page_fingerprint = hashlib.sha256(
                json.dumps(
                    page_courses,
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                ).encode("utf-8")
            ).hexdigest()
            if page > 1 and (not page_courses or page_fingerprint in seen_page_fingerprints):
                break
            added = 0
            for item in page_courses:
                identity = _course_record_identity(item)
                if identity is None:
                    consistent = False
                else:
                    if identity in seen_course_ids:
                        # A repeated course can hide a missing course on a shifting page.
                        consistent = False
                        continue
                    if "id" in item and "course_id" in item and str(item["course_id"]) != identity:
                        consistent = False
                    seen_course_ids.add(identity)
                all_courses.append(item)
                added += 1
                if len(all_courses) > MAX_COURSES_ITEMS:
                    raise AppError(
                        "unexpected_upstream_schema",
                        f"TronClass 課程列表超過 {MAX_COURSES_ITEMS} 門課程安全上限。",
                    )
            seen_page_fingerprints.add(page_fingerprint)
            if page > 1 and added == 0:
                break
            page += 1
        courses = all_courses
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(courses),
            "complete": consistent and page > declared_pages and (
                totals == {len(courses)} if totals else (
                    "pages" in payload or "total_pages" in payload
                    or len(page_courses) < min(safe_page_size, _declared_page_size(payload) or safe_page_size)
                )
            ),
            "courses": _scrub_sensitive_fields(courses),
        }

    def get_course(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}")
        payload = _checked_listing(data, "課程詳情", course_id=course_id, course_detail=True)
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "course": _scrub_sensitive_fields(payload, strip_html_fields=True),
        }

    def get_course_modules(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/modules")
        payload = _checked_listing(data, "課程章節", course_id=course_id)
        modules = payload.get("modules")
        if not isinstance(modules, list):
            raise AppError("unexpected_upstream_schema", "TronClass 課程章節缺少 modules 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(modules),
            "complete": _single_response_complete(payload, modules),
            "modules": _scrub_sensitive_fields(modules),
        }

    def list_course_materials(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(
            f"/api/courses/{course_id}/activities",
            params={"sub_course_id": 0},
        )
        payload = _checked_listing(data, "課程活動", course_id=course_id)
        activities = payload.get("activities")
        if not isinstance(activities, list):
            raise AppError("unexpected_upstream_schema", "TronClass 課程活動缺少 activities 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(activities),
            "complete": _single_response_complete(payload, activities),
            "activities": _scrub_sensitive_fields(activities),
        }

    def list_todos(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/todos")
        payload = _ensure_dict(data, "待辦事項")
        todo_list = payload.get("todo_list")
        if not isinstance(todo_list, list):
            raise AppError("unexpected_upstream_schema", "TronClass 待辦事項缺少 todo_list 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(todo_list),
            "complete": _single_response_complete(payload, todo_list),
            "todos": _scrub_sensitive_fields(todo_list),
        }

    def list_course_assignments(
        self,
        course_id: int,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        data, source_url = self.http.get_json(
            f"/api/courses/{course_id}/homework-activities",
            params={"page": max(1, page), "page_size": max(1, min(page_size, 100))},
        )
        payload = _checked_listing(data, "課程作業", course_id=course_id)
        items = payload.get("homework_activities")
        if not isinstance(items, list):
            raise AppError("unexpected_upstream_schema", "TronClass 課程作業缺少 homework_activities 陣列。")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(items),
            "homework_activities": _scrub_sensitive_fields(items, strip_html_fields=True),
            "meta": _scrub_sensitive_fields({k: v for k, v in payload.items() if k != "homework_activities"}),
        }

    def get_assignment_detail(self, course_id: int, activity_id: int) -> dict[str, Any]:
        source_kind = "homework"
        try:
            data, source_url = self.http.get_json(
                f"/api/courses/{course_id}/homework-activities/{activity_id}"
            )
        except AppError as exc:
            if exc.code != "not_found":
                raise
            source_kind = "activity_fallback"
            data, source_url = self.http.get_json(f"/api/activities/{activity_id}")
        payload = _ensure_dict(data, "作業詳情")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "course_id": _verified_course_id(course_id, payload),
            "source_kind": source_kind,
            "submission_evidence_available": isinstance(payload.get("submitted"), bool),
            "assignment": _scrub_sensitive_fields(payload, strip_html_fields=True),
        }

    def _org_bulletins(self, page: int, page_size: int) -> tuple[Any, str]:
        return self.http.get_json(
            "/api/org-bulletin/bulletins",
            params={"page": page, "page_size": page_size, "conditions": "{}"},
        )

    def list_announcements(
        self,
        *,
        course_id: int = 0,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        safe_page = max(1, page)
        safe_size = max(1, min(page_size, 50))
        if course_id > 0:
            conditions = json.dumps({"start_date": "", "end_date": "", "keyword": ""})
            data, source_url = self.http.get_json(
                f"/api/courses/{course_id}/bulletins",
                params={"conditions": conditions},
            )
        else:
            data, source_url = self._org_bulletins(safe_page, safe_size)
        payload = _ensure_dict(data, "公告列表")
        bulletins = payload.get("bulletins")
        if not isinstance(bulletins, list):
            raise AppError("unexpected_upstream_schema", "TronClass 公告列表缺少 bulletins 陣列。")
        raw_pages = payload.get("pages")
        if raw_pages is None:
            raw_pages = payload.get("total_pages")
        declared_pages = _optional_nonnegative_int(raw_pages)
        valid_total = _optional_nonnegative_int(payload.get("total"))
        gaps: list[str] = []
        if raw_pages is not None and declared_pages is None:
            gaps.append("invalid_pages")
        if payload.get("total") is not None and valid_total is None:
            gaps.append("invalid_total")
        if payload.get("total_pages") is not None and (
            _optional_nonnegative_int(payload["total_pages"]) != declared_pages
        ):
            gaps.append("conflicting_page_counts")
        if declared_pages == 0 and (valid_total or bulletins):
            gaps.append("zero_pages_with_records")
        if course_id > 0:
            # The course endpoint normally returns a single array and receives
            # no page parameter. Local slicing cannot retrieve missing rows.
            if not _single_response_complete(payload, bulletins):
                gaps.append("incomplete_course_source")
            start = (safe_page - 1) * safe_size
            page_bulletins = bulletins[start : start + safe_size]
            has_more = start + len(page_bulletins) < len(bulletins)
        else:
            page_bulletins = bulletins
            if payload.get("page") is not None and _optional_nonnegative_int(payload["page"]) != safe_page:
                gaps.append("unexpected_page")
            if raw_pages is not None:
                has_more = safe_page < _declared_page_count(payload)
            else:
                declared_page_size = _declared_page_size(payload)
                cache_key: tuple[Any, int] = (self._session_cache_key(), safe_size)
                with self._cache_lock:
                    cached_page_size = self._announcement_page_sizes.get(cache_key)
                observed_count = len(bulletins)
                if safe_page == 1:
                    if declared_page_size is not None:
                        effective_page_size = declared_page_size
                    elif cached_page_size is not None:
                        effective_page_size = min(cached_page_size, safe_size)
                    else:
                        effective_page_size = safe_size
                    if valid_total is not None and valid_total > observed_count > 0:
                        if declared_page_size is None:
                            if observed_count <= safe_size:
                                effective_page_size = observed_count
                        elif declared_page_size > observed_count:
                            effective_page_size = observed_count
                        if 0 < effective_page_size <= safe_size:
                            with self._cache_lock:
                                self._announcement_page_sizes[cache_key] = effective_page_size
                elif cached_page_size is not None:
                    effective_page_size = min(cached_page_size, safe_size)
                elif declared_page_size is not None:
                    effective_page_size = declared_page_size
                else:
                    effective_page_size = _effective_page_size(
                        payload,
                        requested_page_size=safe_size,
                        page_records=None,
                    )
                if valid_total is not None:
                    consumed = (safe_page - 1) * effective_page_size + observed_count
                    # If this could be a full page at a smaller server cap, the
                    # requested or declared size alone cannot prove it is the last.
                    if (
                        safe_page > 1
                        and cached_page_size is None
                        and 0 < safe_page * observed_count < valid_total <= consumed
                    ):
                        first, _ = self._org_bulletins(1, safe_size)
                        first_items = _ensure_dict(first, "公告列表").get("bulletins")
                        if not isinstance(first_items, list):
                            raise AppError("unexpected_upstream_schema", "TronClass 公告列表缺少 bulletins 陣列。")
                        if first_items != bulletins and observed_count <= len(first_items) <= safe_size:
                            with self._cache_lock:
                                self._announcement_page_sizes[cache_key] = len(first_items)
                            consumed = (safe_page - 1) * len(first_items) + observed_count
                    has_more = consumed < valid_total
                else:
                    has_more = len(bulletins) >= effective_page_size
            if valid_total is not None and (
                valid_total < len(bulletins)
                or (safe_page == 1 and has_more != (valid_total > len(bulletins)))
            ):
                gaps.append("total_mismatch")
            if not bulletins and (
                has_more
                or (safe_page == 1 and valid_total)
                or (safe_page > 1 and safe_page <= (declared_pages or 0))
            ):
                gaps.append("unexpected_empty_page")
            if isinstance(payload.get("has_more"), bool) and payload["has_more"] != has_more:
                gaps.append("conflicting_has_more")
            if safe_page == 1 and not has_more and not _single_response_complete(payload, bulletins):
                gaps.append("incomplete_org_source")
        if not page_bulletins:
            has_more = False
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "page": safe_page,
            "page_size": safe_size,
            "count": len(page_bulletins),
            "has_more": has_more,
            "complete": safe_page == 1 and not has_more and not gaps,
            "page_complete": not gaps,
            "gaps": gaps,
            "source_total": len(bulletins) if course_id > 0 and valid_total is None else valid_total,
            "declared_pages": declared_pages,
            "bulletins": _scrub_sensitive_fields(page_bulletins, strip_html_fields=True),
        }

    def list_notifications(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/alert/messages")
        payload = _ensure_dict(data, "系統通知")
        messages: Any = None
        for key in ("data", "messages"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                messages = candidate
                break
        if not isinstance(messages, list):
            raise AppError("unexpected_upstream_schema", "TronClass 系統通知缺少通知陣列。")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(messages),
            "coverage": {"scope": "current_response", "history_complete": None, "read_status_verified": False},
            "messages": _scrub_sensitive_fields(messages, strip_html_fields=True),
        }

    def get_student_uid(self, *, refresh: bool = False) -> str:
        """Extract the student's TronClass alphanumeric UID from `/user/index` (with TTL cache)."""
        now = time.monotonic()
        session_key = self._session_cache_key()
        if not refresh and self._app_cache_ttl > 0 and session_key is not None:
            with self._cache_lock:
                if (
                    self._cached_uid is not None
                    and (now - self._cached_uid[1]) < self._app_cache_ttl
                    and self._cached_uid[2] == session_key
                ):
                    return self._cached_uid[0]

        try:
            resp = self.http.get_raw("/user/index", accept="text/html")
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            raise
        if resp.status_code != 200:
            raise AppError("uid_not_found", f"無法讀取 /user/index（HTTP {resp.status_code}）。")
        match = LOAD_APPS_UID_RE.search(resp.text)
        if not match:
            raise AppError("uid_not_found", "無法從 /user/index 解析應用中心 UID。")
        uid = match.group(1).strip()
        if self._app_cache_ttl > 0 and session_key is not None:
            with self._cache_lock:
                self._cached_uid = (uid, time.monotonic(), session_key)
        return uid

    def _get_internal_user_id(self, *, refresh: bool = False) -> str:
        """Extract the numeric TronClass user ID from homepage `globalData` (never returned)."""
        now = time.monotonic()
        session_key = self._session_cache_key()
        if not refresh and self._app_cache_ttl > 0 and session_key is not None:
            with self._cache_lock:
                if (
                    self._cached_internal_uid is not None
                    and (now - self._cached_internal_uid[1]) < self._app_cache_ttl
                    and self._cached_internal_uid[2] == session_key
                ):
                    return self._cached_internal_uid[0]

        try:
            resp, record = self.http._get_raw_with_session("/", accept="text/html")
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            raise
        if resp.status_code != 200:
            raise AppError(
                "internal_user_id_not_found",
                f"無法讀取 TronClass 首頁（HTTP {resp.status_code}）。",
            )
        user_found, internal_uid = _extract_global_user_id(resp.text)
        if internal_uid is None:
            if user_found:
                self.http.vault.record_session_check(record, TRONCLASS_HOST, valid=False)
                self.invalidate_cache()
                raise AppError(
                    "not_authenticated",
                    "TronClass 會話未登入，首頁未包含有效的使用者識別碼。",
                    hint="請重新登入 TronClass（login-browser）後再試。",
                )
            raise AppError(
                "internal_user_id_not_found",
                "無法從 TronClass 首頁解析出席紀錄所需的內部帳號識別碼。",
            )
        if self._app_cache_ttl > 0 and session_key is not None:
            with self._cache_lock:
                self._cached_internal_uid = (internal_uid, time.monotonic(), session_key)
        return internal_uid

    def _fetch_raw_permissions(self, *, refresh: bool = False) -> tuple[Any, str]:
        now = time.monotonic()
        session_key = self._session_cache_key()
        if not refresh and self._app_cache_ttl > 0 and session_key is not None:
            with self._cache_lock:
                if (
                    self._cached_permissions is not None
                    and (now - self._cached_permissions[2]) < self._app_cache_ttl
                    and self._cached_permissions[3] == session_key
                ):
                    return self._cached_permissions[0], self._cached_permissions[1]

        uid = self.get_student_uid(refresh=refresh)
        try:
            data, source_url = self.http.get_json(f"{APPS_PANEL_BASE_URL}/api/users/{uid}/permissions")
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            raise
        if self._app_cache_ttl > 0 and session_key is not None:
            with self._cache_lock:
                self._cached_permissions = (data, source_url, time.monotonic(), session_key)
        return data, source_url

    @staticmethod
    def _sanitize_app_entry(app: dict[str, Any]) -> dict[str, Any]:
        raw_url = str(app.get("url") or app.get("href") or "").strip()
        parsed = _safe_urlparse(raw_url)
        if parsed is not None and parsed.scheme.lower() not in {"http", "https"}:
            parsed = None
        qs = parse_qs(parsed.query) if parsed else {}
        cas_service = qs.get("service", [""])[0]
        service_parsed = _safe_urlparse(cas_service) if cas_service else None
        via_cas_sso = False
        target_host = ""
        target_path = ""
        if service_parsed is not None:
            try:
                service_host = service_parsed.hostname or ""
            except ValueError:
                service_host = ""
            if service_parsed.scheme.lower() in {"http", "https"} and service_host:
                via_cas_sso = True
                target_host = service_host
                target_path = service_parsed.path or ""
        if not via_cas_sso and parsed is not None:
            try:
                target_host = parsed.hostname or ""
            except ValueError:
                target_host = ""
            target_path = parsed.path or ""
        target_path = sanitize_path_identifiers(target_path) if target_path else ""
        return {
            "code": app.get("code") or "",
            "name": app.get("name") or "",
            "traditional_name": app.get("traditional_name") or "",
            "english_name": app.get("english_name") or "",
            "target_host": target_host,
            "target_path": target_path,
            "via_cas_sso": via_cas_sso,
        }

    def list_campus_apps(self) -> dict[str, Any]:
        """List CityU Macau Application Center entries without exposing sensitive URL tokens."""
        data, source_url = self._fetch_raw_permissions()
        raw_groups = _extract_group_list(data)

        groups: list[dict[str, Any]] = []
        total_apps = 0
        for grp in raw_groups:
            if not isinstance(grp, dict):
                continue
            raw_apps = grp.get("applications")
            if not isinstance(raw_apps, list):
                raw_apps = grp.get("apps")
            if not isinstance(raw_apps, list):
                raw_apps = []
            apps = [self._sanitize_app_entry(item) for item in raw_apps if isinstance(item, dict)]
            if not apps:
                continue
            total_apps += len(apps)
            groups.append(
                {
                    "group_name": grp.get("traditional_name") or grp.get("name") or grp.get("english_name") or "",
                    "apps": apps,
                }
            )

        safe_source = f"{APPS_PANEL_BASE_URL}/api/users/{{uid}}/permissions" if source_url else ""
        return {
            "ok": True,
            "source_url": safe_source,
            "fetched_at": _now_iso(),
            "group_count": len(groups),
            "app_count": total_apps,
            "groups": groups,
        }

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        """Internal helper to resolve the raw launch URL for an Application Center item."""
        data, _ = self._fetch_raw_permissions()
        raw_groups = _extract_group_list(data)
        if not raw_groups:
            return None

        lowered = tuple(k.lower() for k in keywords)
        for grp in raw_groups:
            if not isinstance(grp, dict):
                continue
            raw_apps = grp.get("applications")
            if not isinstance(raw_apps, list):
                raw_apps = grp.get("apps")
            if not isinstance(raw_apps, list):
                continue
            for item in raw_apps:
                if not isinstance(item, dict):
                    continue
                labels = " ".join(
                    str(item.get(k) or "") for k in ("traditional_name", "name", "english_name", "code")
                ).lower()
                if any(kw in labels for kw in lowered):
                    raw_url = str(item.get("url") or item.get("href") or "").strip()
                    if raw_url:
                        return raw_url
        return None

    def list_course_grades(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/exam-scores")
        payload = _checked_listing(data, "課程成績", course_id=course_id)
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "grades": _scrub_sensitive_fields(payload),
        }

    def list_course_exams(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/exam-list")
        payload = _checked_listing(data, "考試列表", course_id=course_id)
        exams = payload.get("exams")
        if not isinstance(exams, list):
            raise AppError("unexpected_upstream_schema", "TronClass 考試列表缺少 exams 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(exams),
            "complete": _single_response_complete(payload, exams),
            "exams": _scrub_sensitive_fields(exams),
        }

    def list_course_instructors(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/instructors")
        payload = _checked_listing(data, "授課教師", course_id=course_id)
        instructors = payload.get("instructors")
        if not isinstance(instructors, list):
            raise AppError("unexpected_upstream_schema", "TronClass 授課教師缺少 instructors 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(instructors),
            "instructors": _scrub_sensitive_fields(instructors),
        }

    def list_course_discussions(self, course_id: int) -> dict[str, Any]:
        if course_id <= 0:
            raise AppError("invalid_course_id", "課程 ID 必須為正整數。")
        data, source_url = self.http.get_json(
            f"/api/courses/{course_id}/topic-categories",
            params={
                "fields": DISCUSSION_CATEGORY_FIELDS,
                "include_group_topic_categories": "True",
            },
        )
        payload = _checked_listing(data, "課程討論區", course_id=course_id)
        categories = payload.get("topic_categories")
        if not isinstance(categories, list) or any(not isinstance(item, dict) for item in categories):
            raise AppError("unexpected_upstream_schema", "TronClass 討論區缺少 topic_categories 陣列。")
        safe_categories = _scrub_sensitive_fields(categories)
        for item in safe_categories:
            _verified_course_id(course_id, item)
            if isinstance(item.get("title"), str):
                item["title"] = scrub_private_text(html_to_plain_text(item["title"], max_chars=4000))
            if "activity_id" in item:
                item["activity_id"] = _optional_nonnegative_int(item["activity_id"])
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(categories),
            "access_verified": False,
            "topic_categories": safe_categories,
        }

    def list_discussion_topics(
        self,
        course_id: int,
        category_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
        keyword: str = "",
    ) -> dict[str, Any]:
        """List topics in a TronClass forum category (read-only)."""
        if course_id <= 0 or category_id <= 0:
            raise AppError("invalid_id", "課程 ID 與討論區分類 ID 必須為正整數。")
        safe_page = max(1, page)
        safe_size = max(1, min(page_size, 50))
        conditions: dict[str, Any] = {"topic_type": 0}
        if keyword.strip():
            conditions["keyword"] = keyword.strip()
        data, source_url = self.http.get_json(
            f"/api/forum/categories/{category_id}",
            params={
                "fields": DISCUSSION_TOPIC_FIELDS,
                "page": safe_page,
                "pageSize": safe_size,
                "conditions": json.dumps(conditions, ensure_ascii=False),
            },
        )
        payload = _checked_listing(data, "討論區主題")
        result = payload.get("result") if isinstance(payload.get("result"), dict) else payload
        sources = (payload, result) if result is not payload else (payload,)
        raw_topics = result.get("topics")
        if not isinstance(raw_topics, list):
            raise AppError("unexpected_upstream_schema", "TronClass 討論區回傳缺少 topics 陣列。")
        rows = [item for item in raw_topics if isinstance(item, dict)]
        verified_course = _verified_course_id(course_id, *sources)
        for row in rows:
            _verified_course_id(course_id, row)
        for source in (*sources, *rows):
            if "category_id" in source and _discussion_id(source["category_id"]) != category_id:
                raise AppError("category_mismatch", "TronClass 回傳的討論區分類與指定分類不一致。")
        topics = [_sanitize_discussion_topic(item) for item in rows]
        gaps: list[str] = []
        topic_ids = [row["topic_id"] for row in topics if "topic_id" in row]
        if len(topic_ids) != len(raw_topics):
            gaps.append("invalid_topic")
        if len(topic_ids) != len(set(topic_ids)):
            gaps.append("duplicate_topic")
        page_number = _discussion_metadata(sources, ("page",), "page", gaps)
        pages = _discussion_metadata(sources, ("pages", "total_pages"), "pages", gaps)
        total = _discussion_metadata(sources, ("total", "total_count"), "topic_totals", gaps)
        activity_id = _discussion_metadata(sources, ("activity_id",), "activity_id", gaps)
        declared_more = _page_continuation(sources, gaps)
        if declared_more is not None and (
            (pages is not None and declared_more != (safe_page < pages))
            or (total is not None and safe_page == 1 and declared_more != (len(raw_topics) < total))
        ):
            gaps.append("conflicting_has_more")
        if (page_number is not None and page_number != safe_page) or (
            raw_topics and pages is not None and safe_page > pages
        ):
            gaps.append("page_mismatch")
        # Do not assume the server honoured the requested page size. A zero-result
        # listing may report either zero pages or one empty page.
        if not raw_topics and (
            declared_more is True
            or (pages is not None and pages > 1 and safe_page <= pages)
            or (safe_page == 1 and total)
        ):
            gaps.append("empty_topic_page")
        if total is not None and (
            total < len(raw_topics)
            or (raw_topics and pages == safe_page == 1 and total != len(raw_topics))
            or (pages is not None and pages > 1 and total < pages)
        ):
            gaps.append("total_mismatch")
        return {
            "ok": True,
            # The upstream conditions query contains the student's search text.
            "source_url": source_url.partition("?")[0] if keyword.strip() else source_url,
            "fetched_at": _now_iso(),
            "course_id": verified_course,
            "category_id": category_id,
            "activity_id": activity_id,
            "page": safe_page,
            "page_size": safe_size,
            "pages": pages,
            "source_total": total,
            "page_complete": not gaps,
            "gaps": gaps,
            "count": len(topics),
            "topics": topics,
        }

    def get_discussion_topic(
        self,
        topic_id: int,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Fetch a TronClass forum topic with sanitized replies and nested comments."""
        if topic_id <= 0:
            raise AppError("invalid_id", "討論主題 ID 必須為正整數。")
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        data, source_url = self.http.get_json(
            f"/api/topics/{topic_id}",
            params={
                "fields": DISCUSSION_TOPIC_DETAIL_FIELDS,
                "offset": safe_offset,
                "limit": safe_limit,
            },
        )
        payload = _checked_listing(data, "討論主題")
        topic = _sanitize_discussion_topic(payload)
        if "topic_id" in topic and topic["topic_id"] != topic_id:
            raise AppError("topic_mismatch", "TronClass 回傳的主題與指定主題不一致。")
        if topic.get("is_deleted"):
            raise AppError("not_found", "TronClass 討論主題已刪除。")
        if not topic and not isinstance(payload.get("replies"), list):
            raise AppError("unexpected_upstream_schema", "TronClass 回傳缺少可核對的討論主題資料。")
        gaps: list[str] = []
        if "topic_id" not in topic:
            gaps.append("missing_topic_id")
        replies_out: list[dict[str, Any]] = []
        raw_replies = payload.get("replies")
        page_replies: list[Any] = []
        declared_total_replies = _discussion_metadata(
            (payload,),
            ("reply_count", "total_replies", "total_reply_count", "total", "total_count"),
            "reply_totals",
            gaps,
        )
        declared_offset = _discussion_metadata((payload,), ("offset",), "offset", gaps)
        declared_page = _discussion_metadata((payload,), ("page",), "page", gaps)
        declared_pages = _discussion_metadata((payload,), ("pages", "total_pages"), "pages", gaps)
        declared_more = _page_continuation((payload,), gaps)
        if declared_offset is not None and declared_offset != safe_offset:
            gaps.append("offset_mismatch")
        if safe_offset == 0 and declared_page is not None and declared_page != 1:
            gaps.append("page_mismatch")
        local_truncated = False
        offset_ignored = False
        if isinstance(raw_replies, list):
            raw_count = len(raw_replies)
            if safe_offset > 0 and raw_count > 0:
                if declared_total_replies is not None and declared_total_replies > 0:
                    remaining_after_offset = max(0, declared_total_replies - safe_offset)
                    if raw_count > remaining_after_offset:
                        # More replies than could remain after the requested offset:
                        # upstream returned the full list and ignored offset.
                        offset_ignored = True
                elif raw_count > safe_limit:
                    # Without a declared total, a response larger than the requested
                    # page size is the only reliable sign that paging was ignored.
                    offset_ignored = True
            if offset_ignored:
                page_replies = raw_replies[safe_offset : safe_offset + safe_limit]
                local_truncated = safe_offset + len(page_replies) < raw_count
            else:
                page_replies = raw_replies[:safe_limit]
                local_truncated = raw_count > safe_limit
            replies_out = [
                entry
                for entry in (
                    _sanitize_discussion_reply(reply, topic_id=topic_id, gaps=gaps)
                    for reply in page_replies
                )
                if entry
            ]
        else:
            gaps.append("missing_replies")
        reply_ids = [row["reply_id"] for row in replies_out if "reply_id" in row]
        if len(reply_ids) != len(page_replies):
            gaps.append("invalid_reply")
        if len(reply_ids) != len(set(reply_ids)):
            gaps.append("duplicate_reply")
        explicit_has_more = payload.get("has_more")
        if isinstance(explicit_has_more, bool):
            has_more = explicit_has_more
        elif declared_total_replies is not None:
            has_more = safe_offset + len(page_replies) < declared_total_replies
        else:
            has_more = len(page_replies) >= safe_limit
        if offset_ignored or local_truncated:
            has_more = local_truncated
        if not page_replies:
            has_more = False
            if declared_more is True:
                gaps.append("empty_continuation")
        # A server may supply one complete page that has to be sliced locally.
        # In that case the local continuation is independent of its page count.
        if not offset_ignored and not local_truncated:
            if declared_more is not None and declared_more != has_more:
                gaps.append("conflicting_has_more")
            page = declared_page if declared_page is not None else (1 if safe_offset == 0 else None)
            if declared_pages is not None and page is not None and (
                (page_replies and page > declared_pages) or has_more != (page < declared_pages)
            ):
                gaps.append("conflicting_pages")
        if declared_total_replies is not None:
            consumed = safe_offset + len(page_replies)
            if (page_replies and consumed > declared_total_replies) or (
                has_more != (consumed < declared_total_replies)
            ):
                gaps.append("total_mismatch")
        elif not isinstance(explicit_has_more, bool):
            gaps.append("unknown_reply_total")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "topic": topic,
            "offset": safe_offset,
            "limit": safe_limit,
            "has_more": has_more,
            "next_offset": safe_offset + len(page_replies) if has_more else None,
            "source_total": declared_total_replies,
            "topic_identity_verified": "topic_id" in topic,
            "replies_available": isinstance(raw_replies, list),
            "complete": safe_offset == 0 and not has_more and not gaps,
            "gaps": list(dict.fromkeys(gaps)),
            "reply_count": len(replies_out),
            "replies": replies_out,
        }

    def get_course_learning_analytics(self, course_id: int) -> dict[str, Any]:
        """Fetch TronClass learning analytics summary for a course."""
        if course_id <= 0:
            raise AppError("invalid_course_id", "課程 ID 必須為正整數。")
        internal_uid = self._get_internal_user_id()
        try:
            data, _ = self.http.get_json(f"/api/stat/students/{internal_uid}/courses/{course_id}")
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            raise
        payload = _ensure_dict(data, "學習分析")
        video_visits: list[Any] = []
        try:
            video_payload, _ = self.http.get_json(f"/api/stat/courses/{course_id}/video-visit")
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            if exc.code not in {"not_found", "forbidden"}:
                raise
        else:
            if isinstance(video_payload, list):
                for item in video_payload[:100]:
                    if isinstance(item, dict):
                        filtered = {
                            normalize_key_name(str(key)): value
                            for key, value in item.items()
                            if normalize_key_name(str(key)) in VIDEO_VISIT_SAFE_FIELDS
                        }
                        if not filtered:
                            continue
                        video_visits.append(_scrub_sensitive_fields(filtered))
        return {
            "ok": True,
            "fetched_at": _now_iso(),
            "course_id": course_id,
            "study_completeness": payload.get("study_completeness"),
            "study_completeness_surpassed_percentage": payload.get(
                "study_completeness_surpassed_percentage"
            ),
            "student_count": payload.get("student_count"),
            "class_average_study_completeness": payload.get("avg_study_completeness"),
            "course_average": _select_learning_metrics(payload.get("course_avg")),
            "student_metrics": _select_learning_metrics(payload.get("student_stats")),
            "video_visits": video_visits,
        }

    def list_course_classrooms(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/classroom-list")
        payload = _checked_listing(data, "課程線下課堂", course_id=course_id)
        classrooms = payload.get("classrooms")
        if not isinstance(classrooms, list):
            raise AppError("unexpected_upstream_schema", "TronClass 課堂列表缺少 classrooms 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(classrooms),
            "classrooms": _scrub_sensitive_fields(classrooms),
        }

    def list_active_rollcalls(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/radar/rollcalls")
        payload = _ensure_dict(data, "進行中點名")
        rollcalls = payload.get("rollcalls")
        if not isinstance(rollcalls, list):
            raise AppError("unexpected_upstream_schema", "TronClass 點名列表缺少 rollcalls 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(rollcalls),
            "rollcalls": [_sanitize_rollcall(item) for item in rollcalls],
        }

    def get_course_attendance(
        self,
        course_id: int,
        *,
        include_records: bool = True,
        page_size: int = ATTENDANCE_PAGE_SIZE,
    ) -> dict[str, Any]:
        """Return native TronClass attendance rate, scored counts, and session records."""
        if course_id <= 0:
            raise AppError("invalid_course_id", "課程 ID 必須為正整數。")
        safe_page_size = max(1, min(page_size, MAX_ATTENDANCE_PAGE_SIZE))

        score_data, _ = self.http.get_json(f"/api/course/{course_id}/rollcall-score")
        score = _ensure_dict(score_data, "出席分數")
        score_count = _optional_nonnegative_int(score.get("rollcall_count"))
        try:
            setting_data, _ = self.http.get_json(f"/api/course/{course_id}/rollcall/setting")
        except AppError as exc:
            if exc.code != "not_found":
                raise
            setting_data = {}

        internal_uid = self._get_internal_user_id()
        all_raw_records: list[Any] = []
        seen_record_ids: set[str] = set()
        seen_page_fingerprints: set[str] = set()
        declared_pages = 1
        declared_total: int | None = None
        reported_total: int | None = None
        gaps: set[str] = set()
        has_page_count = False
        page = 1
        while page <= declared_pages:
            try:
                records_data, _ = self.http.get_json(
                    f"/api/course/{course_id}/student/{internal_uid}/rollcalls",
                    params={"page": page, "page_size": safe_page_size},
                )
            except AppError as exc:
                if exc.code == "not_authenticated":
                    self.invalidate_cache()
                raise

            records_payload = _ensure_dict(records_data, "課程出席紀錄")
            page_records = records_payload.get("rollcalls")
            if not isinstance(page_records, list):
                raise AppError(
                    "unexpected_upstream_schema",
                    "TronClass 出席紀錄缺少 rollcalls 陣列。",
                )
            if page == 1:
                declared_pages = _declared_page_count(
                    records_payload,
                    requested_page_size=safe_page_size,
                    page_records=page_records,
                )
                if declared_pages > MAX_ATTENDANCE_PAGES:
                    raise AppError(
                        "unexpected_upstream_schema",
                        f"TronClass 出席紀錄宣稱共 {declared_pages} 頁，超出安全上限。",
                    )
            # Preserve the legacy page traversal, but reject conflicting or
            # partial metadata before treating this as a complete observation.
            for meta in (
                records_payload,
                records_payload.get("meta") or {},
                records_payload.get("pagination") or {},
            ):
                if not isinstance(meta, dict):
                    gaps.add("invalid_pagination")
                    continue
                for name in ("pages", "total_pages", "totalPages"):
                    if name not in meta:
                        continue
                    has_page_count = True
                    reported_pages = _optional_nonnegative_int(meta[name])
                    if (
                        reported_pages is None
                        or max(1, reported_pages) != declared_pages
                        or (reported_pages == 0 and page_records)
                    ):
                        gaps.add("inconsistent_pages")
                if "page" in meta and _optional_nonnegative_int(meta["page"]) != page:
                    gaps.add("wrong_page")
                for name in ("total", "total_count", "totalCount"):
                    if name not in meta:
                        continue
                    count = _optional_nonnegative_int(meta[name])
                    if count is None or (reported_total is not None and count != reported_total):
                        gaps.add("inconsistent_total")
                    reported_total = count
                if meta.get("truncated") not in (None, "", False, "0", "false"):
                    gaps.add("truncated")
                if page >= declared_pages and any(
                    meta.get(name) not in (None, "", False, "0", "false")
                    for name in ("has_more", "hasMore", "next_page", "nextPage")
                ):
                    gaps.add("unread_pages")
            candidate_total = _optional_nonnegative_int(records_payload.get("total"))
            # A total below the scored count cannot justify skipping declared pages.
            if candidate_total is not None and candidate_total > 0:
                if candidate_total > MAX_ATTENDANCE_RECORDS:
                    raise AppError(
                        "unexpected_upstream_schema",
                        f"TronClass 出席紀錄宣稱共 {candidate_total} 筆，超出安全上限。",
                    )
                if declared_total is None and candidate_total >= (score_count or 0):
                    declared_total = candidate_total
            if not page_records:
                if page > 1 or page < declared_pages:
                    gaps.add("early_empty_page")
                break
            page_fingerprint = hashlib.sha256(
                json.dumps(
                    page_records,
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                ).encode("utf-8")
            ).hexdigest()
            if page_fingerprint in seen_page_fingerprints:
                gaps.add("repeated_page")
                break
            seen_page_fingerprints.add(page_fingerprint)

            added_ids = 0
            page_had_ids = False
            for item in page_records:
                identity = _rollcall_record_identity(item)
                if identity is not None:
                    page_had_ids = True
                    if identity in seen_record_ids:
                        gaps.add("duplicate_ids")
                        continue
                    seen_record_ids.add(identity)
                    added_ids += 1
                else:
                    gaps.add("missing_id")
                all_raw_records.append(item)
                if len(all_raw_records) > MAX_ATTENDANCE_RECORDS:
                    raise AppError(
                        "unexpected_upstream_schema",
                        f"TronClass 出席紀錄超過 {MAX_ATTENDANCE_RECORDS} 筆安全上限。",
                    )
            if page > 1 and page_had_ids and added_ids == 0:
                break
            if page >= declared_pages:
                break
            if declared_total is not None and len(all_raw_records) >= declared_total:
                break
            page += 1

        raw_records = _dedupe_rollcall_records(all_raw_records)

        attendance = build_course_attendance(
            score,
            setting_data if isinstance(setting_data, dict) else {},
            raw_records,
            include_records=include_records,
        )
        # Preserve TronClass's native calculation even when pagination evidence
        # is insufficient for a comparison against an earlier observation.
        # The student endpoint can return an unpaginated rollcalls array,
        # ignoring both page and page_size. Check the total including unscored
        # records independently of rollcall_count (the scored denominator).
        score_total = _optional_nonnegative_int(score.get("rollcall_times"))
        if reported_total is None and not has_page_count and score_total is None:
            gaps.add("unknown_pagination")
        if score.get("rollcall_times") is not None and score_total != attendance["total_record_count"]:
            gaps.add("rollcall_times_mismatch")
        if reported_total is not None and reported_total != attendance["total_record_count"]:
            gaps.add("inconsistent_total")
        if has_page_count and page < declared_pages:
            gaps.add("unread_pages")
        if score.get("rollcall_count") is not None and attendance["scored_record_count"] != score_count:
            gaps.add("score_count_mismatch")
        return {
            "ok": True,
            "fetched_at": _now_iso(),
            "course_id": course_id,
            "coverage": {
                "complete": not gaps,
                "pages_read": page,
                "expected_pages": declared_pages if has_page_count or reported_total is not None else None,
                "reported_total": reported_total,
                "rollcall_score_total": score_total,
                "gaps": sorted(gaps),
            },
            **attendance,
        }
