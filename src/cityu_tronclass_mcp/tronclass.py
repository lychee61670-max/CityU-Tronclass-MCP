"""Read-only TronClass API client for City University of Macau."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from .config import APPS_PANEL_BASE_URL
from .errors import AppError
from .http_client import TronClassHttpClient

LOAD_APPS_UID_RE = re.compile(r"loadApps\([^,]+,\s*[^,]+,\s*['\"]([^'\"]+)['\"]")
SENSITIVE_EXACT_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "cookie",
        "email",
        "phone",
        "mobile",
        "mobile_phone",
        "telephone",
        "id_card",
        "identity_no",
        "user_no",
        "student_no",
        "student_id",
        "id_number",
        "card_no",
    }
)
SENSITIVE_KEY_RE = re.compile(
    r"^(?:.*_)?(?:password|secret|token|cookie|email|phone|mobile|id_card|identity_no|user_no|student_no|student_id|id_number|card_no)$"
)
PERSONAL_OWNER_CONTAINERS = frozenset(
    {"user", "student", "created_user", "updated_user", "created_by", "author", "submitter", "grader"}
)
PERSONAL_NAME_KEYS = frozenset({"name", "real_name", "nickname", "username"})
RICH_TEXT_KEYS = frozenset(
    {"content", "description", "body", "course_outline", "syllabus", "announcement_content"}
)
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
ROLLCALL_SAFE_COURSE_FIELDS = ("id", "course_id", "name", "course_name", "code", "course_code")
DEFAULT_APP_CACHE_TTL_SECONDS = 1800


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _ensure_dict(data: Any, context: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AppError(
            "unexpected_upstream_schema",
            f"TronClass {context} 回傳非預期的資料結構（{type(data).__name__}）。",
        )
    return data


def html_to_plain_text(value: str, *, max_chars: int = 8000) -> str:
    """Convert rich HTML fragments into normalized plain text bounded by `max_chars`."""
    if not value:
        return ""
    if "<" in value and ">" in value:
        soup = BeautifulSoup(value, "html.parser")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for blk in soup.find_all(["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"]):
            blk.insert_before("\n")
            blk.insert_after("\n")
        raw_lines = [
            " ".join(line.split())
            for line in soup.get_text(" ").splitlines()
        ]
        cleaned = "\n".join(line for line in raw_lines if line)
    else:
        cleaned = "\n".join(" ".join(line.split()) for line in value.splitlines()).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in SENSITIVE_EXACT_KEYS or bool(SENSITIVE_KEY_RE.match(lowered))


def _scrub_sensitive_fields(
    obj: Any,
    *,
    depth: int = 8,
    parent_key: str = "",
    strip_html_fields: bool = False,
) -> Any:
    """Redact credential/PII keys (including student/author names), optionally strip HTML, and bound depth."""
    if depth <= 0:
        return "<truncated>" if isinstance(obj, (dict, list)) else obj
    if isinstance(obj, list):
        return [
            _scrub_sensitive_fields(
                item,
                depth=depth - 1,
                parent_key=parent_key,
                strip_html_fields=strip_html_fields,
            )
            for item in obj
        ]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        in_personal_container = parent_key.lower() in PERSONAL_OWNER_CONTAINERS
        for k, v in obj.items():
            key_str = str(k)
            lowered = key_str.lower()
            if _is_sensitive_key(key_str) or (in_personal_container and lowered in PERSONAL_NAME_KEYS):
                cleaned[key_str] = "<redacted>" if v not in (None, "") else v
            elif strip_html_fields and lowered in RICH_TEXT_KEYS and isinstance(v, str):
                cleaned[key_str] = html_to_plain_text(v)
            else:
                cleaned[key_str] = _scrub_sensitive_fields(
                    v,
                    depth=depth - 1,
                    parent_key=key_str,
                    strip_html_fields=strip_html_fields,
                )
        return cleaned
    return obj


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
        self._cached_uid: tuple[str, float] | None = None
        self._cached_permissions: tuple[Any, str, float] | None = None

    def invalidate_cache(self) -> None:
        """Clear cached student UID and Application Center permissions."""
        with self._cache_lock:
            self._cached_uid = None
            self._cached_permissions = None

    def get_user_profile(self) -> dict[str, Any]:
        for path in ("/api/user", "/api/users/me"):
            try:
                data, source_url = self.http.get_json(path)
                return {
                    "ok": True,
                    "source_url": source_url,
                    "fetched_at": _now_iso(),
                    "user": data,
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
    ) -> dict[str, Any]:
        conditions: dict[str, Any] = {}
        if status and status != "all":
            conditions["status"] = status
        if semester_id > 0:
            conditions["semester_id"] = semester_id
        params = {"conditions": json.dumps(conditions, ensure_ascii=False)} if conditions else None
        data, source_url = self.http.get_json("/api/my-courses", params=params)
        payload = _ensure_dict(data, "課程列表")
        courses = payload.get("courses")
        if not isinstance(courses, list):
            raise AppError("unexpected_upstream_schema", "TronClass 課程列表缺少 courses 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(courses),
            "courses": _scrub_sensitive_fields(courses),
        }

    def get_course(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "course": _scrub_sensitive_fields(_ensure_dict(data, "課程詳情"), strip_html_fields=True),
        }

    def get_course_modules(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/modules")
        payload = _ensure_dict(data, "課程章節")
        modules = payload.get("modules")
        if not isinstance(modules, list):
            raise AppError("unexpected_upstream_schema", "TronClass 課程章節缺少 modules 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(modules),
            "modules": _scrub_sensitive_fields(modules),
        }

    def list_course_materials(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(
            f"/api/courses/{course_id}/activities",
            params={"sub_course_id": 0},
        )
        payload = _ensure_dict(data, "課程活動")
        activities = payload.get("activities")
        if not isinstance(activities, list):
            raise AppError("unexpected_upstream_schema", "TronClass 課程活動缺少 activities 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(activities),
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
        payload = _ensure_dict(data, "課程作業")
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
        try:
            data, source_url = self.http.get_json(
                f"/api/courses/{course_id}/homework-activities/{activity_id}"
            )
        except AppError as exc:
            if exc.code != "not_found":
                raise
            data, source_url = self.http.get_json(f"/api/activities/{activity_id}")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "assignment": _scrub_sensitive_fields(_ensure_dict(data, "作業詳情"), strip_html_fields=True),
        }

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
            data, source_url = self.http.get_json(
                "/api/org-bulletin/bulletins",
                params={"page": safe_page, "page_size": safe_size, "conditions": "{}"},
            )
        payload = _ensure_dict(data, "公告列表")
        bulletins = payload.get("bulletins")
        if not isinstance(bulletins, list):
            raise AppError("unexpected_upstream_schema", "TronClass 公告列表缺少 bulletins 陣列。")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(bulletins),
            "bulletins": _scrub_sensitive_fields(bulletins, strip_html_fields=True),
        }

    def list_notifications(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/alert/messages")
        payload = _ensure_dict(data, "系統通知")
        messages = payload.get("data", payload.get("messages"))
        if not isinstance(messages, list):
            raise AppError("unexpected_upstream_schema", "TronClass 系統通知缺少通知陣列。")
        return {
            "ok": True,
            "trust": "external",
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(messages),
            "messages": _scrub_sensitive_fields(messages, strip_html_fields=True),
        }

    def get_student_uid(self, *, refresh: bool = False) -> str:
        """Extract the student's TronClass alphanumeric UID from `/user/index` (with TTL cache)."""
        now = time.monotonic()
        if not refresh and self._app_cache_ttl > 0:
            with self._cache_lock:
                if self._cached_uid is not None and (now - self._cached_uid[1]) < self._app_cache_ttl:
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
        if self._app_cache_ttl > 0:
            with self._cache_lock:
                self._cached_uid = (uid, time.monotonic())
        return uid

    def _fetch_raw_permissions(self, *, refresh: bool = False) -> tuple[Any, str]:
        now = time.monotonic()
        if not refresh and self._app_cache_ttl > 0:
            with self._cache_lock:
                if (
                    self._cached_permissions is not None
                    and (now - self._cached_permissions[2]) < self._app_cache_ttl
                ):
                    return self._cached_permissions[0], self._cached_permissions[1]

        uid = self.get_student_uid(refresh=refresh)
        try:
            data, source_url = self.http.get_json(f"{APPS_PANEL_BASE_URL}/api/users/{uid}/permissions")
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            raise
        if self._app_cache_ttl > 0:
            with self._cache_lock:
                self._cached_permissions = (data, source_url, time.monotonic())
        return data, source_url

    @staticmethod
    def _sanitize_app_entry(app: dict[str, Any]) -> dict[str, Any]:
        raw_url = str(app.get("url") or app.get("href") or "").strip()
        parsed = urlparse(raw_url) if raw_url.startswith("http") else None
        qs = parse_qs(parsed.query) if parsed else {}
        cas_service = qs.get("service", [""])[0]
        service_parsed = urlparse(cas_service) if cas_service else None
        target_host = (
            service_parsed.hostname if service_parsed else (parsed.hostname if parsed else "")
        ) or ""
        target_path = (
            service_parsed.path if service_parsed else (parsed.path if parsed else "")
        ) or ""
        return {
            "code": app.get("code") or "",
            "name": app.get("name") or "",
            "traditional_name": app.get("traditional_name") or "",
            "english_name": app.get("english_name") or "",
            "target_host": target_host,
            "target_path": target_path,
            "via_cas_sso": bool(cas_service),
        }

    def list_campus_apps(self) -> dict[str, Any]:
        """List CityU Macau Application Center entries without exposing sensitive URL tokens."""
        data, source_url = self._fetch_raw_permissions()
        if isinstance(data, list):
            raw_groups = data
        elif isinstance(data, dict):
            raw_groups = data.get(
                "application_groups",
                data.get("groups", next((v for v in data.values() if isinstance(v, list)), [])),
            )
        else:
            raw_groups = []

        groups: list[dict[str, Any]] = []
        total_apps = 0
        for grp in raw_groups:
            if not isinstance(grp, dict):
                continue
            raw_apps = grp.get("applications") or grp.get("apps") or []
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
        if isinstance(data, list):
            raw_groups = data
        elif isinstance(data, dict):
            raw_groups = data.get(
                "application_groups",
                data.get("groups", next((v for v in data.values() if isinstance(v, list)), [])),
            )
        else:
            return None

        lowered = tuple(k.lower() for k in keywords)
        for grp in raw_groups:
            if not isinstance(grp, dict):
                continue
            for item in grp.get("applications") or grp.get("apps") or []:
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
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "grades": _scrub_sensitive_fields(_ensure_dict(data, "課程成績")),
        }

    def list_course_exams(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/exam-list")
        payload = _ensure_dict(data, "考試列表")
        exams = payload.get("exams")
        if not isinstance(exams, list):
            raise AppError("unexpected_upstream_schema", "TronClass 考試列表缺少 exams 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(exams),
            "exams": _scrub_sensitive_fields(exams),
        }

    def list_course_instructors(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/instructors")
        payload = _ensure_dict(data, "授課教師")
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
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/topic-categories")
        payload = _ensure_dict(data, "課程討論區")
        categories = payload.get("topic_categories")
        if not isinstance(categories, list):
            raise AppError("unexpected_upstream_schema", "TronClass 討論區缺少 topic_categories 陣列。")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(categories),
            "topic_categories": _scrub_sensitive_fields(categories),
        }

    def list_course_classrooms(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/classroom-list")
        payload = _ensure_dict(data, "課程線下課堂")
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
