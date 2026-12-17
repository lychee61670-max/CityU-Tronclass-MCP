"""Read-only TronClass API client for City University of Macau."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

from .config import APPS_PANEL_BASE_URL
from .errors import AppError
from .http_client import TronClassHttpClient

LOAD_APPS_UID_RE = re.compile(r"loadApps\([^,]+,\s*[^,]+,\s*['\"]([^'\"]+)['\"]")


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class TronClassClient:
    """High-level read-only wrapper over CityU TronClass REST endpoints."""

    def __init__(self, http_client: TronClassHttpClient) -> None:
        self.http = http_client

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
        semesters = data.get("semesters", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(semesters),
            "semesters": semesters,
        }

    def list_academic_years(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/my-academic-years")
        years = data.get("academic_years", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(years),
            "academic_years": years,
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
        courses = data.get("courses", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(courses),
            "courses": courses,
        }

    def get_course(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}")
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "course": data,
        }

    def get_course_modules(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/modules")
        modules = data.get("modules", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(modules),
            "modules": modules,
        }

    def list_course_materials(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(
            f"/api/courses/{course_id}/activities",
            params={"sub_course_id": 0},
        )
        activities = data.get("activities", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(activities),
            "activities": activities,
        }

    def list_todos(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/todos")
        todo_list = data.get("todo_list", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(todo_list),
            "todos": todo_list,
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
        items = data.get("homework_activities", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(items),
            "homework_activities": items,
            "meta": {k: v for k, v in data.items() if k != "homework_activities"} if isinstance(data, dict) else {},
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
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "assignment": data,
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
        bulletins = data.get("bulletins", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(bulletins),
            "bulletins": bulletins,
        }

    def list_notifications(self) -> dict[str, Any]:
        data, source_url = self.http.get_json("/api/alert/messages")
        messages = data.get("data", data.get("messages", [])) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(messages),
            "messages": messages,
        }

    def get_student_uid(self) -> str:
        """Extract the student's TronClass alphanumeric UID from `/user/index`."""
        resp = self.http.get_raw("/user/index", accept="text/html")
        if resp.status_code != 200:
            raise AppError("uid_not_found", f"無法讀取 /user/index（HTTP {resp.status_code}）。")
        match = LOAD_APPS_UID_RE.search(resp.text)
        if not match:
            raise AppError("uid_not_found", "無法從 /user/index 解析應用中心 UID。")
        return match.group(1).strip()

    def _fetch_raw_permissions(self) -> tuple[Any, str]:
        uid = self.get_student_uid()
        return self.http.get_json(f"{APPS_PANEL_BASE_URL}/api/users/{uid}/permissions")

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
            "grades": data,
        }

    def list_course_exams(self, course_id: int) -> dict[str, Any]:
        data, source_url = self.http.get_json(f"/api/courses/{course_id}/exam-list")
        exams = data.get("exams", []) if isinstance(data, dict) else []
        return {
            "ok": True,
            "source_url": source_url,
            "fetched_at": _now_iso(),
            "count": len(exams),
            "exams": exams,
        }
