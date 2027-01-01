"""Bounded, read-only TronClass task aggregation and shared calendar selection.

Only task metadata is copied from the student-facing lists. In particular, an
activity detail can include the instructor's reference answer and grading data.
Never echo that payload or use the existence of a rubric as a completion flag.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .config import BASE_URL, DEFAULT_TIMEZONE
from .errors import AppError
from .ics_export import (
    PURE_DATE_RE,
    _parse_iso_datetime,
    additional_reminders,
    build_todos_ics,
    resolve_safe_ics_output_path,
    write_ics_file,
)
from .materials import activity_source, activity_visible
from .privacy import html_to_plain_text, scrub_private_text
from .tool_policy import WITHHELD_TOOLS

if TYPE_CHECKING:
    from .tronclass import TronClassClient

_TZ = ZoneInfo(DEFAULT_TIMEZONE)
_TODOS = "list_todos"
_ASSIGNMENTS = "list_course_assignments"
_EXAMS = "list_course_exams"
_COURSES = "list_courses"
_DETAIL = "get_assignment_detail"
_PAGE_SIZE = 50
_MAX_CALLS = 48
_MAX_ROWS = 500
_KINDS = {"assignment", "exam", "other"}
_STATUSES = {"pending", "submitted", "completed", "unknown", "actionable"}
_ACTION_LABEL = {"peer_review": "互評", "resubmit": "重交", "make_up": "補交"}


def _positive(value: Any) -> int | None:
    if isinstance(value, str) and re.fullmatch("[1-9][0-9]{0,17}", value):
        value = int(value)
    return value if type(value) is int and value > 0 else None


def _text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = html_to_plain_text(value[:4096], max_chars=4096)
    # Users can put arbitrary HTML and private links in titles.
    return " ".join(scrub_private_text(text).split())[:500]


def _hash(value: Any) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def task_status(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Reconcile explicit state only. A UI option or a count is not a receipt."""
    conflicts: list[str] = []

    def flag(name: str, *aliases: str) -> bool | None:
        values = {row[key] for row in records for key in (name, *aliases) if isinstance(row.get(key), bool)}
        if len(values) > 1:
            conflicts.append(name)
        return next(iter(values)) if len(values) == 1 else None

    submitted = flag("submitted", "is_submitted")
    completed = flag("completed", "is_completed")
    group = flag("submit_by_group")
    review = flag("peer_review_pending")
    resubmit = flag("resubmit_required", "requires_resubmission")
    make_up = flag("need_make_up")
    can_make_up = flag("can_make_up_homework")
    follow_up = []
    if review:
        follow_up.append("peer_review")
    if resubmit:
        follow_up.append("resubmit")
    if make_up and can_make_up:
        follow_up.append("make_up")
    if completed and (follow_up or submitted is False):
        conflicts.append("completed")
    if conflicts:
        status, label = "unknown", "狀態證據衝突，請核對"
        follow_up = []
    elif follow_up:
        label = ("已交，" if submitted else "") + "、".join(_ACTION_LABEL[k] for k in follow_up) + "待完成"
        status = "pending"
    elif completed:
        status, label = "completed", "已完成"
    elif group:
        status, label = "unknown", "小組提交，需核對本人完成狀態"
    elif submitted:
        status, label = "submitted", "已提交"
    elif submitted is False:
        status, label = "pending", "未交"
    elif completed is False:
        status, label = "pending", "未完成"
    else:
        status, label = "unknown", "個人狀態未知"
    return {
        "status": status,
        "status_label": label,
        "submitted": submitted,
        "completed": completed,
        "submit_by_group": group,
        "peer_review_pending": review,
        "resubmit_required": resubmit,
        "need_make_up": make_up,
        "can_make_up_homework": can_make_up,
        "follow_up": follow_up,
        "conflicts": conflicts,
    }


def _parse_when(raw: Any) -> datetime | None:
    if (
        not isinstance(raw, str)
        or len(raw) > 80
        or not re.fullmatch(
            r"\d{4}-\d\d-\d\d(?:[ Tt]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:[Zz]|[+-]\d\d:?[0-5]\d)?)?",
            raw.strip(),
        )
    ):
        return None
    try:
        parsed = _parse_iso_datetime(raw, _TZ)
    except OverflowError:
        return None
    return parsed if parsed and 1 < parsed.year < 9999 else None


