"""Sanitized read-only API probe for mapping CityU TronClass and Application Center endpoints."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import ParseResult, parse_qs, urljoin, urlparse

from bs4 import BeautifulSoup

from .config import IDENTITY_HOST, URP_HOST
from .errors import AppError
from .http_client import (
    TronClassHttpClient,
    _looks_like_login_html,
    is_external_sso_url,
    is_login_redirect_url,
)
from .privacy import is_probe_sensitive_key, sanitize_path_identifiers
from .tronclass import TronClassClient

ISO_DT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?")
URL_RE = re.compile(r"^https?://", re.IGNORECASE)
NAV_URL_RE = re.compile(
    r"""(?:https?://[a-zA-Z0-9.-]+)?/(?:api|app|apps|portal|user|schedule|timetable|calendar)[a-zA-Z0-9/_-]*"""
)
URP_API_RE = re.compile(r"""["']((?:/|[a-zA-Z0-9_.-]+/)[a-zA-Z0-9_./-]+\.(?:aspx|ashx|json)|/api/[a-zA-Z0-9_./-]+)["']""")
URP_LOGIN_PATH_RE = re.compile(r"(?:^|/)(?:login|signin|sign-in)(?:[./]|$)", re.IGNORECASE)
PROBE_UID_TEXT_RE = re.compile(r"[A-Za-z]{0,3}\d{6,}")
PROBE_COLON_VALUE_RE = re.compile(r"([:：]\s*)(.+)$")
PROBE_IDENTITY_LABEL_RE = re.compile(
    r"(學生姓名|学生姓名|學生編號|学生编号|姓名|學號|学号|學生|学生|證件|证件|電話|电话|電郵|邮箱|"
    r"student\s*(?:name|id|no)|full\s*name|user\s*(?:name|id|no))",
    re.IGNORECASE,
)
PROBE_KEY_NAME_ID_RE = re.compile(
    r"^(?P<label>"
    r"student[\s_-]*(?:name|id|no)|"
    r"full[\s_-]*name|"
    r"user[\s_-]*(?:name|id|no)"
    r")[\s_-]+(?P<value>.+)$",
    re.IGNORECASE,
)
PROBE_EMAIL_VALUE_RE = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
)


def _is_sensitive_key(key: str) -> bool:
    return is_probe_sensitive_key(key)


def _sanitize_path(path: str) -> str:
    return sanitize_path_identifiers(path)


def _safe_urlparse(url: str) -> ParseResult:
    """Parse a URL without raising on malformed placeholder hosts."""
    try:
        return urlparse(url)
    except ValueError:
        pass
    # Placeholder hosts such as "https://[your-host]:8080/api" are not valid IPv6
    # literals, so urlparse raises ValueError. Rebuild a parseable form with the
    # bracketed authority treated as a plain host so probing never crashes.
    scheme, sep, rest = url.partition("://")
    if sep:
        cut = len(rest)
        for marker in ("/", "?", "#"):
            index = rest.find(marker)
            if index != -1:
                cut = min(cut, index)
        authority = rest[:cut].replace("[", "").replace("]", "")
        rebuilt = f"{scheme}://{authority}{rest[cut:]}"
        try:
            return urlparse(rebuilt)
        except ValueError:
            pass
    return ParseResult("", "", "/", "", "", "")


def _sanitize_probe_text(text: str, *, max_chars: int = 40) -> str:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return ""
    cleaned = PROBE_UID_TEXT_RE.sub("<redacted>", cleaned)
    identity_match = PROBE_IDENTITY_LABEL_RE.search(cleaned)
    if identity_match:
        remainder = cleaned[: identity_match.start()] + cleaned[identity_match.end() :]
        if remainder.strip():
            label = " ".join(identity_match.group(0).split())
            return f"{label}: <redacted>"[:max_chars]
    if PROBE_COLON_VALUE_RE.search(cleaned):
        cleaned = PROBE_COLON_VALUE_RE.sub(r"\1<redacted>", cleaned)
    return cleaned[:max_chars]


def _sanitize_probe_key(key: Any) -> str:
    key_text = str(key)
    cleaned = _sanitize_probe_text(key_text, max_chars=120)
    key_match = PROBE_KEY_NAME_ID_RE.match(cleaned) or PROBE_KEY_NAME_ID_RE.match(key_text)
    if key_match:
        cleaned = f"{key_match.group('label')}: <redacted>"
    return PROBE_EMAIL_VALUE_RE.sub("<redacted>", cleaned)


