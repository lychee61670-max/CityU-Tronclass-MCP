"""Read-only course reconciliation. Keep independent records and evidence for every link."""

from __future__ import annotations

import hmac
import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from .config import DEFAULT_TIMEZONE
from .errors import AppError
from .request_timing import observe_read
from .search_text import search_key
from .urp_timetable import normalize_semester_code

Row = dict[str, Any]
# Map only terms observed in the two systems. A number alone is ambiguous for
# summer, research and four-term tracks.
_REGULAR_TERMS = {"1": "10:10", "2": "10:20"}
_STUDENT_ROLES = {"student", "learner", "學生", "学生"}
_MISSING_CODES = {"", "-", "--", "—", "0", "n/a", "na", "none", "null", "unknown", "未知"}
_WEEKLY_SLOT = re.compile(
    r"星期([一二三四五六日天])\s*(?:\d+\s*/\s*)?(\d{1,2}:\d{2})\s*[-–~]\s*(\d{1,2}:\d{2})"
)


def _text(value: Any) -> str:
    if isinstance(value, str) and "<redacted>" not in value and "<truncated>" not in value:
        return value.strip()
    return ""


def _id(value: Any) -> int | None:
    if isinstance(value, int | str) and re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        return int(value)
    return None


def course_title_key(name: str) -> str:
    """Fold an observed title for candidate retrieval, without assigning course identity."""
    # URP weekly schedules often omit " - <section>". Never trim codes or
    # treat this search key as proof of identity.
    return search_key(re.split(r"\s+[-–—]\s+", name, maxsplit=1)[0])


def _matches(row: Row, query: str) -> bool:
    if not query:
        return True
    words = re.findall(r"[a-z]+", course_title_key(row["name"]))
    initials = "".join(word[0] for word in words) if len(words) > 1 else ""
    return any(
        query in search_key(field)
        for field in (row["name"], row["course_code"], row["klass"], initials, *row["instructors"])
    )


def normalize_course(raw: Row) -> Row | None:
    """Select only matching fields and retain the original course, class and term identifiers."""
    cid = _id(raw.get("id") or raw.get("course_id"))
    if not cid:
        return None
    sem = raw.get("semester")
    sem = sem if isinstance(sem, dict) else {}
    code = _text(sem.get("code"))
    parsed = re.fullmatch(r"(20[0-9]{2})-([0-9]+)", code)
    year, term = parsed.groups() if parsed else ("", "")
    label = _text(sem.get("real_name")) or _text(sem.get("name"))
    canonical = _REGULAR_TERMS.get(term, "")
    if canonical:
        expected = "第一学期" if term == "1" else "第二学期"
        term_labels = [_text(sem.get(k)) for k in ("real_name", "name")]
        academic_year = raw.get("academic_year")
        supplied = (
            _text(academic_year.get("code")) if isinstance(academic_year, dict) else _text(academic_year)
        )
        if any(search_key(s) not in {expected, year + expected} for s in term_labels if s) or (
            re.fullmatch(r"20[0-9]{2}", supplied) and supplied != year
        ):
            canonical = ""
    klass = raw.get("klass")
    teachers = raw.get("instructors")
    return {
        "course_id": cid,
        "name": _text(raw.get("name")),
        "course_code": _text(raw.get("course_code")),
        "academic_year": year,
        "semester_id": _id(sem.get("id")),
        "semester_code": code,
        "semester_label": label,
        "urp_semester_code": canonical,
        "klass": _text(klass.get("name")) if isinstance(klass, dict) else _text(klass),
        "klass_id": _id(klass.get("id")) if isinstance(klass, dict) else None,
        "role": _text(raw.get("role")) or None,
        "instructors": [
            name
            for item in (teachers if isinstance(teachers, list) else [])
            if isinstance(item, dict) and (name := _text(item.get("name")))
        ],
        "start_date": _text(raw.get("start_date")),
        "end_date": _text(raw.get("end_date")),
    }