def _date(value: str) -> date:
    try:
        if PURE_DATE_RE.fullmatch(value.strip()):
            return date.fromisoformat(value.strip())
    except ValueError:
        pass
    raise AppError("invalid_date", "日期須為有效的 YYYY-MM-DD。")


@dataclass(frozen=True)
class _Record:
    source: str
    row: dict[str, Any]
    course_id: int | None
    kind: str
    activity_id: int | None

    @property
    def identity(self) -> str:
        if self.course_id and self.activity_id:
            return f"{self.kind}:{self.course_id}:{self.activity_id}"
        return ""


def _deadline(records: list[_Record], fields: tuple[str, ...]) -> dict[str, Any]:
    """Select the first usable field per row, preserving disagreements."""
    evidence = []
    values: set[str] = set()
    invalid = False
    for record in records:
        chosen = False
        for field in fields:
            raw = record.row.get(field)
            if raw is None or isinstance(raw, str) and not raw.strip():
                continue
            parsed = _parse_when(raw)
            if not parsed:
                invalid = True
                evidence.append({"source": record.source, "field": field, "invalid": True})
                continue
            if not chosen:
                values.add(parsed.isoformat())
            evidence.append(
                {
                    "source": record.source,
                    "field": field,
                    "raw": raw.strip(),
                    "precision": "date" if PURE_DATE_RE.fullmatch(raw.strip()) else "datetime",
                    "at": parsed.isoformat(),
                    "primary": not chosen,
                }
            )
            chosen = True
    if len(values) > 1:
        precision = "conflict"
    elif values:
        precision = (
            "date" if any(e.get("primary") and e["precision"] == "date" for e in evidence) else "datetime"
        )
    else:
        precision = "invalid" if invalid else "missing"
    return {
        "due_at": next(iter(values)) if len(values) == 1 else None,
        "due_precision": precision,
        "deadline_evidence": evidence,
    }


def _regular_deadline(records: list[_Record]) -> dict[str, Any]:
    return _deadline(records, ("end_time", "due_date", "deadline"))


def _matches_todo(todo: _Record, row: _Record) -> bool:
    """A bare todo.id is ambiguous. Require matching title and due instant as well."""
    title = todo.row.get("title")
    due = _regular_deadline([todo])["due_at"]
    return bool(
        isinstance(title, str)
        and title.strip()
        and title == row.row.get("title")
        and due
        and due == _regular_deadline([row])["due_at"]
    )


def _group(records: list[_Record]) -> list[tuple[str, list[_Record]]]:
    groups: dict[str, list[_Record]] = {}
    for row in records:
        if row.source != _TODOS:
            groups.setdefault(row.identity or f"#{len(groups)}", []).append(row)
    for todo in records:
        if todo.source != _TODOS:
            continue
        key = todo.identity
        if not key:
            todo_id = _positive(todo.row.get("id"))
            if todo.course_id and todo_id:
                candidate = f"{todo.kind}:{todo.course_id}:{todo_id}"
                if candidate in groups and _matches_todo(todo, groups[candidate][0]):
                    key = candidate
                else:
                    key = f"todo:{todo.kind}:{todo.course_id}:{todo_id}"
        groups.setdefault(key or f"#{len(groups)}", []).append(todo)
    return [("" if k.startswith("#") else k, v) for k, v in groups.items()]


def _requirement_digest(records: list[_Record]) -> str:
    for record in records:
        data = record.row.get("data")
        if isinstance(data, dict) and isinstance(data.get("description"), str):
            return _hash(data["description"])
    return ""


