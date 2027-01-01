"""Date-indexed public academic calendar. Never alter a student's URP sessions."""

from __future__ import annotations

import calendar
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from icalendar import Event

from .config import ALLOWED_CALENDAR_HOSTS, DEFAULT_TIMEZONE
from .errors import AppError
from .ics_export import _description_text, _new_calendar, _render_ics_text, _single_line, _unique_uid_hash

# pypdf can concatenate adjacent columns and put the month headers after their rows.
# Parse dated captions independently from the printed grid and check weekdays.
_DATE = re.compile(
    r"(?<!\d)(?P<m>\d{1,2})月(?P<d>\d{1,2})"
    r"(?:日?\s*[-–—至]\s*(?P<em>\d{1,2})月(?P<ed>\d{1,2})日\s*[:：]"
    r"|日\((?P<wd>[一二三四五六日])\))"
)
_OLD_DATE = re.compile(
    r"(?<![\d/])(?P<d>\d{1,2})(?:/(?P<m>\d{1,2}))?-(?P<ed>\d{1,2})/(?P<em>\d{1,2})(?!\d)"
    r"|(?<![\d/])(?P<day>\d{1,2})/(?P<month>\d{1,2})(?!\d)"
)
_NUMBERS = [
    "零",
    "一",
    "二",
    "三",
    "四",
    "五",
    "六",
    "七",
    "八",
    "九",
    "十",
    "十一",
    "十二",
    "十三",
    "十四",
    "十五",
    "十六",
    "十七",
    "十八",
    "十九",
    "二十",
]
_YEAR_DIGITS = str.maketrans("零〇一二三四五六七八九", "00123456789")
_MONTH = re.compile(r"([零〇一二三四五六七八九]{4})年([一二三四五六七八九十]{1,2})月")
_HEADER = re.compile(r"日\s+一\s+二\s+三\s+四\s+五\s+六")
_TITLE = re.compile(r"(20\d\d)[/-](20\d\d)學年\s*校曆")
_PHASE = re.compile(r"第[一二三四1-4](?:學期|段)|科研學期")
_TYPES = {
    "semester_start": r"開學日",
    "resumption": r"恢復上課",
    "grades": r"成績公[佈布]",
    "application": r"申請",
    "evaluation": r"教學評價",
    "review": r"複習週",
    "exam": r"考試週",
    "deferred_exam": r"緩考期",
    "research": r"科研學期",
    "year_end": r"學年結束日",
    "registration": r"報到|註冊",
    "break": r"寒假|暑假",
    # Neither 課節 (lesson) nor 請假 (leave) alone identifies a holiday.
    "holiday": (
        r"中秋節|重陽節|追思節|聖誕節|復活節|清明節|勞動節|佛誕節|端午節|春節|公眾假期|補假"
        r"|聖母無原罪瞻禮|耶穌受難日|除夕|冬至|成立紀念日|元旦|農曆正月|國慶日"
    ),
    "other": r".",
}
Row = dict[str, Any]
Month = tuple[int, int]


def _events(title: str, start: date, end: date, page: int, printed_date: str) -> list[Row]:
    """Keep joint holidays intact but split separately actionable same-day milestones."""
    if not title or len(title) > 150 or start > end or (end - start).days > 150:
        raise ValueError("invalid event")
    result = []
    for label in re.split(r"及(?=第[一二三四](?:學期開學日|段成績公佈))", title):
        if not label.strip():
            raise ValueError("missing title")
        event_type = next(kind for kind, pattern in _TYPES.items() if re.search(pattern, label))
        audience = re.search("研究生|畢業班|新生", label)
        phase = _PHASE.search(label)
        result.append(
            {
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "title": label,
                "event_type": event_type,
                "phase": phase[0] if phase else None,
                "audience": audience[0] if audience else None,
                "precision": "afternoon" if "下午" in label else "date",
                "source_page": page,
                "source_date": printed_date,
            }
        )
    return result


