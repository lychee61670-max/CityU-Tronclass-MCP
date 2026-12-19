"""Read-only TronClass API client for City University of Macau."""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from .attendance import build_course_attendance
from .config import APPS_PANEL_BASE_URL
from .errors import AppError
from .http_client import TronClassHttpClient
from .privacy import html_to_plain_text
from .privacy import scrub_sensitive_fields as _scrub_sensitive_fields

LOAD_APPS_UID_RE = re.compile(r"loadApps\([^,]+,\s*[^,]+,\s*['\"]([^'\"]+)['\"]")
INTERNAL_USER_ID_RE = re.compile(
    r"globalData\s*=\s*\{.*?\buser\s*:\s*\{[^{}]*?\bid\s*:\s*['\"]?(\d+)",
    re.DOTALL,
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


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _ensure_dict(data: Any, context: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise AppError(
            "unexpected_upstream_schema",
            f"TronClass {context} 回傳非預期的資料結構（{type(data).__name__}）。",
        )
    return data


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


def _sanitize_discussion_topic(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    output: dict[str, Any] = {}
    field_map = (
        ("id", "topic_id"),
        ("title", "title"),
        ("created_at", "created_at"),
        ("updated_at", "updated_at"),
        ("group_id", "group_id"),
        ("activity_id", "activity_id"),
        ("category_id", "category_id"),
        ("reply_count", "reply_count"),
        ("unread_reply_count", "unread_reply_count"),
        ("like_count", "like_count"),
        ("has_matched_replies", "has_matched_replies"),
        ("is_pinned", "is_pinned"),
        ("is_essence", "is_essence"),
        ("is_closed", "is_closed"),
    )
    for source, target in field_map:
        if source in item:
            output[target] = _scrub_sensitive_fields(item[source])
    if isinstance(item.get("content"), str):
        output["content"] = html_to_plain_text(item["content"], max_chars=4000)
    uploads = item.get("uploads")
    if isinstance(uploads, list):
        output["attachment_count"] = len(uploads)
    return output


def _sanitize_discussion_reply(item: Any, *, depth: int = 0) -> dict[str, Any]:
    if not isinstance(item, dict) or depth > 2:
        return {}
    output: dict[str, Any] = {}
    field_map = (
        ("id", "reply_id"),
        ("topic_id", "topic_id"),
        ("created_at", "created_at"),
        ("updated_at", "updated_at"),
        ("like_count", "like_count"),
        ("is_deleted", "is_deleted"),
    )
    for source, target in field_map:
        if source in item:
            output[target] = _scrub_sensitive_fields(item[source])
    if isinstance(item.get("content"), str):
        output["content"] = html_to_plain_text(item["content"], max_chars=4000)
    uploads = item.get("uploads")
    if isinstance(uploads, list):
        output["attachment_count"] = len(uploads)
    comments = item.get("comments")
    if isinstance(comments, list):
        output["comments"] = [
            entry
            for entry in (
                _sanitize_discussion_reply(comment, depth=depth + 1) for comment in comments
            )
            if entry
        ]
    return output


def _select_learning_metrics(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    return {
        key: _scrub_sensitive_fields(raw[key])
        for key in LEARNING_METRIC_FIELDS
        if key in raw
    }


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
        return (record.saved_at, record.auth_method, record.account_hint)

    def invalidate_cache(self) -> None:
        """Clear cached student UIDs and Application Center permissions."""
        with self._cache_lock:
            self._cached_uid = None
            self._cached_internal_uid = None
            self._cached_permissions = None

    def get_user_profile(self) -> dict[str, Any]:
        for path in ("/api/user", "/api/users/me"):
            try:
                data, source_url = self.http.get_json(path)
                return {
                    "ok": True,
                    "source_url": source_url,
                    "fetched_at": _now_iso(),
                    "user": _scrub_sensitive_fields(data, parent_key="user"),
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
        session_key = self._session_cache_key()
        if not refresh and self._app_cache_ttl > 0:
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
        if self._app_cache_ttl > 0:
            with self._cache_lock:
                self._cached_uid = (uid, time.monotonic(), session_key)
        return uid

    def _get_internal_user_id(self, *, refresh: bool = False) -> str:
        """Extract the numeric TronClass user ID from homepage `globalData` (never returned)."""
        now = time.monotonic()
        session_key = self._session_cache_key()
        if not refresh and self._app_cache_ttl > 0:
            with self._cache_lock:
                if (
                    self._cached_internal_uid is not None
                    and (now - self._cached_internal_uid[1]) < self._app_cache_ttl
                    and self._cached_internal_uid[2] == session_key
                ):
                    return self._cached_internal_uid[0]

        try:
            resp = self.http.get_raw("/", accept="text/html")
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            raise
        if resp.status_code != 200:
            raise AppError(
                "internal_user_id_not_found",
                f"無法讀取 TronClass 首頁（HTTP {resp.status_code}）。",
            )
        match = INTERNAL_USER_ID_RE.search(resp.text)
        if not match:
            raise AppError(
                "internal_user_id_not_found",
                "無法從 TronClass 首頁解析出席紀錄所需的內部帳號識別碼。",
            )
        internal_uid = match.group(1)
        if self._app_cache_ttl > 0:
            with self._cache_lock:
                self._cached_internal_uid = (internal_uid, time.monotonic(), session_key)
        return internal_uid

    def _fetch_raw_permissions(self, *, refresh: bool = False) -> tuple[Any, str]:
        now = time.monotonic()
        session_key = self._session_cache_key()
        if not refresh and self._app_cache_ttl > 0:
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
        if self._app_cache_ttl > 0:
            with self._cache_lock:
                self._cached_permissions = (data, source_url, time.monotonic(), session_key)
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
        data, source_url = self.http.get_json(
            f"/api/courses/{course_id}/topic-categories",
            params={
                "fields": DISCUSSION_CATEGORY_FIELDS,
                "include_group_topic_categories": "True",
            },
        )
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
        payload = _ensure_dict(data, "討論區主題")
        result = payload.get("result") if isinstance(payload.get("result"), dict) else payload
        raw_topics = result.get("topics") if isinstance(result, dict) else None
        if not isinstance(raw_topics, list):
            raise AppError("unexpected_upstream_schema", "TronClass 討論區回傳缺少 topics 陣列。")
        topics = [_sanitize_discussion_topic(item) for item in raw_topics if isinstance(item, dict)]
        activity_id = payload.get("activity_id")
        if activity_id is None and isinstance(result, dict):
            activity_id = result.get("activity_id")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "course_id": course_id,
            "category_id": category_id,
            "activity_id": activity_id,
            "page": safe_page,
            "page_size": safe_size,
            "pages": result.get("pages") if isinstance(result, dict) else None,
            "count": len(topics),
            "topics": topics,
        }

    def get_discussion_topic(self, topic_id: int, *, limit: int = 100) -> dict[str, Any]:
        """Fetch a TronClass forum topic with sanitized replies and nested comments."""
        if topic_id <= 0:
            raise AppError("invalid_id", "討論主題 ID 必須為正整數。")
        safe_limit = max(1, min(limit, 200))
        data, source_url = self.http.get_json(
            f"/api/topics/{topic_id}",
            params={
                "fields": DISCUSSION_TOPIC_DETAIL_FIELDS,
                "offset": 0,
                "limit": safe_limit,
            },
        )
        payload = _ensure_dict(data, "討論主題")
        topic = _sanitize_discussion_topic(payload)
        replies_out: list[dict[str, Any]] = []
        raw_replies = payload.get("replies")
        if isinstance(raw_replies, list):
            replies_out = [
                entry
                for entry in (
                    _sanitize_discussion_reply(reply)
                    for reply in raw_replies[:safe_limit]
                )
                if entry
            ]
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "topic": topic,
            "reply_count": len(replies_out),
            "replies": replies_out,
        }

    def get_course_learning_analytics(self, course_id: int) -> dict[str, Any]:
        """Fetch TronClass learning analytics summary for a course."""
        if course_id <= 0:
            raise AppError("invalid_course_id", "課程 ID 必須為正整數。")
        internal_uid = self._get_internal_user_id()
        data, _ = self.http.get_json(f"/api/stat/students/{internal_uid}/courses/{course_id}")
        payload = _ensure_dict(data, "學習分析")
        video_visits: list[Any] = []
        try:
            video_payload, _ = self.http.get_json(f"/api/stat/courses/{course_id}/video-visit")
        except AppError as exc:
            if exc.code not in {"not_found", "forbidden"}:
                raise
        else:
            if isinstance(video_payload, list):
                for item in video_payload[:100]:
                    if isinstance(item, dict):
                        filtered = {
                            key: value
                            for key, value in item.items()
                            if key
                            not in {
                                "user_id",
                                "student_id",
                                "user_name",
                                "username",
                                "name",
                                "nickname",
                                "email",
                                "student_no",
                                "student_number",
                                "created_by_id",
                                "created_for_id",
                            }
                        }
                        video_visits.append(_scrub_sensitive_fields(filtered))
                    elif isinstance(item, (str, int, float, bool)):
                        video_visits.append(item)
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

    def get_course_attendance(
        self,
        course_id: int,
        *,
        include_records: bool = True,
    ) -> dict[str, Any]:
        """Return native TronClass attendance rate, scored counts, and session records."""
        if course_id <= 0:
            raise AppError("invalid_course_id", "課程 ID 必須為正整數。")

        score_data, _ = self.http.get_json(f"/api/course/{course_id}/rollcall-score")
        try:
            setting_data, _ = self.http.get_json(f"/api/course/{course_id}/rollcall/setting")
        except AppError as exc:
            if exc.code != "not_found":
                raise
            setting_data = {}

        internal_uid = self._get_internal_user_id()
        try:
            records_data, _ = self.http.get_json(
                f"/api/course/{course_id}/student/{internal_uid}/rollcalls",
                params={"page": 1, "page_size": 1000},
            )
        except AppError as exc:
            if exc.code == "not_authenticated":
                self.invalidate_cache()
            raise

        records_payload = _ensure_dict(records_data, "課程出席紀錄")
        raw_records = records_payload.get("rollcalls")
        if not isinstance(raw_records, list):
            raise AppError("unexpected_upstream_schema", "TronClass 出席紀錄缺少 rollcalls 陣列。")

        attendance = build_course_attendance(
            _ensure_dict(score_data, "出席分數"),
            setting_data if isinstance(setting_data, dict) else {},
            raw_records,
            include_records=include_records,
        )
        return {
            "ok": True,
            "fetched_at": _now_iso(),
            "course_id": course_id,
            **attendance,
        }