def _normalize(key: str, records: list[_Record], course_name: str, now: datetime) -> dict[str, Any]:
    first = records[0]
    course_id = first.course_id
    rows = [r.row for r in records]
    signals = task_status(rows)
    deadline = _regular_deadline(records)
    opening = _deadline(records, ("start_time",))
    actions = []
    for action in signals["follow_up"]:
        field = {
            "peer_review": "peer_review_end_time",
            "resubmit": "resubmit_end_time",
            "make_up": "make_up_closed_time",
        }[action]
        actions.append({"action": action, **_deadline(records, (field,))})
    if not actions:
        actions.append(
            {"action": "deadline", "due_at": deadline["due_at"], "due_precision": deadline["due_precision"]}
        )
    # Keep the original deadline distinct from an individual follow-up window.
    starts = datetime.fromisoformat(opening["due_at"]) if opening["due_at"] else None
    # Never apply the date-only 23:59 *deadline* convention to an opening.
    starts_day = starts.date() if starts and opening["due_precision"] == "date" else None
    if starts_day:
        starts = None
    ends = datetime.fromisoformat(deadline["due_at"]) if deadline["due_at"] else None
    closed = {r["is_closed"] for r in rows if isinstance(r.get("is_closed"), bool)}
    if len(closed) > 1:
        time_status = "unknown"
    elif closed == {True}:
        time_status = "closed"
    elif (starts and starts > now) or (starts_day and starts_day > now.date()):
        time_status = "not_started"
    elif ends and ends < now:
        time_status = "past_due"
    elif any(r.get("is_in_progress") is True for r in rows):
        time_status = "open"
    else:
        time_status = "unknown"

    state_fields = (
        "submitted",
        "is_submitted",
        "is_completed",
        "completed",
        "submit_by_group",
        "peer_review_pending",
        "resubmit_required",
        "requires_resubmission",
        "need_make_up",
        "can_make_up_homework",
        "is_closed",
        "is_in_progress",
    )
    evidence = []
    for record in records:
        flags = {k: record.row[k] for k in state_fields if isinstance(record.row.get(k), bool)}
        evidence.append({"source": record.source, "id": _positive(record.row.get("id")), **flags})
    limit = first.row.get("limit_time")
    raw_type = _text(first.row.get("type"))
    return {
        "key": key,
        "type": first.kind,
        "source_type": raw_type if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", raw_type) else "todo",
        "title": _text(first.row.get("title")) or "未命名待辦",
        "course_id": course_id,
        "course_name": course_name
        or next((_text(r["course_name"]) for r in rows if r.get("course_name")), ""),
        "course_url": f"{BASE_URL}/course/{course_id}/content#/" if course_id else "",
        "activity_id": first.activity_id,
        "sources": list(dict.fromkeys(r.source for r in records)),
        "state_evidence": evidence,
        "requirement_digest": _requirement_digest(records),
        "completion_criterion_key": _text(first.row.get("completion_criterion_key")),
        "start_at": starts.isoformat() if starts else None,
        "start_date": starts_day.isoformat() if starts_day else None,
        "start_precision": opening["due_precision"],
        "time_status": time_status,
        "limit_time_raw": limit if type(limit) in (int, float) and limit > 0 else None,
        "is_overdue": ends < now if ends else None,
        **deadline,
        **signals,
        "actions": actions,
    }


