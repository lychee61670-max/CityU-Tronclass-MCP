"""Evidence behind a single course's learning summary, opt-in and read-only."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .config import BASE_URL
from .errors import AppError
from .learning_tasks import TaskReader, task_status
from .materials import activity_source, activity_visible
from .privacy import html_to_plain_text, normalize_key_name, scrub_private_text
from .tool_policy import WITHHELD_TOOLS
from .tronclass import TronClassClient

_MATERIALS = "list_course_materials"
_ASSIGNMENTS = "list_course_assignments"
_EXAMS = "list_course_exams"
_MODULES = "get_course_modules"
_GRADES = "list_course_grades"
_MAX_ACTIVITIES = 2000
Row = dict[str, Any]


def _visible_score(row: Row) -> bool:
    """Publication settings alone do not establish the release time."""
    return (
        row.get("submitted") is True
        and row.get("published", True) is True
        and row.get("score_published") is True
        and row.get("is_announce_score_time_passed") is True
        and row.get("can_show_score", True) is True
        and type(row.get("score")) in (int, float, str)
        and bool(re.fullmatch(r"-?[0-9]{1,8}(?:\.[0-9]{1,8})?", str(row["score"])))
    )


def protect_unpublished_scores(payload: Row, disabled: frozenset[str]) -> Row:
    """Keep the original list shape. Only release validated top-level assignment scores."""
    denied = _GRADES in disabled

    def clean(value: Any) -> Any:
        if isinstance(value, list):
            return [clean(v) for v in value]
        if not isinstance(value, dict):
            return value
        result = {}
        for key, child in value.items():
            # Most keys in nested activity trees cannot name a score.
            lower = str(key).lower()
            if "score" not in lower and "grade" not in lower:
                result[key] = clean(child)
                continue
            name = normalize_key_name(key)
            parts = name.split("_")
            sensitive = {"grade", "grades", "score", "scores"}
            if (parts[-1] in sensitive and name != "can_show_score") or (
                denied and sensitive.intersection(parts)
            ):
                result[key] = None
            else:
                result[key] = clean(child)
        return result

    result = clean(payload)
    if not denied and isinstance(payload.get("homework_activities"), list):
        for i, row in enumerate(payload["homework_activities"]):
            if isinstance(row, dict) and activity_visible(row, disabled) and _visible_score(row):
                result["homework_activities"][i]["score"] = row["score"]
    return result


def _positive_id(value: Any) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,17}", value):
        value = int(value)
    return value if type(value) is int and value > 0 else None


def _title(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = html_to_plain_text(value[:2000], max_chars=2000)
    return " ".join(scrub_private_text(text).split())[:200]


def _code(value: Any) -> str:
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,50}", value) else "unknown"


def _assignment_feedback(assignment: Row, material: Row, state: Row) -> Row:
    """Map only an authorized number. Never include a rubric body, answers or other users."""
    visible = (
        bool(material)
        and material.get("can_show_score") is True
        and material.get("score_published", True) is True
        and material.get("is_announce_score_time_passed", True) is True
        and not state["conflicts"]
        and _visible_score(assignment)
    )
    return {
        "score": assignment["score"] if visible else None,
        "score_evidence": (
            ["submitted", "score_published", "is_announce_score_time_passed", "can_show_score"]
            if visible
            else []
        ),
        "scope": "group_submission" if state["submit_by_group"] else "assignment",
        "grading_status": "published_score" if visible else "unknown",
    }


def _evidence(
    key: tuple[str, int],
    records: dict[str, Row],
    modules: dict[int, str],
    *,
    include_scores: bool,
) -> Row:
    kind, activity_id = key
    material = records.get(_MATERIALS, {})
    assignment = records.get(_ASSIGNMENTS, {})
    row = assignment or material or records[_EXAMS]
    module_id = _positive_id(row.get("module_id", material.get("module_id")))
    criteria = {
        _code(source["completion_criterion_key"])
        for source in records.values()
        if "completion_criterion_key" in source
    }
    criterion = next(iter(criteria)) if len(criteria) == 1 else "unknown"
    result: Row = {
        "activity_id": activity_id,
        "type": kind,
        "title": _title(row.get("title")),
        "sources": list(records),
        "completion_criterion_key": criterion,
        "module": {"id": module_id, "name": modules[module_id]} if module_id in modules else None,
        "criterion_met": None,
        "check_reason": None if criterion == "none" else "personal_evidence_missing",
    }
    if kind not in {"homework", "exam"}:
        return result
    # The material feed describes the class activity, but only the personal
    # assignment and exam feeds may supply student status flags.
    personal = assignment or records.get(_EXAMS, {})
    state = task_status([personal, {"submit_by_group": material.get("submit_by_group")}])
    result["state"] = state
    result["is_closed"] = row["is_closed"] if type(row.get("is_closed")) is bool else None
    if state["conflicts"] or len(criteria) > 1:
        result["check_reason"] = "conflicting_evidence"
    elif state["submit_by_group"]:
        result["check_reason"] = "group_submission"
    elif state["follow_up"]:
        result["check_reason"] = "follow_up"
    elif state["completed"] is not None:
        result["check_reason"] = None if state["completed"] else "incomplete"
    elif criterion == "submitted" and assignment and state["submitted"] is not None:
        # Evidence for the named condition, never an assertion of overall completion.
        result["criterion_met"] = state["submitted"]
        result["check_reason"] = None if state["submitted"] else "not_submitted"
    elif state["status"] == "unknown":
        result["check_reason"] = "personal_evidence_missing"
    if include_scores and kind == "homework":
        result["feedback"] = _assignment_feedback(assignment, material if len(criteria) < 2 else {}, state)
    return result


def with_activity_evidence(
    tc: TronClassClient,
    analytics: Row,
    *,
    disabled: frozenset[str] = frozenset(),
    offset: int = 0,
    limit: int = 100,
    include_assignment_scores: bool = False,
) -> Row:
    """Attach a bounded evidence list to existing analytics, retaining source gaps."""
    if "get_course_learning_analytics" in disabled:
        raise AppError("tool_disabled", "學習分析已停用。")
    course_id = _positive_id(analytics.get("course_id"))
    if not course_id or not 1 <= limit <= 100 or offset < 0:
        raise AppError("invalid_activity_query", "請核對課程 ID、活動分頁起點及筆數。")
    reader = TaskReader(tc, disabled, "all")
    materials = reader.read(_MATERIALS, "activities", course_id=course_id) or {}
    modules = {}
    if materials:
        result = reader.read(_MODULES, "modules", course_id=course_id) or {}
        for row in result.get("modules", []):
            if isinstance(row, dict) and not row.get("is_hidden") and (mid := _positive_id(row.get("id"))):
                modules[mid] = _title(row.get("name"))
    reader.assignments(course_id, max_pages=3)
    exams = reader.read(_EXAMS, "exams", course_id=course_id)
    if exams:
        reader.add_rows(_EXAMS, exams["exams"], course_id=course_id)
    if include_assignment_scores and _GRADES in disabled:
        reader.gap(_GRADES, "disabled")

    grouped: dict[tuple[str, int], dict[str, Row]] = {}
    ambiguous: set[tuple[str, int]] = set()

    def add(source: str, kind: str, activity_id: int | None, row: Row) -> None:
        if not activity_id:
            reader.gap(source, "invalid_activity_id")
            return
        key = (kind, activity_id)
        if key in ambiguous:
            return
        records = grouped.setdefault(key, {})
        if source in records and records[source] != row:
            ambiguous.add(key)
            del grouped[key]
            reader.gap(source, "ambiguous_activity_id")
        else:
            records[source] = row

    activities = materials.get("activities", [])
    if len(activities) > _MAX_ACTIVITIES:
        reader.gap(_MATERIALS, "row_limit")
    for row in activities[:_MAX_ACTIVITIES]:
        if not isinstance(row, dict) or _positive_id(row.get("course_id", course_id)) != course_id:
            reader.gap(_MATERIALS, "invalid_row")
            continue
        protected = activity_source(row)
        if protected in disabled:
            reader.gap(_MATERIALS if protected in WITHHELD_TOOLS else protected, "disabled")
        if not activity_visible(row, disabled):
            continue
        kind = _code(row.get("type"))
        add(_MATERIALS, kind, _positive_id(row.get("id")), row)
    for record in reader.records:
        kind = "homework" if record.kind == "assignment" else "exam"
        if (
            not activity_visible(record.row, disabled)
            or record.row.get("type", kind) != kind
            or _positive_id(record.row.get("id", record.activity_id)) != record.activity_id
        ):
            reader.gap(record.source, "unverified_activity")
            continue
        add(record.source, kind, record.activity_id, record.row)
    items = [
        _evidence(key, entries, modules, include_scores=include_assignment_scores and _GRADES not in disabled)
        for key, entries in grouped.items()
    ]
    items.sort(key=lambda item: item["check_reason"] is None)
    evidence = {
        "trust": "external",
        "course_url": f"{BASE_URL}/course/{course_id}/content#/",
        "count": len(items),
        "offset": offset,
        "limit": limit,
        "has_more": offset + limit < len(items),
        "items": items[offset : offset + limit],
        "criteria": dict(Counter(item["completion_criterion_key"] for item in items)),
        "check_reasons": dict(Counter(item["check_reason"] for item in items if item["check_reason"])),
        "coverage": {
            "reads": reader.reads,
            "gaps": reader.gaps,
            "source_reads_complete": not reader.gaps,
            "source_call_count": reader.calls,
            "source_call_budget": 6,
            "scope": "current_course_activity_list_and_up_to_three_assignment_pages_and_exam_list",
            "personal_completion_coverage": "unknown",
        },
        "note": (
            "只列候選核對項。沒有完成條件不代表已完成，提交不代表已批改或本人已完成小組任務。"
            "課程整體進度、影片訪問和測驗提交次數不能證明個別活動已完成。"
            "未顯示分數時批改狀態未知，小組分數不代表個人成績。"
        ),
    }
    return {**analytics, "activity_evidence": evidence}