def _weeks(month: Month, rows: list[list[int]], page: int) -> list[Row]:
    """Accept only complete, correctly aligned Sun–Sat grids. Never fill a blank week number."""
    expected = calendar.Calendar(firstweekday=6).monthdayscalendar(*month)
    result = []
    for row, days in zip(rows, expected, strict=True):
        dates = [d for d in days if d]
        if row == dates:
            continue
        if row[1:] != dates or not 1 <= row[0] <= 30:
            raise ValueError("unexpected grid")
        result.append(
            {
                "week": row[0],
                "start_date": date(*month, dates[0]).isoformat(),
                "end_date": date(*month, dates[-1]).isoformat(),
                "source_page": page,
            }
        )
    return result


def _monthly(text: str, page: int, year: int) -> tuple[list[Row], list[Row], list[str]]:
    """Parse the side-by-side dated notes and numbered month grids used in 2026/27."""
    months = sorted(
        (int(y.translate(_YEAR_DIGITS)), _NUMBERS.index(m)) for y, m in _MONTH.findall(text) if m in _NUMBERS
    )
    if not months or any(y not in (year, year + 1) or m > 12 for y, m in months):
        return [], [], ["unknown_month_headers"]
    events, weeks, issues = [], [], []
    sections = _HEADER.split(text)[1:]
    try:
        for month, block in zip(months, sections, strict=True):
            rows = []
            for line in block.strip().splitlines():
                if not re.fullmatch(r"[\d ]+", line):
                    break
                rows.append([int(n) for n in line.split()])
            weeks.extend(_weeks(month, rows, page))
    except ValueError:
        issues.append("unverified_week_grid")
        weeks = []

    for line in text.splitlines():
        matches = list(_DATE.finditer(line))
        if re.search(r"\d月\d", _DATE.sub("", line)):
            issues.append("unrecognized_date")
            continue
        for i, match in enumerate(matches):
            limit = matches[i + 1].start() if i + 1 < len(matches) else None
            title = line[match.end() : limit].strip()
            month = int(match["m"])
            years = [y for y, m in months if m == month]
            # Opening-month notes also list earlier admissions and return deadlines.
            if (
                not years
                and months[0] == (year, 8)
                and 4 <= month <= 7
                and ("新生" in title or "第一學期復學" in title)
            ):
                years = [year]
            try:
                (start_year,) = years
                start = date(start_year, month, int(match["d"]))
                end_month = int(match["em"] or month)
                end = date(start_year + (end_month < month), end_month, int(match["ed"] or start.day))
                if match["wd"] and match["wd"] != "一二三四五六日"[start.weekday()]:
                    raise ValueError("weekday mismatch")
                events.extend(_events(title, start, end, page, match[0]))
            except ValueError:
                issues.append("unverified_event")
    return events, weeks, issues


