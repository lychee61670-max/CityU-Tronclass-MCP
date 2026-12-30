"""Filter published library schedules, with narrowly scoped notice overrides.

The publisher has no live seat count. A match is a candidate under the hours
actually read, never a guarantee that the door is open or a seat is free.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from . import library_public as library
from .config import DEFAULT_TIMEZONE, LIBRARY_ANNOUNCEMENTS_URL
from .errors import AppError
from .search_text import search_key

_DAYS = "一二三四五六日"
_DAY_LABEL = re.compile(
    r"每日|星期[一二三四五六日](?:(?:至|和|及|、)(?:星期)?[一二三四五六日])*(?:及公眾假期)?|公眾假期"
)
_CLOCK = r"(?:[01]?\d|2[0-3]):[0-5]\d"
_HOURS = re.compile(rf"({_CLOCK}-{_CLOCK}(?:,{_CLOCK}-{_CLOCK})*)(?:\((學習共享空間|借閱區|藏書區)\))?")
_NOTICE_TITLE = re.compile("開放|開館|閉館|服務時間|暫停服務")
_DATED_CLOSURE = re.compile(
    r"閉館通知\((\d{1,2}月\d{1,2}(?:-\d{1,2})?日(?:[、,](?:\d{1,2}月)?\d{1,2}(?:-\d{1,2})?日)*)\)$"
)
_MAX_DETAILS = 3
_LOOKBACK_DAYS = 100


def _compact(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


def _date_input(value: str) -> Date:
    if not value:
        return datetime.now(ZoneInfo(DEFAULT_TIMEZONE)).date()
    try:
        result = Date.fromisoformat(value)
        if result.isoformat() != value:
            raise ValueError
    except ValueError as exc:
        raise AppError("invalid_date", "請提供有效日期（YYYY-MM-DD）。") from exc
    return result


def _minutes(clock: str) -> int:
    if not re.fullmatch(_CLOCK, clock):
        raise AppError("invalid_time", "時間須為澳門當地 24 小時制 HH:MM。")
    hours, minutes = clock.split(":")
    return int(hours) * 60 + int(minutes)


def _includes_weekday(label: str, day: Date) -> bool:
    if label == "每日":
        return True
    days = label.replace("星期", "").replace("及公眾假期", "")
    if "至" in days and len(days) == 3:
        return _DAYS.index(days[0]) <= day.weekday() <= _DAYS.index(days[-1])
    return _DAYS[day.weekday()] in days


def _windows(schedule: str, day: Date) -> list[dict[str, str]] | None:
    """None means unknown; an empty list means an explicit closure."""
    text = _compact(schedule)
    labels = list(_DAY_LABEL.finditer(text))
    if not labels or labels[0].start():
        return None
    lines = [
        text[label.end() : labels[i + 1].start() if i + 1 < len(labels) else len(text)].lstrip(":")
        for i, label in enumerate(labels)
        if _includes_weekday(label[0], day)
    ]
    if len(lines) != 1 or not lines[0]:
        return None
    if lines[0] == "閉館":
        return []
    # Every span in a comma-separated group belongs to the following label,
    # e.g. 9:00-13:00,14:00-18:30 (藏書區). Preserve the midday break.
    result = []
    cursor = 0
    while cursor < len(lines[0]):
        match = _HOURS.match(lines[0], cursor)
        if not match:
            return None
        for period in match[1].split(","):
            start, end = period.split("-")
            if _minutes(start) >= _minutes(end):
                return None
            result.append(
                {"start_time": start.zfill(5), "end_time": end.zfill(5), "area": match[2] or "全館未分區"}
            )
        cursor = match.end()
    return result


def _date_range(value: str) -> tuple[Date, Date] | None:
    """Only explicit, unambiguous dates in the library's published formats."""
    text = value.replace("年", "/").replace("月", "/").replace("日", "").replace("至", "-")
    match = re.fullmatch(r"(20\d\d)/(\d{1,2})/(\d{1,2})(?:-(?:(?:(20\d\d)/)?(\d{1,2})/)?(\d{1,2}))?", text)
    if not match:
        return None
    try:
        start = Date(int(match[1]), int(match[2]), int(match[3]))
        end = Date(int(match[4] or match[1]), int(match[5] or match[2]), int(match[6] or match[3]))
    except ValueError:
        return None
    return (start, end) if start <= end else None


@dataclass(frozen=True)
class _Rule:
    kind: str
    text: str
    hours: str = ""