def _term_conflict(year: str, semester: str, other_year: str, other_semester: str) -> bool:
    return bool(
        (year and other_year and year != other_year)
        or (semester and other_semester and semester != other_semester)
    )


def _read(
    sources: Row,
    disabled: Collection[str],
    name: str,
    requested: bool,
    load: Callable[[], Row],
    key: str,
) -> Row:
    """Report partial coverage; never use a disabled source, even on fallback."""
    info = sources[name] = {"status": "not_requested"}
    if not requested:
        return {}
    if name in disabled:
        info["status"] = "disabled"
        return {}
    try:
        with observe_read(info):
            data = load()
    except AppError as exc:
        info.update(status="failed", error_code=exc.code)
        return {}
    if not isinstance(data, dict):
        info.update(status="failed", error_code="unexpected_upstream_schema")
        return {}
    if not data.get("ok", True):
        error = data.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        info.update(
            status="failed",
            error_code=code
            if isinstance(code, str) and re.fullmatch("[a-z0-9_]{1,64}", code)
            else "operation_failed",
        )
        return {}
    rows = data.get(key)
    if not isinstance(rows, list):
        info.update(status="failed", error_code="unexpected_upstream_schema")
        return {}
    valid = [r for r in rows if isinstance(r, dict)]
    coverage = data.get("coverage", {})
    if not isinstance(coverage, dict):
        coverage = {"complete": False}
    if key == "records" and coverage.get("gaps"):
        # Only relay gap labels generated by the local attendance reader.
        known = {
            "invalid_pagination",
            "inconsistent_pages",
            "wrong_page",
            "inconsistent_total",
            "truncated",
            "unread_pages",
            "early_empty_page",
            "repeated_page",
            "duplicate_ids",
            "missing_id",
            "unknown_pagination",
            "rollcall_times_mismatch",
            "score_count_mismatch",
        }
        gaps = coverage["gaps"]
        info["gaps"] = (
            sorted({s for s in gaps if isinstance(s, str) and s in known}) if isinstance(gaps, list) else []
        )
    partial = (
        len(valid) != len(rows)
        or data.get("complete") is False
        or coverage.get("complete", True) is not True
        or coverage.get("gaps")
        or data.get("skipped_rows")
        or (key == "courses" and data.get("course_count", len(valid)) != len(valid))
        or (key == "records" and data.get("total_record_count", len(valid)) != len(valid))
        or (key in {"courses", "sessions"} and not (data.get("academic_year") and data.get("semester_code")))
        or data.get("has_more_sessions")
        or data.get("has_more")
    )
    info.update(
        status="partial" if partial else "read",
        fetched_at=data.get("fetched_at"),
        row_count=len(valid),
    )
    for field in ("academic_year", "semester_code", "semester_label", "selected_week_number", "skipped_rows"):
        if field in data:
            info[field] = data[field]
    return {**data, key: valid}


def _day(value: Any) -> date | None:
    if isinstance(value, str):
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            return None
        if parsed.isoformat() == value:
            return parsed
    return None


