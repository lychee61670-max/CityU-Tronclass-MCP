"""Read-only planning from dated URP sessions, teacher periods and room availability."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from itertools import pairwise
from typing import Any

from .campuses import identify_campus
from .config import DEFAULT_TIMEZONE
from .errors import AppError
from .urp_rooms import (
    align_intervals_to_booking_grid,
    format_minutes,
    merge_intervals,
    parse_time_to_minutes,
    resolve_room_campus,
    subtract_intervals,
)
from .urp_services import UrpServicesClient
from .urp_timetable import TIME_SLOT_RE, UrpTimetableClient

Span = tuple[int, int]
Meeting = tuple[int, int, str]
Row = dict[str, Any]

_ROOM_GUIDE = {
    "url": "https://lib.cityu.edu.mo/borrow_apply",
    "checked_date": "2026-12-31",
    "rules": (
        "依圖書館指引，每個使用日限申請一次，借用 30 至 180 分鐘。"
        "請先核對本人已有申請及當期開放安排。如需借用，請本人到 URP 辦理。"
        "獲批後請帶學生證準時刷卡，逾時 15 分鐘未登記可能失去使用權。"
        "如無法使用，請提前在校方系統自行取消。"
    ),
}
_ROOM_STATUS = {
    "submitted": {"已提交", "已申請", "submitted"},
    "pending": {"審批中", "待審批", "待批", "審核中", "待審核", "pending"},
    "approved": {"已批核", "已批准", "已通過", "審批通過", "approved"},
    "rejected": {"已拒絕", "已駁回", "審批不通過", "rejected"},
    "returned": {"退件", "退回", "returned"},
    "supplement_required": {"待補件"},
    "cancelled": {"已取消", "已撤回", "cancelled", "canceled"},
}


def annotate_room_applications(payload: Row) -> Row:
    """Preserve original rows. A finished workflow does not necessarily mean approval."""
    if not isinstance(payload.get("applications"), list):
        return payload
    rows = []
    for row in payload["applications"]:
        if isinstance(row, dict) and re.search(
            r"研[討讨]室|\b(?:seminar|discussion) room\b", str(row.get("form_name", "")), re.I
        ):
            status = str(row.get("status", "")).strip().lower()
            state = next((k for k, statuses in _ROOM_STATUS.items() if status in statuses), "unknown")
            row = {**row, "booking_state": state}
        rows.append(row)
    return {
        **payload,
        "applications": rows,
        "room_booking_guide": dict(_ROOM_GUIDE),
        "room_booking_note": (
            "請以當前本人列表中的申請編號查核，提交日期不等於借用日期。"
            "「完成」本身不能證明已批准。結果不明請到 URP「我發起的申請」核實，勿自動重試。"
        ),
    }


def _iso_day(value: str) -> date:
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value and 1000 <= day.year < 9999:
            return day
    except (TypeError, ValueError):
        pass
    raise AppError("invalid_date", "請使用有效的 YYYY-MM-DD 日期。")


def _span(start: str, end: str) -> Span:
    if not all(isinstance(v, str) and re.fullmatch(r"[0-9]{1,2}:[0-9]{2}", v) for v in (start, end)):
        raise AppError("invalid_time", "請使用 HH:MM 時間。")
    left, right = parse_time_to_minutes(start), parse_time_to_minutes(end)
    if left >= right:
        raise AppError("invalid_time_range", "結束時間必須晚於開始時間。")
    return left, right


def _window(span: Span) -> Row:
    start, end = span
    return {"start": format_minutes(start), "end": format_minutes(end), "minutes": end - start}


def _intersect(first: list[Span], second: list[Span]) -> list[Span]:
    return merge_intervals([(max(a, c), min(b, d)) for a, b in first for c, d in second])


def _fit(
    windows: list[Span],
    classes: list[Meeting],
    campus: str,
    transfer: int,
    duration: int,
    *,
    room: bool = False,
) -> list[Row]:
    """One earliest start per continuous window. Never treat an unknown campus as the same campus."""
    known = [
        (a - transfer, b + transfer)
        for a, b, loc in classes
        if "unknown" not in (campus, loc) and campus != loc
    ]
    unknown = [(a - transfer, b + transfer) for a, b, loc in classes if "unknown" in (campus, loc)]
    available = subtract_intervals(windows, known)
    if room:
        available = align_intervals_to_booking_grid(available)
    return [
        {
            **_window((a, a + duration)),
            "latest_start": format_minutes(b - duration),
            "check_location": campus == "unknown" or any(a < right and left < b for left, right in unknown),
        }
        for a, b in available
        if b - a >= duration
    ]


def _day_summary(sessions: list[Row], classes: list[Meeting], transfer: int) -> Row:
    spans = [(a, b) for a, b, _ in classes]
    transitions = []
    for (_, finish, origin), (start, _, dest) in pairwise(classes):
        gap = start - finish
        known = "unknown" not in (origin, dest)
        cross = origin != dest if known and gap >= 0 else None
        transitions.append(
            {
                "from_campus": origin,
                "to_campus": dest,
                "from_end": format_minutes(finish),
                "to_start": format_minutes(start),
                "gap_minutes": gap,
                "consecutive": 0 <= gap <= 15,
                "overlap": gap < 0,
                "cross_campus": cross,
                "transfer_risk": gap < transfer if cross else (False if cross is False else None),
            }
        )
    return {
        "sessions": sessions,
        "active_count": len(classes),
        "cancelled_count": len(sessions) - len(classes),
        "class_minutes": sum(b - a for a, b in spans),
        "busy_minutes": sum(b - a for a, b in merge_intervals(spans)),
        "cross_campus_count": sum(t["cross_campus"] is True for t in transitions),
        "transitions": transitions,
    }


def _room_slots(
    data: Row,
    windows: list[Span],
    classes: list[Meeting],
    campus: str,
    transfer: int,
    duration: int,
    people: int,
) -> Row:
    if not data.get("in_booking_window"):
        return {"state": "outside_booking_window", "slots": [], "booking_window": data.get("booking_window")}
    if not data.get("open"):
        return {"state": "closed", "slots": []}
    rules = data["reservation_rules"]
    if not rules["min_duration_minutes"] <= duration <= rules["max_duration_minutes"]:
        return {
            "state": "outside_duration_rules",
            "slots": [],
            "min_duration_minutes": rules["min_duration_minutes"],
            "max_duration_minutes": rules["max_duration_minutes"],
        }
    options = []
    skipped = 0
    for row in data["rooms"]:
        capacity = row.get("capacity")
        if type(capacity) is not int or capacity <= 0:
            skipped += 1
            continue
        if capacity < people:
            continue
        free = [_span(x["start"], x["end"]) for x in row["free_slots"]]
        for slot in _fit(_intersect(windows, free), classes, campus, transfer, duration, room=True):
            options.append(
                {
                    **slot,
                    "room_id": row["room_id"],
                    "room_name": row["room_name"],
                    "capacity": capacity,
                    "campus": campus,
                }
            )
    options.sort(key=lambda v: (v["start"], v["capacity"], v["room_name"]))
    return {
        "state": "checked",
        "unknown_capacity_count": skipped,
        "slots": options[:24],
        "candidate_count": len(options),
        "truncated": len(options) > 24,
    }


def _tutoring(
    data: Row,
    day: date,
    windows: list[Span],
    classes: list[Meeting],
    transfer: int,
    duration: int,
    timetable: Row,
) -> Row:
    """Join a period via the response-local teacher index, never via a masked identifier."""
    semester = data.get("semester") or {}
    start, end = (str(semester.get(field, ""))[:10] for field in ("DateStart", "DateEnd"))
    try:
        in_term = _iso_day(start) <= day <= _iso_day(end)
    except AppError:
        return {"state": "unknown_term_dates", "slots": []}
    if not in_term or (
        timetable
        and (
            data.get("academic_year") != timetable.get("academic_year")
            or str(semester.get("Semester")) != str(timetable.get("semester_code")).split(":")[-1]
        )
    ):
        return {"state": "different_term", "slots": []}
    teachers = data["teachers"]
    options = []
    skipped = 0
    for row in data["time_periods"]:
        if not isinstance(row, dict) or type(row.get("WeekDay")) is not int or not 1 <= row["WeekDay"] <= 5:
            skipped += 1
            continue
        if row["WeekDay"] != day.isoweekday() or not row.get("Time"):
            continue
        index = row.get("teacher_index")
        match = TIME_SLOT_RE.fullmatch(str(row["Time"]).strip())
        if (
            not match
            or type(index) is not int
            or not 0 <= index < len(teachers)
            or not isinstance(teachers[index], dict)
        ):
            skipped += 1
            continue
        try:
            offered = _span(match[1], match[2])
        except AppError:
            skipped += 1
            continue
        teacher = teachers[index]
        office = str(teacher.get("Office") or "")
        campus = identify_campus(office)
        for slot in _fit(_intersect(windows, [offered]), classes, campus, transfer, duration):
            options.append(
                {
                    **slot,
                    "teacher": teacher.get("Name") or teacher.get("SirName") or "",
                    "office": office,
                    "campus": campus,
                    "period": _window(offered),
                }
            )
    options.sort(key=lambda x: x["start"])
    return {
        "state": "checked",
        "slots": options[:40],
        "candidate_count": len(options),
        "truncated": len(options) > 40,
        "unresolved_count": skipped,
    }


def plan_study_slots(
    urp: UrpTimetableClient,
    urp_svc: UrpServicesClient,
    *,
    start_date: str,
    end_date: str = "",
    academic_year: str = "",
    semester: str = "",
    day_start: str = "08:00",
    day_end: str = "22:00",
    duration_minutes: int = 60,
    campus: str = "",
    people: int = 1,
    include_tutoring: bool = False,
    transfer_minutes: int = 30,
    shared_windows: list[dict[str, str]] | None = None,
    use_timetable: bool = True,
    disabled: frozenset[str] = frozenset(),
) -> Row:
    """Intersect unmerged sessions with explicitly supplied joint windows and optional sources."""
    first, last = _iso_day(start_date), _iso_day(end_date or start_date)
    if not 0 <= (last - first).days <= 6:
        raise AppError("invalid_date_range", "結束日期不可早於起日，最多查詢連續七天。")
    working_hours = _span(day_start, day_end)
    if not 1 <= duration_minutes <= 1440 or not 1 <= people <= 100 or not 0 <= transfer_minutes <= 180:
        raise AppError("invalid_planning_options", "請檢查時長、人數及轉場緩衝。")
    if campus:
        campus = resolve_room_campus(campus).key
        if duration_minutes % 10:
            raise AppError("invalid_duration", "研討室時長需為 10 分鐘的倍數。")
    common: dict[str, list[Span]] = {}
    if shared_windows is not None:
        if len(shared_windows) > 100:
            raise AppError("invalid_shared_windows", "最多提供 100 個共同空檔。")
        for window in shared_windows:
            if set(window) != {"date", "start", "end"} or not first <= _iso_day(window["date"]) <= last:
                raise AppError("invalid_shared_windows", "只提供查詢範圍內的 date、start、end，勿附個資。")
            common.setdefault(window["date"], []).append(_span(window["start"], window["end"]))
    if not use_timetable and not (campus or include_tutoring or shared_windows is not None):
        raise AppError("missing_source", "略過課表時請指定研討室、教師輔導或提供共同空檔。")

    table: Row = {}
    sources: list[Row] = []
    if use_timetable:
        if "get_my_timetable" in disabled:
            raise AppError("tool_disabled", "個人課表已停用，無法核實課表空檔。")
        table = urp.fetch_semester_timetable(
            academic_year=academic_year,
            semester=semester,
            scope="semester",
            start_date=start_date,
            end_date=last.isoformat(),
            merge_gap_minutes=0,
            sessions_limit=0,
        )
        if (
            table.get("has_more_sessions")
            or table.get("sessions_offset")
            or (len(table["sessions"]) != table.get("session_count"))
        ):
            raise AppError("incomplete_timetable", "課表節次不完整，無法確認空檔。")
        sources.append(
            {
                "tool": "get_my_timetable",
                "fetched_at": table.get("fetched_at"),
                "academic_year": table.get("academic_year"),
                "semester": table.get("semester_code"),
                "covered_dates": table.get("covered_dates", []),
            }
        )

    # Each optional source is queried on demand at most once per day/week.
    # Stop on its first error and retain other verified results.
    failures: dict[str, str] = {}
    weeks: dict[date, Row] = {}
    days = []
    complete = True
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        iso = day.isoformat()
        result: Row = {"date": iso}
        days.append(result)
        if use_timetable and iso not in table.get("covered_dates", []):
            result["timetable_state"] = "uncovered"
            complete = False
            continue
        sessions = [s for s in table.get("sessions", []) if s["date"] == iso]
        try:
            classes = sorted(
                (*_span(s["start_time"], s["end_time"]), identify_campus(s.get("location", "")))
                for s in sessions
                if not s["is_cancelled"]
            )
        except AppError:
            result["timetable_state"] = "invalid_session_time"
            complete = False
            continue
        result["timetable_state"] = "checked" if use_timetable else "not_requested"
        if use_timetable:
            result.update(_day_summary(sessions, classes, transfer_minutes))
            result["holidays"] = [h["label"] for h in table.get("holidays", []) if h["date"] == iso]
        windows = subtract_intervals([working_hours], [(a, b) for a, b, _ in classes])
        if shared_windows is not None:
            windows = _intersect(windows, common.get(iso, []))
        windows = [(a, b) for a, b in windows if b - a >= duration_minutes]
        result["candidate_windows"] = [_window(w) for w in windows]
        if not windows:
            if campus:
                result["rooms"] = {"state": "no_candidate_window", "slots": []}
            if include_tutoring:
                result["tutoring"] = {"state": "no_candidate_window", "slots": []}
            continue
        if campus:
            source = "get_seminar_room_availability"
            if source in disabled:
                failures[source] = "disabled"
            if source not in failures:
                try:
                    rooms = urp_svc.get_seminar_room_availability(campus=campus, date=iso)
                    if rooms.get("date") != iso or rooms.get("campus") != campus:
                        raise AppError("room_query_mismatch", "研討室日期或校區不符。")
                    sources.append({"tool": source, "date": iso, "fetched_at": rooms.get("fetched_at")})
                    result["rooms"] = _room_slots(
                        rooms, windows, classes, campus, transfer_minutes, duration_minutes, people
                    )
                    if result["rooms"].get("truncated") or result["rooms"].get("unknown_capacity_count"):
                        complete = False
                except AppError as exc:
                    failures[source] = exc.code
            if source in failures:
                result["rooms"] = {"state": "unavailable", "reason": failures[source]}
        if include_tutoring and day.isoweekday() > 5:
            result["tutoring"] = {"state": "outside_weekdays", "slots": []}
        elif include_tutoring:
            source = "search_teacher_tutoring"
            monday = day - timedelta(days=day.weekday())
            if source in disabled:
                failures[source] = "disabled"
            if monday not in weeks and source not in failures:
                try:
                    data = urp_svc.search_teacher_tutoring(
                        scope="my_teachers", monday_date=monday.strftime("%d/%m/%Y")
                    )
                    weeks[monday] = data
                    sources.append(
                        {"tool": source, "monday": monday.isoformat(), "fetched_at": data.get("fetched_at")}
                    )
                except AppError as exc:
                    failures[source] = exc.code
            if source in failures:
                result["tutoring"] = {"state": "unavailable", "reason": failures[source]}
            else:
                tutoring = _tutoring(
                    weeks[monday], day, windows, classes, transfer_minutes, duration_minutes, table
                )
                result["tutoring"] = tutoring
                if tutoring["state"] != "checked" or tutoring["truncated"] or tutoring["unresolved_count"]:
                    complete = False
    if failures and not sources and shared_windows is None:
        raise AppError("planning_unavailable", "指定來源均不可用。", details={"sources": failures})
    response = {
        "ok": True,
        "fetched_at": datetime.now(UTC).isoformat(),
        "timezone": DEFAULT_TIMEZONE,
        "sources": sources,
        "unavailable": failures,
        "complete": complete and not failures,
        "days": days,
        "daily_window": _window(working_hours),
        "duration_minutes": duration_minutes,
        "transfer_minutes": transfer_minutes,
        "shared_windows_applied": shared_windows is not None,
        "timetable_requested": use_timetable,
        "note": (
            "候選空檔僅考慮指定時段、所查課節及自願提供的共同空檔。未查課表時不代表本人有空。"
            "已知跨校區按自訂緩衝篩選，未知地點需核實。空檔不代表已預約或可直接到訪。"
        ),
    }
    if campus:
        response.update(room_booking_guide=dict(_ROOM_GUIDE), people=people, campus=campus)
    if include_tutoring:
        response["tutoring_note"] = "僅查修課教師週一至週五的明確輔導時段。辦公地點及是否需預約請向教師確認。"
    return response