def _sso_probe_result(
    *,
    final_host: str = "",
    final_path: str = "",
    status_code: int | None = None,
    message: str = "",
    hint: str = "",
) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "needs_browser_sso"}
    if final_host:
        result["final_host"] = final_host
    if final_path:
        result["final_path"] = final_path
    if status_code is not None:
        result["status_code"] = status_code
    result["message"] = message or "課表單點登入需要完整的統一身份認證瀏覽器會話。"
    result["hint"] = hint or (
        "請執行 `cityu-tronclass-mcp login-browser` 透過本機 Edge/Chrome 完成一次登入後再探測。"
    )
    return result


def _probe_fetch_error(exc: AppError) -> dict[str, Any]:
    if exc.code == "needs_browser_sso":
        details = exc.details if isinstance(exc.details, dict) else {}
        raw_status = details.get("status_code")
        status_code = (
            raw_status
            if isinstance(raw_status, int) and not isinstance(raw_status, bool)
            else None
        )
        return _sso_probe_result(
            final_host=str(details.get("final_host") or ""),
            final_path=str(details.get("final_path") or ""),
            status_code=status_code,
            message=exc.message,
            hint=exc.hint,
        )
    return {"status": "error", "error_code": exc.code}


def _is_login_response(resp: Any) -> bool:
    final_url = str(resp.url)
    final_host = (resp.url.host or "").lower()
    if final_host == IDENTITY_HOST or is_external_sso_url(final_url):
        return True
    if final_host == URP_HOST and (
        is_login_redirect_url(final_url) or URP_LOGIN_PATH_RE.search(resp.url.path or "")
    ):
        return True
    content = getattr(resp, "content", b"") or b""
    return bool(content and _looks_like_login_html(content[:65536]))


def sanitize_structure(data: Any, *, max_depth: int = 6) -> Any:
    """Reduce arbitrary JSON payloads into a PII-free schema description."""
    if max_depth <= 0:
        return "<max_depth>"
    if data is None:
        return None
    if isinstance(data, bool):
        return "<bool>"
    if isinstance(data, int):
        return "<int>"
    if isinstance(data, float):
        return "<float>"
    if isinstance(data, str):
        if URL_RE.match(data):
            parsed = _safe_urlparse(data)
            safe_path = _sanitize_path(parsed.path or "/")
            return f"<url host={parsed.hostname or ''} path={safe_path}>"
        if ISO_DT_RE.match(data):
            return "<iso_datetime>"
        return "<str>"
    if isinstance(data, list):
        if not data:
            return {"_type": "list", "count": 0, "sample_item_schema": None}
        sample_dicts = [item for item in data[:3] if isinstance(item, dict)]
        if sample_dicts:
            merged: dict[str, Any] = {}
            for item in sample_dicts:
                for k, v in item.items():
                    raw_key = str(k)
                    safe_key = _sanitize_probe_key(raw_key)
                    if safe_key not in merged or merged[safe_key] is None:
                        merged[safe_key] = (
                            "<redacted>"
                            if _is_sensitive_key(raw_key)
                            else sanitize_structure(v, max_depth=max_depth - 1)
                        )
            return {"_type": "list", "count": len(data), "sample_item_schema": merged}
        return {
            "_type": "list",
            "count": len(data),
            "sample_item_schema": sanitize_structure(data[0], max_depth=max_depth - 1),
        }
    if isinstance(data, dict):
        result: dict[str, Any] = {}
        for k, v in data.items():
            raw_key = str(k)
            safe_key = _sanitize_probe_key(raw_key)
            if _is_sensitive_key(raw_key):
                result[safe_key] = "<redacted>"
            else:
                result[safe_key] = sanitize_structure(v, max_depth=max_depth - 1)
        return result
    return f"<{type(data).__name__}>"


def _probe_json_endpoint(
    http_client: TronClassHttpClient,
    path: str,
    *,
    label: str | None = None,
) -> dict[str, Any]:
    report_path = label or path
    try:
        resp = http_client.get_raw(path, accept="application/json")
    except AppError as exc:
        return {
            "path": report_path,
            "status": "error",
            "error_code": exc.code,
        }

    entry: dict[str, Any] = {
        "path": report_path,
        "status_code": resp.status_code,
        "content_type": resp.headers.get("content-type", ""),
    }
    if resp.status_code == 200:
        try:
            payload = resp.json()
        except ValueError:
            entry["schema"] = "<non_json_body>"
        else:
            entry["schema"] = sanitize_structure(payload)
    return entry