def _check_week(data: Row, info: Row, requested_week: int) -> Row:
    """Keep readable rows but never infer a missing class from an incomplete week."""
    if not data:
        return {}
    actual_week = _id(data.get("selected_week_number"))
    if requested_week and actual_week and actual_week != requested_week:
        info.update(status="different_week", error_code="week_mismatch")
        return {}
    if data.get("scope", "week") != "week" or data.get("weeks_scanned", 1) != 1:
        info.update(status="failed", error_code="unexpected_week_scope")
        return {}

    raw_dates = data.get("covered_dates")
    dates = raw_dates if isinstance(raw_dates, list) else []
    days = sorted({parsed for entry in dates if (parsed := _day(entry))})
    start = _day(data.get("week_start_date"))
    if start is None and "week_start_date" not in data and days:
        start = days[0]
    days = [day for day in days if start and 0 <= (day - start).days < 7]
    issues = []
    if not actual_week:
        issues.append("missing_week_number")
    if len(dates) != 7 or len(days) != 7:
        issues.append("incomplete_week_dates")
    rows = data["sessions"]
    valid = [row for row in rows if (day := _day(row.get("date"))) and start and 0 <= (day - start).days < 7]
    if len(valid) != len(rows):
        issues.append("invalid_session_date")
    if (
        data.get("session_count", len(rows)) != len(rows)
        or data.get("returned_sessions", len(rows)) != len(rows)
        or data.get("sessions_offset", 0) != 0
    ):
        issues.append("incomplete_session_list")
    if issues:
        info.update(status="partial", coverage_issues=issues)
    info.update(covered_day_count=len(days), retained_session_count=len(valid))
    return {**data, "covered_dates": [day.isoformat() for day in days], "sessions": valid}


def _compare(course: Row, row: Row, source: Row) -> Row:
    evidence, conflicts = [], []
    if (
        source.get("academic_year")
        and source.get("semester_code")
        and (course["academic_year"], course["urp_semester_code"])
        == (source["academic_year"], source["semester_code"])
    ):
        evidence.append("term")
    if course["role"] and course["role"].casefold() not in _STUDENT_ROLES:
        conflicts.append("role")
    if course["name"] and row["course_name"]:
        if course["name"] == row["course_name"]:
            evidence.append("full_name")
        elif course_title_key(course["name"]) == course_title_key(row["course_name"]):
            evidence.append("base_name")
            # If both sources explicitly include a section, retain the mismatch.
            if (
                course_title_key(course["name"]) != search_key(course["name"])
                and course_title_key(row["course_name"]) != search_key(row["course_name"])
                and search_key(course["name"]) != search_key(row["course_name"])
            ):
                conflicts.append("section")
        else:
            conflicts.append("course_name")
    if course["instructors"] and row["instructor"]:
        if row["instructor"] in course["instructors"]:
            evidence.append("instructor")
        elif search_key(row["instructor"]) in {search_key(t) for t in course["instructors"]}:
            evidence.append("similar_instructor")
        else:
            conflicts.append("instructor")
    return {"course_id": course["course_id"], "evidence": evidence, "conflicts": conflicts}


def _link_selection(rows: list[Row], source: Row, courses: list[Row], complete: bool) -> dict[int, Row]:
    """Confirm only a unique, exact full-code pair with corroboration in a known term."""
    confirmed: dict[int, Row] = {}
    codes = Counter(row["course_code"] for row in rows)
    by_code, by_title = defaultdict(list), defaultdict(list)
    for c in courses:
        if _term_conflict(
            source.get("academic_year", ""),
            source.get("semester_code", ""),
            c["academic_year"],
            c["urp_semester_code"],
        ):
            continue
        if c["course_code"].casefold() not in _MISSING_CODES:
            by_code[c["course_code"]].append(c)
        if c["name"]:
            by_title[course_title_key(c["name"])].append(c)
    for row in rows:
        code = row["course_code"]
        exact = by_code.get(code, [])
        candidates = exact or by_title.get(course_title_key(row["course_name"]), [])
        row["links"] = []
        for course in candidates:
            link = _compare(course, row, source)
            if exact:
                link["evidence"].append("course_code")
            elif (
                code.casefold() not in _MISSING_CODES
                and course["course_code"].casefold() not in _MISSING_CODES
            ):
                link["conflicts"].append("course_code")
            if link["conflicts"]:
                link["status"] = "conflict"
            elif (
                exact
                and complete
                and len(exact) == 1
                and codes[code] == 1
                and {"term", "full_name", "instructor"}.issubset(link["evidence"])
            ):
                link["status"] = "confirmed"
                confirmed[course["course_id"]] = row
            else:
                link["status"] = "candidate"
            row["links"].append(link)
    return confirmed