class TaskReader:
    """Collect bounded source rows, retaining pagination and error evidence."""

    def __init__(self, client: TronClassClient, disabled: frozenset[str], task_type: str):
        self.client = client
        self.disabled = disabled
        self.task_type = task_type
        self.calls = 0
        self.gaps: list[dict[str, Any]] = []
        self.reads: list[dict[str, Any]] = []
        self.records: list[_Record] = []
        self.names: dict[int, str] = {}
        self.checked: list[int] = []
        self.unchecked: list[int] = []
        self.outside = 0
        self.filtered: Counter[str] = Counter()
        self.first_error = ""

    def gap(self, source: str, reason: str, **scope: Any) -> None:
        item = {"source": source, "reason": reason, **scope}
        if item not in self.gaps:
            self.gaps.append(item)

    def read(self, source: str, field: str, **args: int | str) -> dict[str, Any] | None:
        if source in self.disabled:
            self.gap(source, "disabled")
            return None
        if self.calls >= _MAX_CALLS or len(self.records) >= _MAX_ROWS:
            self.gap(source, "budget_exhausted", **args)
            return None
        self.calls += 1
        try:
            payload = getattr(self.client, source)(**args)
        except AppError as exc:
            reason = exc.code if re.fullmatch(r"[a-z_]{1,64}", exc.code) else "source_error"
        except Exception:
            reason = "source_error"
        else:
            body = payload.get(field) if isinstance(payload, dict) else None
            if isinstance(body, dict if source == _DETAIL else list) and payload.get("ok", True):
                if payload.get("complete") is False:
                    self.gap(source, "incomplete", **args)
                stamp = _parse_when(payload.get("fetched_at"))
                self.reads.append(
                    {
                        "source": source,
                        **args,
                        "count": 1 if source == _DETAIL else len(body),
                        "fetched_at": stamp.isoformat() if stamp else None,
                    }
                )
                return payload
            reason = "unexpected_upstream_schema"
        if not self.first_error:
            self.first_error = reason
        self.gap(source, reason, **args)
        return None

    def add_rows(
        self,
        source: str,
        rows: list[Any],
        *,
        only: list[int] | None = None,
        course_id: int | None = None,
    ) -> None:
        for row in rows:
            if len(self.records) >= _MAX_ROWS:
                self.gap(source, "row_limit", course_id=course_id)
                return
            if not isinstance(row, dict):
                self.gap(source, "invalid_row", course_id=course_id)
                continue
            if source == _TODOS:
                kind = {_ASSIGNMENTS: "assignment", _EXAMS: "exam"}.get(activity_source(row), "other")
                if self.task_type not in {"all", kind}:
                    self.filtered["task_type"] += 1
                    continue
                cid = _positive(row.get("course_id"))
                if only is not None and cid not in only:
                    self.filtered["course"] += 1
                    continue
                activity_id = _positive(row.get("activity_id"))
            else:
                cid = course_id
                if row.get("course_id") is not None and _positive(row["course_id"]) != cid:
                    self.gap(source, "course_mismatch", course_id=cid)
                    continue
                if (row.get("type") or row.get("activity_type")) and activity_source(row) != source:
                    self.gap(source, "unverified_activity", course_id=cid)
                    continue
                kind = "assignment" if source == _ASSIGNMENTS else "exam"
                activity_id = _positive(row.get("activity_id")) or _positive(row.get("id"))
                if _positive(row.get("id")) not in {None, activity_id}:
                    self.gap(source, "unverified_activity", course_id=cid)
                    continue
            if not activity_visible(row, self.disabled):
                if activity_source(row) in self.disabled:
                    protected = activity_source(row)
                    self.gap(source if protected in WITHHELD_TOOLS else protected, "disabled")
                continue
            if self.task_type in {"all", kind}:
                self.records.append(_Record(source, row, cid, kind, activity_id))

    def courses(self, first: date, last: date) -> list[int]:
        # During the semester break "ongoing" can be empty even though next
        # week's courses have already opened for assignments.
        ids = list(dict.fromkeys(r.course_id for r in self.records if r.course_id))
        result = self.read(_COURSES, "courses", status="all")
        for row in result["courses"] if result else []:
            cid = _positive(row.get("id")) if isinstance(row, dict) else None
            if not cid:
                self.gap(_COURSES, "invalid_course")
                continue
            self.names[cid] = _text(row.get("name"))
            if cid in ids:
                continue
            start, end = _parse_when(row.get("start_date")), _parse_when(row.get("end_date"))
            if (start and start.date() > last) or (end and end.date() < first):
                self.outside += 1
                continue
            ids.append(cid)
        return ids

    def assignments(self, cid: int, max_pages: int) -> None:
        seen: set[int] = set()
        total = None
        pages = None
        promised = False
        n = 0
        for page in range(1, max_pages + 1):
            result = self.read(
                _ASSIGNMENTS, "homework_activities", course_id=cid, page=page, page_size=_PAGE_SIZE
            )
            if result is None:
                return
            rows = result["homework_activities"]
            if not rows and promised:
                self.gap(_ASSIGNMENTS, "early_end", course_id=cid, page=page)
                return
            meta = result.get("meta") or {}
            if not isinstance(meta, dict):
                self.gap(_ASSIGNMENTS, "invalid_pagination", course_id=cid, page=page)
                meta = {}
            declared = meta.get("total")
            if isinstance(declared, str) and re.fullmatch("[0-9]{1,12}", declared):
                declared = int(declared)
            if type(declared) is int and declared >= 0:
                if total is not None and declared != total:
                    self.gap(_ASSIGNMENTS, "total_changed", course_id=cid)
                total = declared
            elif declared is not None:
                self.gap(_ASSIGNMENTS, "invalid_pagination", course_id=cid, page=page)
            page_count = _positive(meta.get("pages")) or _positive(meta.get("total_pages"))
            if page_count is not None:
                if pages is not None and page_count != pages:
                    self.gap(_ASSIGNMENTS, "pages_changed", course_id=cid)
                pages = page_count
            elif any(meta.get(k) not in (None, 0, "0") for k in ("pages", "total_pages")):
                self.gap(_ASSIGNMENTS, "invalid_pagination", course_id=cid, page=page)
            size = _positive(meta.get("page_size")) or _PAGE_SIZE
            ids = [i for r in rows if isinstance(r, dict) and (i := _positive(r.get("id")))]
            if len(ids) != len(set(ids)) or seen.intersection(ids):
                self.gap(_ASSIGNMENTS, "overlap", course_id=cid, page=page)
                if ids and set(ids) <= seen and len(ids) == len(rows):
                    return
            seen.update(ids)
            self.add_rows(_ASSIGNMENTS, rows, course_id=cid)
            n += len(rows)
            if total is not None and n > total:
                self.gap(_ASSIGNMENTS, "inconsistent_total", course_id=cid)
            if rows and _positive(meta.get("page")) not in {None, page}:
                self.gap(_ASSIGNMENTS, "wrong_page", course_id=cid, page=page)
                return
            has_more = meta.get("has_more", result.get("has_more"))
            promised = bool(pages and pages > page or total is not None and n < total or has_more is True)
            more = promised or (
                pages is None and total is None and len(rows) >= size and has_more is not False
            )
            if not more:
                return
            if not rows:
                self.gap(_ASSIGNMENTS, "early_end", course_id=cid, page=page)
                return
        self.gap(_ASSIGNMENTS, "page_limit", course_id=cid, page=max_pages)

    def details(self, groups: list[tuple[str, list[_Record]]], max_details: int) -> None:
        for _, records in groups:
            first = records[0]
            if first.kind != "assignment" or not first.course_id or not first.activity_id:
                continue
            if task_status([r.row for r in records])["status"] != "unknown" and _regular_deadline(records)[
                "due_precision"
            ] not in {"conflict", "invalid"}:
                continue
            if max_details == 0:
                self.gap(_DETAIL, "detail_limit")
                return
            max_details -= 1
            args = {"course_id": first.course_id, "activity_id": first.activity_id}
            result = self.read(_DETAIL, "assignment", **args)
            if not result:
                continue
            detail = result["assignment"]
            if (
                _positive(result.get("course_id")) != first.course_id
                or _positive(detail.get("course_id", first.course_id)) != first.course_id
                or _positive(detail.get("id")) != first.activity_id
                or _positive(detail.get("activity_id", first.activity_id)) != first.activity_id
                or (
                    (detail.get("type") or detail.get("activity_type"))
                    and activity_source(detail) != _ASSIGNMENTS
                )
                or not activity_visible(detail, self.disabled)
            ):
                self.gap(_DETAIL, "activity_mismatch", **args)
                continue
            fallback = "/api/activities/" in str(result.get("source_url"))
            self.reads[-1]["activity_fallback"] = fallback
            if fallback:
                # An activity definition describes the class. Its flags are not
                # verified student-specific receipts, scores or follow-up obligations.
                metadata = {
                    "id",
                    "start_time",
                    "end_time",
                    "due_date",
                    "deadline",
                    "is_closed",
                    "is_in_progress",
                    "submit_by_group",
                }
                detail = {name: value for name, value in detail.items() if name in metadata}
            records.append(_Record(_DETAIL, detail, first.course_id, first.kind, first.activity_id))

    def coverage(self) -> dict[str, Any]:
        return {
            "complete": not self.gaps,
            "gaps": self.gaps,
            "reads": self.reads,
            "checked_course_ids": self.checked,
            "unchecked_course_ids": self.unchecked,
            "outside_window_course_count": self.outside,
            "source_call_count": self.calls,
            "source_call_budget": _MAX_CALLS,
            "row_limit": _MAX_ROWS,
        }