def _weekly(text: str, page: int, year: int) -> tuple[list[Row], list[Row], list[str]]:
    """Parse the older day/month captions, wrapped cells and split weeks of 2025/26."""
    events, weeks, issues = [], [], []
    grids: dict[Month, list[list[int]]] = {}
    anchor = None
    pending_week = None
    # The day/month notation alone does not encode a year. Require consecutive
    # month markers in the school-year grid, including its January rollover.
    for line in text.splitlines():
        if anchor and (line.startswith(("1.實際", "年月 ", "日期年月")) or _TITLE.match(line)):
            break
        if line.endswith("月") and line[:-1] in _NUMBERS:
            m = _NUMBERS.index(line[:-1])
            if anchor is None:
                if (page, m) not in {(1, 8), (2, 3)}:
                    return [], [], ["unknown_first_month"]
                anchor = (year + page - 1, m)
            elif m == anchor[1] % 12 + 1:
                anchor = (anchor[0] + (m == 1), m)
            else:
                issues.append("nonconsecutive_months")
                break
            grids[anchor] = []
            continue
        if line in _NUMBERS:
            pending_week = _NUMBERS.index(line)
            continue
        if not anchor:
            continue
        match = _OLD_DATE.search(line)
        prefix = line[: match.start()].strip() if match else line
        if re.fullmatch(r"[一二三四五六七八九十\d ]+", prefix):
            try:
                row = [_NUMBERS.index(n) if n in _NUMBERS else int(n) for n in prefix.split()]
            except ValueError:
                issues.append("unverified_week_grid")
                row = []
            if pending_week is not None:
                row.insert(0, pending_week)
                pending_week = None
            grids[anchor].append(row)
        if not match:
            continue
        for caption in line[match.start() :].rstrip("；").split("；"):
            stamp = _OLD_DATE.match(caption.strip())
            if not stamp:
                issues.append("unrecognized_date")
                continue
            month = int(stamp["month"] or stamp["m"] or stamp["em"])
            month_delta = (month - anchor[1] + 6) % 12 - 6
            try:
                if abs(month_delta) > 4:
                    raise ValueError("unanchored date")
                start_year = anchor[0] + (anchor[1] - 1 + month_delta) // 12
                start = date(start_year, month, int(stamp["day"] or stamp["d"]))
                em = int(stamp["em"] or month)
                end = date(start.year + (em < month), em, int(stamp["ed"] or start.day))
                title = caption.strip()[stamp.end() :].strip()
                events.extend(_events(title, start, end, page, stamp[0]))
            except ValueError:
                issues.append("unverified_event")
    for month, rows in grids.items():
        try:
            numbered = _weeks(month, rows, page)
            # In the weekly table, a new month heading splits a single printed
            # Sun–Sat row. Rejoin its two validated halves only within one page.
            first = date(*month, 1)
            if (
                weeks
                and first.weekday() != 6
                and rows[0][0] == 1
                and date.fromisoformat(weeks[-1]["end_date"]) == first - timedelta(days=1)
                and (not numbered or numbered[0]["start_date"] != first.isoformat())
            ):
                weeks[-1]["end_date"] = date(*month, rows[0][-1]).isoformat()
            weeks.extend(numbered)
        except ValueError:
            issues.append("unverified_week_grid")
    return events, weeks, issues


def _query_date(raw: str) -> str:
    if not raw:
        return ""
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            raise ValueError("expected ISO date")
        return date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise AppError("invalid_date", "日期必須為有效的 YYYY-MM-DD。") from exc


def validate_calendar_filters(
    *, start_date: str = "", end_date: str = "", event_type: str = "",
) -> tuple[str, str]:
    """Validate a query independently of the index, cache and PDF contents."""
    start, end = _query_date(start_date), _query_date(end_date)
    if start and end and start > end:
        raise AppError("invalid_date_range", "開始日期不可晚於結束日期。")
    if event_type and event_type not in _TYPES:
        raise AppError("invalid_event_type", "未支援的校曆事項類別。", details={"available": list(_TYPES)})
    return start, end