def _weekly_evidence(link: Row, session: Row, selection: Row, day: date) -> None:
    link["selection_no"] = selection["no"]
    if session["location"] and selection["classroom"]:
        key = "evidence" if session["location"] == selection["classroom"] else "differences"
        link[key].append("classroom")
    slots = {
        (weekday.replace("天", "日"), start.zfill(5), end.zfill(5))
        for weekday, start, end in _WEEKLY_SLOT.findall(selection["schedule_text"])
    }
    if slots:
        slot = ("一二三四五六日"[day.weekday()], session["start_time"], session["end_time"])
        link["evidence" if slot in slots else "differences"].append("weekday_and_slot")


def _link_sessions(rows: list[Row], source: Row, courses: list[Row], confirmed: dict[int, Row]) -> None:
    by_title = defaultdict(list)
    for course in courses:
        if course["name"]:
            by_title[course_title_key(course["name"])].append(course)
    for row in rows:
        row["links"] = []
        for course in by_title.get(course_title_key(row["course_name"]), []):
            link = _compare(course, row, source)
            link["differences"] = []
            try:
                day = date.fromisoformat(row["date"])
            except ValueError:
                link["conflicts"].append("invalid_date")
            else:
                try:
                    first = date.fromisoformat(course["start_date"])
                    last = date.fromisoformat(course["end_date"])
                except ValueError:
                    pass
                else:
                    link["evidence" if first <= day <= last else "conflicts"].append("course_dates")
                if selection := confirmed.get(course["course_id"]):
                    _weekly_evidence(link, row, selection, day)
            # The timetable has no stable section code. Even a unique slot is
            # supporting evidence, not an official link or an enrolment result.
            link["status"] = "conflict" if link["conflicts"] else "candidate"
            row["links"].append(link)


def _filtered(rows: list[Row], visible: set[int], query: str) -> list[Row]:
    result = []
    for row in rows:
        links = row["links"]
        row["links"] = [link for link in links if link["course_id"] in visible]
        if query and not row["links"]:
            continue
        row["other_candidates"] = len(links) - len(row["links"])
        states = {link["status"] for link in row["links"]}
        row["status"] = next(iter(states)) if len(states) == 1 else ("candidate" if links else "unmatched")
        result.append(row)
    return result


def _review_links(
    rows: list[Row], source: str, courses: list[Row], key: bytes, pending: dict[str, str]
) -> None:
    """Attach ephemeral references to the exact evidence a student is reviewing.

    Human choices never turn a course name, timing hint or contradiction into
    an official match. No personal mapping is saved or sent to an upstream host.
    """
    if not key:
        return
    by_id = {c["course_id"]: c for c in courses}
    for index, row in enumerate(rows):
        fields = {k: v for k, v in row.items() if k != "links"}
        for link in row["links"]:
            course = by_id[link["course_id"]]
            material = json.dumps(
                [source, index, fields, course, link], sort_keys=True, separators=(",", ":")
            ).encode()
            ref = hmac.digest(key, material, "sha256").hex()[:32]
            link["review_ref"] = ref
            decision = pending.pop(ref, None)
            if decision is None:
                continue
            if decision == "accept" and ("term" not in link["evidence"] or link["conflicts"]):
                raise AppError(
                    "course_review_conflict", "學期未確認或有衝突的關聯不可採用，請先核實原始資料。"
                )
            link["user_review"] = decision
            # Keep the original status and evidence distinct from user decisions.
            row.setdefault("user_accepted", [])
            row.setdefault("user_rejected", [])
            row["user_accepted" if decision == "accept" else "user_rejected"].append(link["course_id"])