def _extract_sanitized_nav_paths(html: str) -> list[str]:
    found: set[str] = set()
    for match in NAV_URL_RE.findall(html):
        cleaned = match.split("?", 1)[0].split("#", 1)[0]
        if cleaned.startswith("http"):
            parsed = _safe_urlparse(cleaned)
            found.add(f"{parsed.scheme}://{parsed.hostname}{_sanitize_path(parsed.path)}")
        elif len(cleaned) > 3:
            found.add(_sanitize_path(cleaned))
    return sorted(found)[:120]


def probe_campus_apps(http_client: TronClassHttpClient) -> dict[str, Any]:
    """Probe the Application Center (:8082) safely without exposing student UIDs or tokens."""
    tc = TronClassClient(http_client)
    try:
        return tc.list_campus_apps()
    except AppError as exc:
        return {"ok": False, "error": exc.to_result()["error"]}


def probe_urp_timetable(http_client: TronClassHttpClient) -> dict[str, Any]:
    """Probe the URP Teaching Timetable SSO target structurally without returning personal content."""
    tc = TronClassClient(http_client)
    try:
        timetable_url = tc.find_campus_app_url(("課表", "课表", "teaching timetable", "timetable"))
    except AppError as exc:
        return {"status": "error", "error_code": exc.code}

    if not timetable_url:
        return {"status": "not_found", "message": "應用中心中未找到課表入口。"}

    try:
        resp = http_client.get_raw(
            timetable_url,
            accept="text/html,application/xhtml+xml,application/json",
            allow_identity_redirect=True,
            max_hops=12,
        )
    except AppError as exc:
        return _probe_fetch_error(exc)

    for _ in range(3):
        final_host = (resp.url.host or "").lower()
        final_path = resp.url.path or "/"
        if resp.status_code == 200 and final_host == URP_HOST and len(resp.text) < 2000:
            js_redir = re.search(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]", resp.text)
            if js_redir:
                try:
                    next_url = urljoin(str(resp.url), js_redir.group(1))
                    parsed_next = urlparse(next_url)
                    _ = parsed_next.hostname
                    _ = parsed_next.port
                except ValueError:
                    return _probe_fetch_error(
                        AppError("invalid_redirect", "URP 課表重導向位址格式無效。")
                    )
                try:
                    resp = http_client.get_raw(
                        next_url,
                        accept="text/html,application/xhtml+xml,application/json",
                        allow_identity_redirect=True,
                        max_hops=12,
                    )
                    continue
                except AppError as exc:
                    return _probe_fetch_error(exc)
        break

    final_host = (resp.url.host or "").lower()
    final_url = str(resp.url)
    final_path = _sanitize_path(resp.url.path or "/")
    raw_query = resp.url.query
    query_str = raw_query.decode("utf-8", errors="ignore") if isinstance(raw_query, bytes) else str(raw_query or "")
    query_keys = sorted(str(k) for k in parse_qs(query_str))

    if final_host == IDENTITY_HOST or is_external_sso_url(final_url):
        return _sso_probe_result(final_host=final_host, final_path=final_path)

    if final_host != URP_HOST:
        return {
            "status": "unexpected_host",
            "final_host": final_host,
            "final_path": final_path,
            "status_code": resp.status_code,
        }

    if resp.status_code in (401, 403):
        return _sso_probe_result(
            final_host=final_host,
            final_path=final_path,
            status_code=resp.status_code,
            message="URP 課表會話已失效或無權存取，需要透過瀏覽器重新登入。",
        )
    if resp.status_code >= 300:
        return {
            "status": "error",
            "error_code": "urp_fetch_failed",
            "status_code": resp.status_code,
            "final_host": final_host,
            "final_path": final_path,
        }
    if _is_login_response(resp):
        return _sso_probe_result(
            final_host=final_host,
            final_path=final_path,
            status_code=resp.status_code,
            message="URP 課表回傳登入頁面，會話已過期，需要透過瀏覽器重新登入。",
        )

    soup = BeautifulSoup(resp.text, "html.parser")
    tables_meta: list[dict[str, Any]] = []
    for table in soup.find_all("table")[:10]:
        headers = [_sanitize_probe_text(th.get_text(" ", strip=True)) for th in table.find_all("th")]
        tables_meta.append(
            {
                "id": table.get("id") or "",
                "class": table.get("class") or [],
                "row_count": len(table.find_all("tr")),
                "headers": [h for h in headers if h][:20],
            }
        )

    forms_meta: list[dict[str, Any]] = []
    for form in soup.find_all("form")[:5]:
        action_raw = _sanitize_path(str(form.get("action") or "").split("?", 1)[0])
        input_names = [str(inp.get("name")) for inp in form.find_all(["input", "select"]) if inp.get("name")]
        forms_meta.append({"action_path": action_raw, "field_names": input_names[:30]})

    script_endpoints: set[str] = set()
    for script in soup.find_all("script"):
        if script.string:
            for match in URP_API_RE.findall(script.string):
                script_endpoints.add(_sanitize_path(match.split("?", 1)[0]))

    return {
        "status": "ok",
        "status_code": resp.status_code,
        "final_host": final_host,
        "final_path": final_path,
        "query_keys": query_keys,
        "table_count": len(soup.find_all("table")),
        "tables": tables_meta,
        "forms": forms_meta,
        "iframe_paths": [
            _sanitize_path(_safe_urlparse(str(fr.get("src") or "")).path)
            for fr in soup.find_all("iframe")
            if fr.get("src")
        ][:10],
        "script_endpoints": sorted(script_endpoints)[:40],
    }