def _select(
    tasks: list[dict[str, Any]],
    status: str,
    first: date | None,
    last: date | None,
    include_undated: bool,
    now: datetime,
    from_now: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    selected = []
    skipped: Counter[str] = Counter()
    for task in tasks:
        if status == "actionable":
            if task["status"] != "pending":
                skipped[f"status_{task['status']}"] += 1
                continue
            if task["time_status"] in {"closed", "past_due"} and not task["follow_up"]:
                skipped["closed_or_past_due"] += 1
                continue
        elif status not in {"all", task["status"]}:
            skipped[f"status_{task['status']}"] += 1
            continue
        actions = []
        for action in task["actions"]:
            if not action["due_at"]:
                if not include_undated:
                    skipped[action["due_precision"]] += 1
                    continue
            else:
                at = datetime.fromisoformat(action["due_at"])
                if (from_now or status == "actionable") and at < now:
                    skipped["past_due"] += 1
                    continue
                day = at.date()
                if (first and day < first) or (last and day > last):
                    skipped["outside_date_range"] += 1
                    continue
            actions.append(action)
        if actions:
            selected.append({**task, "actions": actions})

    def order(item: dict[str, Any]) -> tuple[str, str]:
        return min(action["due_at"] or "~" for action in item["actions"]), item["key"]

    selected.sort(key=order)
    included = []
    undated: Counter[str] = Counter()
    for i, task in enumerate(selected):
        for action in task["actions"]:
            if action["due_at"]:
                included.append({"index": i, "action": action["action"], "due_at": action["due_at"]})
            else:
                undated[action["due_precision"]] += 1
    return selected, {
        "events_count": len(included),
        "included": included,
        "excluded_by_filter": dict(skipped),
        "skipped_without_due": sum(undated.values()),
        "skipped_by_reason": dict(undated),
        "status_counts": dict(Counter(t["status"] for t in selected)),
        "date_convention": "僅有日期的期限按澳門當日 23:59 匯出。截止提醒不代表正式考試時間。",
    }


def _signature(task: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "key",
        "type",
        "title",
        "course_id",
        "course_name",
        "source_type",
        "start_at",
        "start_date",
        "due_at",
        "submitted",
        "completed",
        "status",
        "actions",
        "state_evidence",
        "requirement_digest",
    )
    return {k: task.get(k) for k in fields}


def get_learning_tasks(
    tc: TronClassClient,
    *,
    disabled: frozenset[str] = frozenset(),
    course_ids: list[int] | None = None,
    mode: str = "courses",
    task_type: str = "all",
    status: str = "all",
    start_date: str = "",
    end_date: str = "",
    include_overdue: bool = False,
    include_undated: bool = True,
    max_courses: int = 8,
    max_pages: int = 3,
    max_details: int = 5,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Query a bounded task slice and produce its exact calendar preview."""
    if (
        mode not in {"todos", "courses", "details"}
        or task_type not in _KINDS | {"all"}
        or status not in _STATUSES | {"all"}
    ):
        raise AppError("invalid_task_filter", "不支援的查詢模式、任務類型或狀態。")
    if not (1 <= max_courses <= 20 and 1 <= max_pages <= 5 and 0 <= max_details <= 10):
        raise AppError("invalid_task_budget", "請檢查課程、頁數及詳情上限。")
    if course_ids is not None:
        if not course_ids or len(course_ids) > 100 or any(type(i) is not int or i < 1 for i in course_ids):
            raise AppError("invalid_course_id", "請提供 1–100 個有效的正整數課程 ID。")
        course_ids = list(dict.fromkeys(course_ids))
    current = now or datetime.now(_TZ)
    current = current.astimezone(_TZ) if current.tzinfo else current.replace(tzinfo=_TZ)
    first = _date(start_date) if start_date else None
    last = _date(end_date) if end_date else None
    if mode != "todos":
        anchor = first or current.date()
        if not last:
            try:
                last = anchor + timedelta(days=13)
            except OverflowError as exc:
                raise AppError("invalid_date", "查詢區間超出日期範圍。") from exc
        if not first and not include_overdue:
            first = anchor
    if first and last and last < first:
        raise AppError("invalid_date_range", "結束日期不能早於開始日期。")
    reader = TaskReader(tc, disabled, task_type)
    todos = reader.read(_TODOS, "todos")
    if todos:
        reader.add_rows(_TODOS, todos["todos"], only=course_ids)
    if mode != "todos" and task_type != "other":
        anchor = min(last, current.date())
        ids = course_ids or reader.courses(first or anchor, last)
        reader.unchecked.extend(ids[max_courses:])
        if reader.unchecked:
            reader.gap(_COURSES, "course_limit")
        for cid in ids[:max_courses]:
            before = len(reader.reads)
            if task_type in {"all", "assignment"}:
                reader.assignments(cid, max_pages)
            if task_type in {"all", "exam"}:
                exams = reader.read(_EXAMS, "exams", course_id=cid)
                if exams:
                    reader.add_rows(_EXAMS, exams["exams"], course_id=cid)
            (reader.checked if len(reader.reads) > before else reader.unchecked).append(cid)
    if not reader.reads:
        code = reader.first_error or "source_disabled"
        raise AppError(
            code,
            "未能讀取任何任務來源，請檢查可用工具及登入狀態。",
            details={"coverage": reader.coverage()},
        )
    groups = _group(reader.records)
    if mode == "details":
        reader.details(groups, max_details)
    tasks = [_normalize(key, rows, reader.names.get(rows[0].course_id, ""), current) for key, rows in groups]
    from_now = mode != "todos" and not start_date and not include_overdue
    selected, preview = _select(tasks, status, first, last, include_undated, current, from_now)
    preview["excluded_by_filter"].update(reader.filtered)
    preview["deduplicated_records"] = len(reader.records) - len(tasks)
    first_at = current if from_now else datetime.combine(first, time.min, _TZ) if first else None
    last_at = datetime.combine(last, time.max, _TZ) if last else None
    return {
        "ok": True,
        "trust": "external",
        "fetched_at": current.isoformat(),
        "timezone": DEFAULT_TIMEZONE,
        "window": {
            "start_at": first_at.isoformat() if first_at else None,
            "end_at": last_at.isoformat() if last_at else None,
            "inclusive": True,
        },
        "scope": {
            "mode": mode,
            "task_type": task_type,
            "status": status,
            "course_ids": course_ids,
            "start_date": first.isoformat() if first else None,
            "end_date": last.isoformat() if last else None,
            "include_undated": include_undated,
            "include_overdue": include_overdue,
            "max_courses": max_courses,
            "max_pages": max_pages,
            "max_details": max_details,
        },
        "coverage": reader.coverage(),
        "tasks": selected,
        "count": len(selected),
        "undated_indices": [i for i, t in enumerate(selected) if not any(a["due_at"] for a in t["actions"])],
        "calendar_preview": preview,
        "selection_id": _hash([_signature(t) for t in selected]),
        "scope_note": "僅涵蓋所查的 TronClass 來源。無結果不代表已全部完成，也不代表沒有學院正式考試。",
    }


def _selection_diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    previous = {t["key"]: _signature(t) for t in before["tasks"] if t["key"]}
    current = {t["key"]: _signature(t) for t in after["tasks"] if t["key"]}
    changed = sorted(k for k in previous.keys() & current.keys() if previous[k] != current[k])
    return {
        "same_selection": before["selection_id"] == after["selection_id"],
        "current_coverage_complete": after["coverage"]["complete"],
        "current_gaps": after["coverage"]["gaps"],
        "new_keys": sorted(current.keys() - previous.keys()),
        "not_observed_keys": sorted(previous.keys() - current.keys()),
        "changed_keys": changed,
        "changed_fields": [
            {
                "key": key,
                "fields": sorted(field for field, old in previous[key].items() if old != current[key][field]),
                "previous_due_at": previous[key]["due_at"],
                "current_due_at": current[key]["due_at"],
                "previous_status": previous[key]["status"],
                "current_status": current[key]["status"],
            }
            for key in changed
        ],
        "unkeyed_before": len(before["tasks"]) - len(previous),
        "unkeyed_after": len(after["tasks"]) - len(current),
        "note": "匯出原預覽。新查詢未見的項目可能受篩選、分頁或權限影響，不能據此推斷已刪除。",
    }


def _calendar_rows(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for task in tasks:
        for action in task["actions"]:
            kind = action["action"]
            label = _ACTION_LABEL.get(kind)
            identifier = next((record["id"] for record in task["state_evidence"] if record["id"]), None)
            rows.append(
                {
                    "id": f"{identifier}-{kind}" if label and identifier else identifier,
                    "type": task["source_type"],
                    "course_id": task["course_id"],
                    "course_name": task["course_name"],
                    "title": f"{label}：{task['title']}" if label else task["title"],
                    "end_time": action["due_at"],
                    "due_precision": action["due_precision"],
                }
            )
    return rows


def prepare_task_calendar(
    result: dict[str, Any],
    *,
    output_path: str = "",
    reminder_minutes: int = 60,
    calendar_name: str = "CityU Macau 作業 DDL",
    overwrite: bool = False,
    include_content: bool = False,
    preview: bool = False,
    expected_selection_id: str = "",
    extra_reminders: list[int] | None = None,
    previous_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render exactly the server's selection. A fresh observation never changes a saved preview."""
    selection = previous_result if previous_result is not None else result
    if expected_selection_id and (
        selection["selection_id"] != expected_selection_id or result["selection_id"] != expected_selection_id
    ):
        raise AppError(
            "task_selection_changed",
            "篩選結果已變動，請重新預覽後再匯出。",
            details={
                "selection_id": result["selection_id"],
                "calendar_preview": result["calendar_preview"],
                "coverage": result["coverage"],
            },
        )
    if type(reminder_minutes) is not int or not 0 <= reminder_minutes <= 10080:
        raise AppError("invalid_reminder", "主提醒須為 0–10080 分鐘。")
    extra = additional_reminders(reminder_minutes, extra_reminders)

    plan = selection["calendar_preview"]
    payload = {
        "ok": True,
        "preview": preview,
        "calendar_preview": plan,
        "selection_id": selection["selection_id"],
        "coverage": selection["coverage"],
        "scope": selection["scope"],
        "window": selection["window"],
        "reminders": [v for v in (reminder_minutes, *extra) if v > 0],
        "output_path": None,
        "relative_base_dir": None,
    }
    if previous_result is not None:
        payload["comparison"] = _selection_diff(previous_result, result)
    if preview:
        payload["tasks"] = selection["tasks"]
        return payload
    if not plan["events_count"]:
        raise AppError(
            "empty_calendar_events",
            "沒有可匯出的有效截止時間，未建立檔案。",
            details={"calendar_preview": plan, "coverage": selection["coverage"]},
        )
    target = root = None
    if output_path.strip():
        target, root = resolve_safe_ics_output_path(output_path, allow_overwrite=overwrite, include_cwd=False)
    text, summary = build_todos_ics(
        _calendar_rows(selection["tasks"]),
        reminder_minutes=reminder_minutes,
        calendar_name=calendar_name,
        extra_reminders=extra_reminders,
    )
    if summary["events_created"] != plan["events_count"]:
        raise AppError("calendar_selection_mismatch", "預覽事件數與匯出不一致，未寫入檔案。")
    payload["summary"] = summary
    if target is not None and root is not None:
        payload["output_path"] = str(write_ics_file(text, target, overwrite=overwrite, allowed_roots=[root]))
        payload["relative_base_dir"] = str(root)
    if not target or include_content:
        payload["ics_content"] = text
    else:
        payload["ics_content_omitted"] = True
    return payload