def _attendance(data: Row, course_id: int, sessions: list[Row], covered_dates: set[str]) -> Row:
    """Join instants only inside a dated lesson. Keep duplicates and unlinked records visible."""
    by_date = defaultdict(list)
    for index, session in enumerate(sessions):
        if any(
            link["course_id"] == course_id
            and link.get("user_review") != "reject"
            and link["status"] == "candidate"
            and "term" in link["evidence"]
            and ("instructor" in link["evidence"] or "course_dates" in link["evidence"])
            for link in session["links"]
        ):
            by_date[session["date"]].append((index, session))
    result = {
        field: data.get(field)
        for field in (
            "course_id",
            "denominator",
            "denominator_source",
            "scored_record_count",
            "calculation_note",
        )
    }
    result["denominator_needs_review"] = (
        not result["denominator"] or result["scored_record_count"] != result["denominator"]
    )
    records = []
    duplicates = Counter(_text(item.get("rollcall_time")) for item in data["records"])
    for item in data["records"]:
        raw = _text(item.get("rollcall_time"))
        record = {
            "rollcall_id": _id(item.get("rollcall_id")),
            "rollcall_time": raw,
            "counted": item.get("counted") if isinstance(item.get("counted"), bool) else None,
            "status": _text(item.get("status")),
            "status_label": _text(item.get("status_label")),
            "same_timestamp": bool(raw and duplicates[raw] > 1),
            "session_indexes": [],
        }
        try:
            moment = datetime.fromisoformat(raw)
            if moment.tzinfo is None:
                raise ValueError
            local = moment.astimezone(ZoneInfo(DEFAULT_TIMEZONE))
        except (ValueError, OverflowError):
            record["relation"] = "unknown_time"
        else:
            record["local_time"] = local.isoformat()
            hm = local.strftime("%H:%M")
            day = local.date().isoformat()
            same_day = by_date.get(day, [])
            for index, session in same_day:
                if session["start_time"] <= hm < session["end_time"]:
                    record["session_indexes"].append(index)
                    if session["is_cancelled"]:
                        record["cancelled_session"] = True
            if record["session_indexes"]:
                record["relation"] = "candidate"
            elif same_day:
                record["relation"] = "outside_slot"
            elif covered_dates and day not in covered_dates:
                record["relation"] = "outside_coverage"
            else:
                record["relation"] = "unmatched_date"
        if (
            record["same_timestamp"]
            or record["status"] != "on_call_fine"
            or record.get("cancelled_session")
            or len(record["session_indexes"]) > 1
        ):
            record["review"] = True
        records.append(record)
    result["needs_review"] = result["denominator_needs_review"] or any(r.get("review") for r in records)
    if len(records) > 100:
        # Preserve hits on the requested week and anomalies before older records.
        records.sort(key=lambda r: (not r["session_indexes"], not r.get("review")))
    result["records"] = records[:100]
    result["omitted_records"] = max(0, len(records) - len(result["records"]))
    result["note"] = (
        "點名是整門課的紀錄，課表只查單週。session_indexes 從 0 起算，停課及同時多筆需人工核對。"
        "未配對不代表缺勤，點名次數不可換算缺課學時或考試資格。"
    )
    result["inquiry_draft"] = (
        "老師您好，想請您協助核對［課程及日期］［節次］的點名。"
        "TronClass 在［時間］顯示［狀態］，計分標誌是［counted］。煩請確認紀錄與更正方式，謝謝。"
    )
    return result


def _without_link(sources: Row, name: str, rows: list[Row], visible: set[int]) -> list[int] | None:
    """A missing link is a cross-check prompt, only meaningful within a successfully read scope."""
    if sources[name]["status"] != "read" or sources["list_courses"]["status"] != "read":
        return None
    linked = {
        link["course_id"]
        for row in rows
        for link in row["links"]
        if link.get("user_review") != "reject" and link["status"] != "conflict" and "term" in link["evidence"]
    }
    return sorted(visible - linked)