def _extract_first_course_id(courses_payload: Any) -> int | None:
    if not isinstance(courses_payload, dict):
        raise AppError(
            "unexpected_upstream_schema",
            "TronClass 課程列表回傳非預期格式，無法選取範例課程。",
        )
    courses = courses_payload.get("courses")
    if not isinstance(courses, list):
        raise AppError(
            "unexpected_upstream_schema",
            "TronClass 課程列表缺少 courses 陣列，無法選取範例課程。",
        )
    if not courses:
        return None
    first_course = courses[0]
    if not isinstance(first_course, dict):
        raise AppError(
            "unexpected_upstream_schema",
            "TronClass 課程列表項目格式異常，無法選取範例課程。",
        )
    course_id = first_course.get("id")
    if isinstance(course_id, bool):
        return None
    if isinstance(course_id, int):
        return course_id
    return None


def run_probe(http_client: TronClassHttpClient) -> dict[str, Any]:
    """Run read-only GET probes across TronClass & Application Center endpoints, returning sanitized schemas."""
    core_paths = [
        "/api/my-semesters",
        "/api/my-academic-years",
        "/api/my-courses",
        "/api/todos",
        "/api/bulletins/latest",
        "/api/alert/messages",
    ]
    app_center_candidates = [
        "/api/calendar-events",
    ]

    core_results = [_probe_json_endpoint(http_client, p) for p in core_paths]
    app_results = [_probe_json_endpoint(http_client, p) for p in app_center_candidates]

    first_course_id: int | None = None
    course_probe_error: dict[str, Any] | None = None
    try:
        courses_payload, _ = http_client.get_json("/api/my-courses")
        first_course_id = _extract_first_course_id(courses_payload)
    except AppError as exc:
        course_probe_error = {
            "path": "/api/my-courses",
            "status": "error",
            "error_code": exc.code,
            "message": exc.message,
        }

    course_results: list[dict[str, Any]] = []
    if first_course_id is not None:
        course_templates = [
            "/api/courses/{course_id}",
            "/api/courses/{course_id}/modules",
            "/api/courses/{course_id}/activities?sub_course_id=0",
            "/api/courses/{course_id}/homework-activities",
            "/api/courses/{course_id}/exam-scores",
            "/api/courses/{course_id}/exam-list",
        ]
        for tmpl in course_templates:
            actual = tmpl.format(course_id=first_course_id)
            course_results.append(_probe_json_endpoint(http_client, actual, label=tmpl))

    discovered_nav_paths: list[str] = []
    try:
        index_resp = http_client.get_raw("/user/index", accept="text/html")
        if index_resp.status_code == 200:
            discovered_nav_paths = _extract_sanitized_nav_paths(index_resp.text)
    except AppError:
        pass

    report: dict[str, Any] = {
        "ok": True,
        "generated_at": datetime.now(UTC).isoformat(),
        "note": "所有個人姓名、學號、Token、文字內容與 URL Query 參數均已自動脫敏，僅保留欄位結構與端點狀態。",
        "core_endpoints": core_results,
        "app_center_and_timetable_candidates": app_results,
        "campus_apps": probe_campus_apps(http_client),
        "urp_timetable_probe": probe_urp_timetable(http_client),
        "sample_course_endpoints": course_results,
        "user_index_discovered_paths": discovered_nav_paths,
    }
    if course_probe_error is not None:
        report["sample_course_endpoints_error"] = course_probe_error
    return report