def calendar_timeline(
    result: Row,
    *,
    start_date: str = "",
    end_date: str = "",
    event_type: str = "",
    include_ics: bool = False,
) -> Row:
    """Filter verified captions by inclusive overlap without clipping the official dates."""
    start, end = validate_calendar_filters(start_date=start_date, end_date=end_date, event_type=event_type)
    cal = result["calendar"]
    year = cal["academic_year"]
    pages = result["pages"]
    header = pages[0]["text"] if pages else ""
    title = _TITLE.search(header)
    if not title or f"{title[1]}-{title[2]}" != year or int(title[1]) + 1 != int(title[2]):
        raise AppError("calendar_unverified", "無法核對 PDF 學年，請查看原文。")
    if ("夜間" in header) != (cal["track"] == "evening_4_term"):
        raise AppError("calendar_unverified", "PDF 的夜間標記與所選校曆不符，請查看原文。")

    events, weeks, issues = [], [], []
    revisions = set()
    for item in pages:
        page = item["page"]
        text = item["text"].replace("㇐", "一").replace("（", "(").replace("）", ")")
        if len(text) > 100_000:
            issues.append({"page": page, "code": "unsupported_layout"})
            continue
        if _TITLE.findall(text) != [title.groups()] or ("夜間" in text) != ("夜間" in header):
            issues.append({"page": page, "code": "unexpected_page_header"})
            continue
        revisions.update(re.findall(r"最終修改日期:\s*(\d{4}/\d{1,2}/\d{1,2})", text))
        if "重要事項及假期" in text:
            found, grid, errors = _monthly(text, page, int(title[1]))
        elif "週次" in text and "星期" in text:
            # A long Chinese caption can wrap. Never join a grid label or the next month.
            text = re.sub(
                r"(?<=[\u4e00-\u9fff])\n(?![一二三四五六七八九十]+(?:月|\s))(?=[\u4e00-\u9fff])", "", text
            )
            found, grid, errors = _weekly(text, page, int(title[1]))
        else:
            found, grid, errors = [], [], ["unsupported_layout"]
        events.extend(found)
        weeks.extend(grid)
        if not found:
            errors.append("no_verified_events")
        issues.extend({"page": page, "code": code} for code in errors)

    def overlaps(row: Row) -> bool:
        return (not start or row["end_date"] >= start) and (not end or row["start_date"] <= end)

    visible = [e for e in events if overlaps(e) and (not event_type or e["event_type"] == event_type)]
    if len(revisions) > 1:
        issues.append({"page": None, "code": "mixed_revisions"})
    all_pages = result["total_pages"] == len(pages)
    out = {
        **{key: val for key, val in result.items() if key not in ("pages", "note")},
        "timezone": DEFAULT_TIMEZONE,
        "printed_revision": next(iter(revisions)) if len(revisions) == 1 else None,
        "needs_visual_review": bool(result.get("needs_visual_review") or issues or not all_pages),
        "filters": {"start_date": start, "end_date": end, "event_type": event_type},
        "events": sorted(visible, key=lambda e: (e["start_date"], e["end_date"], e["title"])),
        "count": len(visible),
        "teaching_weeks": [w for w in weeks if overlaps(w)],
        "coverage": {
            "all_pages_read": all_pages,
            "dated_events_before_filters": len(events),
            "issues": issues,
            "scope": "只擷取可核實的日期文字和明列週次，不推算色塊、個人考試或 URP 課節。",
        },
        "note": (
            "日期首尾均含，按重疊篩選。週次僅表示月表該行的標籤，可分段或重複。"
            "假期不自動取消課節，請按所屬課程、個人課表及大學最新通告核實。"
        ),
    }
    if include_ics:
        out["ics_content"], out["summary"] = build_academic_ics(out)
    return out


def build_academic_ics(timeline: Row) -> tuple[str, Row]:
    """Publish date markers as transparent all-day events, never as personal appointments."""
    meta = timeline["calendar"]
    pdf = urlsplit(meta["pdf_url"])
    if pdf.scheme != "https" or pdf.netloc.lower() not in ALLOWED_CALENDAR_HOSTS:
        raise AppError("disallowed_calendar_host", "校曆來源網址無效。")
    url = pdf._replace(query="", fragment="").geturl()
    cal = _new_calendar(meta["title"], DEFAULT_TIMEZONE)
    seen: dict[str, int] = {}
    now = datetime.now(UTC)
    for row in timeline["events"]:
        e = Event()
        seed = "|".join([meta["track"], meta["academic_year"], row["start_date"], row["title"]])
        e.add("uid", f"cityu-academic-{_unique_uid_hash(seed, seen)}@cityu-tronclass-mcp")
        e.add("dtstamp", now)
        e.add("dtstart", date.fromisoformat(row["start_date"]))
        e.add("dtend", date.fromisoformat(row["end_date"]) + timedelta(days=1))
        e.add("transp", "TRANSPARENT")
        e.add("summary", _single_line(row["title"]))
        e.add(
            "description",
            _description_text(
                [f"{meta['title']} 第 {row['source_page']} 頁", url, "日期提示，非個人課表或考試安排。"]
            ),
        )
        cal.add_component(e)
    return _render_ics_text(cal), {
        "events_created": len(timeline["events"]),
        "note": "以全天、不佔用時間的日期提示匯出。下午事項保留原標題，不假設具體時間。",
    }