def match_courses(
    tc: Any,
    urp: Any,
    urp_svc: Any,
    *,
    disabled: Collection[str] = (),
    academic_year: str = "",
    semester: str = "",
    week_number: int = 0,
    keyword: str = "",
    attendance_course_id: int = 0,
    include_selection: bool = True,
    include_timetable: bool = True,
    review_key: bytes = b"",
    review_choices: dict[str, str] | None = None,
) -> Row:
    """Compare the user's TronClass courses, URP selection and a single unmerged teaching week."""
    if "list_courses" in disabled:
        raise AppError("tool_disabled", "課程對照需要已開啟的 list_courses。")
    year = academic_year.strip()
    if year:
        parsed = re.fullmatch(r"(20[0-9]{2})(?:[-/](20[0-9]{2}))?", year)
        if not parsed or (parsed[2] and int(parsed[1]) + 1 != int(parsed[2])):
            raise AppError("invalid_academic_year", "請使用學年起始年份，例如 2026 或 2026/2027。")
        year = parsed[1]
    term = normalize_semester_code(semester)
    if not 0 <= week_number <= 30 or (week_number and not include_timetable):
        raise AppError("invalid_week", "週次需為 0–30，指定週次時需啟用課表。")
    query = search_key(keyword)
    if len(query) > 100 or attendance_course_id < 0:
        raise AppError("invalid_filter", "關鍵字最多 100 字，點名課程 ID 需為非負整數。")

    pending = dict(review_choices or {})
    if len(pending) > 100 or any(
        not re.fullmatch("[0-9a-f]{32}", k) or v not in ("accept", "reject") for k, v in pending.items()
    ):
        raise AppError("invalid_course_review", "請使用本次課程對照的 review_ref 及 accept 或 reject。")

    course_info: Row = {}
    try:
        with observe_read(course_info):
            courses_data = tc.list_courses(status="all")
    except AppError as exc:
        exc.details = {**exc.details, "source": "list_courses", **course_info}
        raise
    if (
        not isinstance(courses_data, dict)
        or not courses_data.get("ok", True)
        or not isinstance(courses_data.get("courses"), list)
    ):
        raise AppError("course_list_unavailable", "無法取得本人的 TronClass 課程。", details=course_info)
    raw_courses = courses_data["courses"]
    courses = [course for row in raw_courses if isinstance(row, dict) and (course := normalize_course(row))]
    complete = (
        len(courses) == len(raw_courses) == courses_data.get("count", len(raw_courses))
        and courses_data.get("complete") is True
    )
    sources = {
        "list_courses": {
            **course_info,
            "status": "read" if complete else "partial",
            "row_count": len(courses),
            "fetched_at": courses_data.get("fetched_at"),
        }
    }
    timetable = _read(
        sources,
        disabled,
        "get_my_timetable",
        include_timetable,
        lambda: urp.fetch_semester_timetable(
            academic_year=year,
            semester=term,
            week_number=week_number,
            scope="week",
            merge_gap_minutes=0,
            sessions_limit=500,
        ),
        "sessions",
    )
    if _term_conflict(year, term, timetable.get("academic_year", ""), timetable.get("semester_code", "")):
        sources["get_my_timetable"]["status"] = "different_term"
        timetable = {}
    timetable = _check_week(timetable, sources["get_my_timetable"], week_number)
    if timetable:
        year = year or timetable.get("academic_year", "")
        term = term or timetable.get("semester_code", "")
    selected = _read(
        sources,
        disabled,
        "get_course_selection_list",
        include_selection,
        lambda: urp_svc.get_course_selection_list(),
        "courses",
    )
    if _term_conflict(year, term, selected.get("academic_year", ""), selected.get("semester_code", "")):
        sources["get_course_selection_list"]["status"] = "different_term"
        selected = {}
    eligible = [
        c for c in courses if not _term_conflict(year, term, c["academic_year"], c["urp_semester_code"])
    ]
    shown = [c for c in eligible if _matches(c, query)]
    visible = {c["course_id"] for c in shown}
    if attendance_course_id and not any(
        c["course_id"] == attendance_course_id
        and (not c["role"] or c["role"].casefold() in _STUDENT_ROLES)
        and (not year or c["academic_year"] == year)
        and (not term or c["urp_semester_code"] == term)
        for c in shown
    ):
        raise AppError("course_out_of_scope", "點名課程必須在本次範圍內的本人學生課程清單中。")

    selection_rows = [
        {
            key: _text(row.get(key))
            for key in ("no", "course_code", "course_name", "instructor", "schedule_text", "classroom")
        }
        for row in selected.get("courses", [])
    ]
    sessions = [
        {
            **{
                key: _text(row.get(key))
                for key in (
                    "date",
                    "start_time",
                    "end_time",
                    "course_name",
                    "instructor",
                    "location",
                    "session_tag",
                )
            },
            "is_cancelled": row.get("is_cancelled") is True,
        }
        for row in timetable.get("sessions", [])
    ]
    confirmed = _link_selection(
        selection_rows,
        selected,
        eligible,
        complete and sources["get_course_selection_list"]["status"] == "read",
    )
    selection_rows = _filtered(selection_rows, visible, query)
    _review_links(selection_rows, "selection", shown, review_key, pending)
    for row in selection_rows:
        for course_id in row.get("user_rejected", []):
            if confirmed.get(course_id) is row:
                confirmed.pop(course_id)
    _link_sessions(sessions, timetable, eligible, confirmed)
    sessions = _filtered(sessions, visible, query)
    _review_links(sessions, "timetable", shown, review_key, pending)
    if pending:
        raise AppError("course_review_changed", "登入、查詢範圍或課程依據已變更，請重新查詢並核對。")
    data = _read(
        sources,
        disabled,
        "get_course_attendance",
        bool(attendance_course_id),
        lambda: tc.get_course_attendance(attendance_course_id, include_records=True),
        "records",
    )
    if data and _id(data.get("course_id")) != attendance_course_id:
        raise AppError("course_mismatch", "點名回傳的課程 ID 與要求不符。")
    covered = set(timetable.get("covered_dates", []))
    attendance = _attendance(data, attendance_course_id, sessions, covered) if data else None
    if attendance and attendance["omitted_records"]:
        sources["get_course_attendance"]["status"] = "partial"
    unverified = [c["course_id"] for c in shown if not (c["academic_year"] and c["urp_semester_code"])]
    in_term = visible.difference(unverified)
    selection_term = {
        c["course_id"]
        for c in shown
        if c["course_id"] in in_term
        and c["academic_year"] == selected.get("academic_year")
        and c["urp_semester_code"] == selected.get("semester_code")
    }

    return {
        "ok": True,
        "scope": {
            "academic_year": year,
            "semester_code": term,
            "week_number": timetable.get("selected_week_number"),
            "covered_dates": sorted(covered),
            "timezone": DEFAULT_TIMEZONE,
            "unverified_term_course_ids": unverified,
        },
        "sources": sources,
        "partial": bool(unverified)
        or any(s["status"] not in {"read", "not_requested"} for s in sources.values()),
        "course_count": len(shown),
        "courses": shown,
        "without_selection_link": _without_link(
            sources, "get_course_selection_list", selection_rows, selection_term
        ),
        "without_week_session_link": _without_link(sources, "get_my_timetable", sessions, in_term),
        "selection_rows": selection_rows,
        "sessions": sessions,
        "attendance": attendance,
        "note": (
            "confirmed 僅指已讀同學期清單中唯一完整課碼、全名及教師均相符。"
            "課表缺少班次代碼，只列候選或衝突。未知學期或角色須複核。"
            "選科小表與單週課表有差異不能推斷落選、停課或缺勤。"
            "user_review 只代表本次使用者判斷，保留原 status 及依據。已排除的關聯不參與點名配對。"
        ),
    }