def _holiday(day: Date, branch: str, body: str, table: list[list[str]]) -> _Rule | None:
    # Notices with exam extensions often include a separate list of branches
    # for holidays. Do not let the scope of one leak into the other.
    scope, marker, _ = body.partition("將於下列公眾假期閉館")
    scope = scope.rsplit("另外,", 1)[-1]
    for row in table[1:]:
        match = re.fullmatch(r"([0-9/-]+)(上午|下午)?(?:\(星期[^)]+\))?", _compact(row[0]))
        span = _date_range(match[1]) if match else None
        if match and span and span[0] <= day <= span[1]:
            if not marker or ("校區" not in scope and "共享空間" not in scope):
                return _Rule("unclear_scope", row[0])
            if branch in scope:
                return _Rule("partial_closure" if match[2] else "holiday", row[0])
    return None


def _seasonal(day: Date, branch: str, table: list[list[str]]) -> _Rule | None:
    # The library uses rowspans. A continuation row omits the campus, or
    # both campus and date. Refuse a malformed row rather than reusing a stale date.
    location = ""
    span = None
    for row in table[1:]:
        cells = [_compact(cell) for cell in row]
        if len(cells) == 4:
            location = cells.pop(0).replace("圖書館資訊服務中心", "圖書資訊服務中心")
        if len(cells) == 3:
            span = _date_range(cells.pop(0))
        if len(cells) != 2 or not span or not location:
            return None
        if (
            location == branch
            and span[0] <= day <= span[1]
            and _DAY_LABEL.fullmatch(cells[0])
            and _includes_weekday(cells[0], day)
        ):
            return _Rule("seasonal", f"{span[0]}–{span[1]}", " ".join(cells))
    return None


def _notice_rule(day: Date, branch: str, notice: dict[str, Any]) -> _Rule | None:
    body = _compact(notice["content_text"])
    name = _compact(branch)
    # Closures override longer exam hours on the same date.
    for table in notice["tables"]:
        if _compact(table[0][0]) == "閉館日期" and (rule := _holiday(day, name, body, table)):
            return rule
    maintenance = re.search(
        re.escape(name) + r"將於([0-9年月日至-]+)(?:進行維修工程,施工期間)?暫停開放", body
    )
    if maintenance and (span := _date_range(maintenance[1])) and span[0] <= day <= span[1]:
        return _Rule("temporary_closure", maintenance[1])
    extension = re.search(re.escape(name) + r"將於複習考試週期間\(([0-9年月日至-]+)\)延長開館時間", body)
    for table in notice["tables"]:
        if _compact(table[0][0]) == "校區" and (rule := _seasonal(day, name, table)):
            return rule
        if extension and _DAY_LABEL.fullmatch(_compact(table[0][0])):
            span = _date_range(extension[1])
            if span and span[0] <= day <= span[1]:
                return _Rule("exam_extension", extension[1], " ".join(" ".join(row) for row in table))
    return None