def with_calendar_context(timetable: Row, timeline: Row) -> Row:
    """Compare only actual URP dates to an explicitly chosen calendar. Never edit sessions."""
    meta = timeline["calendar"]
    year = str(timetable.get("academic_year") or "")
    if year not in {
        meta["academic_year"],
        meta["academic_year"][:4],
        meta["academic_year"].replace("-", "/"),
    }:
        return {**timetable, "calendar_context": {"available": False, "reason": "academic_year_mismatch"}}
    if not timeline["events"] and not timeline["teaching_weeks"]:
        return {**timetable, "calendar_context": {"available": False, "reason": "calendar_unverified"}}

    sessions = timetable["sessions"]
    days: dict[str, list[int]] = {d: [] for d in timetable.get("covered_dates", [])}
    for index, row in enumerate(sessions):
        days.setdefault(row["date"], []).append(index)
    urp_holidays = {row["date"]: row["label"] for row in timetable.get("holidays", [])}
    selected = timetable.get("selected_week_number") if timetable.get("scope") == "week" else None
    comparisons, checks = [], []
    for day, indexes in sorted(days.items()):
        printed = [w for w in timeline["teaching_weeks"] if w["start_date"] <= day <= w["end_date"]]
        week = printed[0] if len(printed) == 1 else {}
        labels = {
            int(m[1])
            for i in indexes
            if (m := re.fullmatch(r"第\s*(\d{1,2})\s*[周週]", sessions[i].get("week_label", "")))
        }
        if selected:
            labels.add(selected)
        # Semester-mode days without a lesson do not have a verified URP label.
        if labels:
            comparison = {
                "urp_week": next(iter(labels)) if len(labels) == 1 else None,
                "calendar_week": week.get("week"),
                "source_page": week.get("source_page"),
            }
            if (
                comparisons
                and all(comparisons[-1][k] == v for k, v in comparison.items())
                and (date.fromisoformat(day) - date.fromisoformat(comparisons[-1]["end_date"])).days == 1
            ):
                comparisons[-1]["end_date"] = day
            else:
                status = "unknown"
                if comparison["urp_week"] and comparison["calendar_week"]:
                    status = "same" if comparison["urp_week"] == comparison["calendar_week"] else "different"
                comparisons.append({**comparison, "start_date": day, "end_date": day, "status": status})

        if not indexes:
            continue
        notices = [
            event
            for event in timeline["events"]
            if event["start_date"] <= day <= event["end_date"]
            and event["event_type"] in {"holiday", "break", "exam", "deferred_exam"}
        ]
        makeup = [i for i in indexes if sessions[i].get("session_tag") in {"補課", "补课"}]
        cancelled = [i for i in indexes if sessions[i].get("is_cancelled")]
        if notices or makeup or cancelled or day in urp_holidays:
            checks.append(
                {
                    "date": day,
                    "session_indexes": indexes,
                    "makeup_indexes": makeup,
                    "cancelled_indexes": cancelled,
                    "urp_holiday": urp_holidays.get(day),
                    "calendar_events": notices,
                }
            )

    context = {
        "available": True,
        "calendar": meta,
        "pdf_sha256": timeline.get("pdf_sha256"),
        "pdf_cached_at": timeline.get("pdf_cached_at"),
        "coverage": {
            "calendar": timeline["coverage"],
            "partial_session_page": bool(
                timetable.get("sessions_offset") or timetable.get("has_more_sessions")
            ),
            "returned_sessions": len(sessions),
            "dates_checked": len(days),
        },
        "week_comparisons": comparisons,
        "session_checks": checks,
        "note": (
            "僅按實際日期比對，週次差異不代表課表錯誤。索引由 0 起，對應本頁 sessions。"
            "假期、考試週同日僅供核實，未推斷個人考試、停課或所屬校曆。URP 補課、停課原樣保留。"
        ),
    }
    return {**timetable, "calendar_context": context}