def _read_notices(
    day: Date,
    disabled_tools: Collection[str],
    transport: httpx.BaseTransport | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    notices: list[dict[str, Any]] = []
    coverage: dict[str, Any] = {
        "source_url": LIBRARY_ANNOUNCEMENTS_URL,
        "complete": False,
        "lookback_days": _LOOKBACK_DAYS,
        "max_details": _MAX_DETAILS,
        "details": [],
    }
    if "list_library_announcements" in disabled_tools:
        coverage["list_status"] = "disabled"
        return notices, coverage
    try:
        listing = library.list_library_announcements(limit=50, transport=transport, supplemental=True)
    except AppError as exc:
        coverage.update(list_status="failed", error_code=exc.code)
        return notices, coverage
    coverage.update(list_status="read", list_fetched_at=listing["fetched_at"], listed=listing["count"])
    if not listing["count"]:
        coverage["list_status"] = "empty_or_unrecognized"
        return notices, coverage
    candidates = []
    for item in listing["announcements"]:
        if not _NOTICE_TITLE.search(item["title"]):
            continue
        # A specific list of closing days entirely outside the requested
        # month is irrelevant. Never discard an unspecified or spanning range.
        closure = _DATED_CLOSURE.search(_compact(item["title"]))
        if closure and day.month not in {int(month) for month in re.findall(r"(\d{1,2})月", closure[1])}:
            continue
        published = _date_range(item["date"])
        if not published or 0 <= (day - published[0]).days <= _LOOKBACK_DAYS:
            candidates.append(item)
    coverage["potential_notices"] = len(candidates)
    if "read_library_announcement" in disabled_tools:
        coverage["detail_status"] = "disabled"
        return notices, coverage
    for item in candidates[:_MAX_DETAILS]:
        number = item["announcement_id"]
        status = {
            "announcement_id": number,
            "source_url": f"{library.LIBRARY_SITE}/announcement/{number}.html",
            "title": item["title"][:150],
        }
        coverage["details"].append(status)
        try:
            notice = library.read_library_announcement(number, transport=transport, supplemental=True)
        except AppError as exc:
            status.update(status="failed", error_code=exc.code)
            continue
        if not notice["content_text"]:
            status.update(status="empty_or_unrecognized", fetched_at=notice["fetched_at"])
            continue
        status.update(status="read", fetched_at=notice["fetched_at"])
        notices.append(notice)
    coverage["detail_status"] = (
        "partial" if len(notices) < len(candidates) else "read" if candidates else "no_candidate"
    )
    return notices, coverage


def _classify(
    branch: dict[str, str],
    day: Date,
    start: int | None,
    end: int | None,
    purpose: str,
    notices: list[dict[str, Any]],
) -> dict[str, Any]:
    location = branch["location"]
    rules = [
        (rule, n["announcement_id"]) for n in notices if (rule := _notice_rule(day, location, n)) is not None
    ]
    result: dict[str, Any] = {
        "location": location,
        "matched_hours": [],
        "notice_evidence": [
            {"announcement_id": number, "kind": rule.kind, "period": rule.text, "hours": rule.hours}
            for rule, number in rules
        ],
    }
    for rule, _ in rules:
        if rule.kind in {"holiday", "temporary_closure"}:
            return dict(result, status="closed", reason=rule.kind)
    for rule, _ in rules:
        if rule.kind in {"partial_closure", "unclear_scope"}:
            # No exact cutoff is given for 上午/下午. Never assume it is 12:00.
            return dict(result, status="uncertain", reason=rule.kind)
    schedules = {rule.hours for rule, _ in rules}
    if len(schedules) > 1:
        return dict(result, status="uncertain", reason="conflicting_notices")
    hours = _windows(next(iter(schedules), branch["schedule"]), day)
    if hours is None:
        return dict(result, status="uncertain", reason="unrecognized_hours")
    if not hours:
        return dict(result, status="closed", reason="scheduled_closure")
    allowed = [
        span
        for span in hours
        if (
            purpose == "all"
            or purpose == "study"
            and span["area"] in {"學習共享空間", "全館未分區"}
            or purpose == "collection"
            and span["area"] in {"借閱區", "藏書區"}
        )
    ]
    if not allowed:
        return dict(result, status="uncertain", reason="area_not_specified")
    for span in allowed:
        if start is None or (
            _minutes(span["start_time"]) <= start < _minutes(span["end_time"])
            and (end is None or end <= _minutes(span["end_time"]))
        ):
            result["matched_hours"].append(span)
    if not result["matched_hours"]:
        return dict(result, status="outside_hours", reason="no_continuous_window")
    return dict(result, status="candidate", reason="notice_hours" if rules else "weekly_hours")


def find_library_spaces(
    *,
    date: str = "",
    start_time: str = "",
    end_time: str = "",
    location: str = "",
    purpose: str = "all",
    disabled_tools: Collection[str] = (),
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Apply Macau local hours and a bounded review of recent library notices."""
    day = _date_input(date)
    start = _minutes(start_time) if start_time else None
    end = _minutes(end_time) if end_time else None
    if end is not None and (start is None or end <= start):
        raise AppError("invalid_time_range", "提供結束時間時，須提供較早且同日的開始時間。")
    if purpose not in {"all", "study", "collection"}:
        raise AppError("invalid_purpose", "用途請選 all、study 或 collection。")
    search = search_key(_compact(location))
    if len(search) > 80:
        raise AppError("invalid_location", "地點不可超過 80 字。")
    data = library.get_library_hours(transport=transport)
    if not data["branches"]:
        raise AppError("library_parse_error", "未能辨識圖書館分館時間。")
    notices, coverage = _read_notices(day, disabled_tools, transport)
    assessed = [
        _classify(branch, day, start, end, purpose, notices)
        for branch in data["branches"]
        if search in search_key(_compact(branch["location"]))
    ]
    candidates = [place for place in assessed if place["status"] == "candidate"]
    return {
        **data,
        "query": {
            "date": day.isoformat(),
            "timezone": DEFAULT_TIMEZONE,
            "start_time": start_time,
            "end_time": end_time,
            "location": location,
            "purpose": purpose,
        },
        "count": len(candidates),
        "spaces": candidates,
        "excluded": [place for place in assessed if place["status"] != "candidate"],
        "announcement_coverage": coverage,
        "notice": (
            "只列按已查時間表符合的候選地點，非即時開館或空座證明。自習可含未分區的全館時段。"
            "僅核對最新一頁近期公告中的可辨識規則，假期、臨時安排與分區服務仍須在官網確認。"
        ),
    }
