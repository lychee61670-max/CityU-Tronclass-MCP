"""Public URP offering search, class rules and date-specific schedule comparisons.

The list is published in two languages, in different orders. Only the opaque
class ID joins them. Candidate schedules use the per-class dated rows, never a
weekly recurrence expanded from the catalogue.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from itertools import product
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag

from .campuses import describe_location, identify_campus
from .config import (
    DEFAULT_TIMEZONE,
    DEFAULT_URP_RPM,
    DEFAULT_USER_AGENT,
    URP_HOST,
    URP_RPM_ENV,
    build_ssl_context,
    configured_rpm,
)
from .errors import AppError
from .http_client import (
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    request_get_with_retry,
)
from .privacy import strip_hidden_html
from .search_text import search_key
from .urp_timetable import normalize_semester_code

SELECTION_URL = f"https://{URP_HOST}/ClassSelectPresent/"
OFFERINGS_URL = SELECTION_URL + "Home/ShowClassMCU"
_SCHEDULE = SELECTION_URL + "Home/ShowClopTimeTable/"
_GRADES = SELECTION_URL + "Home/GetGradeByCollId"
_RULES = f"https://{URP_HOST}/ClassSelectWeb/ClassDetail/ClassDetail/"
_ZH = "zh-Hant,zh-TW,zh;q=0.9"
_EN = "en-US,en;q=0.9"
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TIME = r"(?:[01]\d|2[0-3]):[0-5]\d"
_PERIOD = re.compile(rf"(\d{{1,2}})/({_TIME})\s*-\s*({_TIME})")
_WEEKDAYS = "一二三四五六日"
_DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MAX_RULES = 5
_MAX_OFFERINGS = 10


def _client(transport: httpx.BaseTransport | None) -> httpx.Client:
    def strip_cookies(request: httpx.Request) -> None:
        # Even a retry on the same connection must stay anonymous.
        request.headers.pop("cookie", None)

    return httpx.Client(
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "text/html"},
        verify=build_ssl_context(),
        follow_redirects=False,
        trust_env=False,
        timeout=15,
        transport=transport,
        event_hooks={"request": [strip_cookies]},
    )


def _fetch(
    client: httpx.Client, url: str, language: str, params: dict[str, Any] | None = None
) -> httpx.Response:
    """No student vault, free-text filters, redirects or URLs supplied by callers."""
    ensure_allowed_url(url, allowed_hosts={URP_HOST})
    try:
        response = request_get_with_retry(
            client,
            url,
            headers={"Accept-Language": language},
            params=params,
            rate_limiter=get_shared_rate_limiter(URP_HOST, rpm=configured_rpm(URP_RPM_ENV, DEFAULT_URP_RPM)),
            circuit_breaker=get_shared_circuit_breaker(URP_HOST),
            max_retries=1,
        )
    except httpx.HTTPError as exc:
        raise AppError("offerings_fetch_failed", f"無法讀取公開選科資料（{type(exc).__name__}）。") from exc
    if response.status_code != 200:
        raise AppError("offerings_fetch_failed", f"公開選科頁面回應 HTTP {response.status_code}。")
    if len(response.content) > 4_000_000:
        raise AppError("offerings_too_large", "公開選科頁面超出解析上限。")
    return response


def _read(
    client: httpx.Client, url: str, language: str = _ZH, *, programme: str = "", grade: int = 0
) -> BeautifulSoup:
    # The web form includes a 'random' parameter. URP's 60s page cache can
    # otherwise return the Chinese table to an English request and vice
    # versa. Reuse two cache keys instead of bypassing the cache on each call.
    params: dict[str, Any] = {}
    if url == OFFERINGS_URL:
        params["random"] = "0.1" if language == _ZH else "0.2"
        if programme:
            params.update(CollId=programme, Grade=grade)
    page = BeautifulSoup(strip_hidden_html(_fetch(client, url, language, params).text), "html.parser")
    if programme:
        for control, wanted in (("CollId", programme), ("Grade", str(grade))):
            selected = page.select(f"#{control} option[selected][value]:not([disabled])")
            if len(selected) != 1 or selected[0]["value"] != wanted:
                raise AppError("offering_filter_ignored", "公開科目頁面未確認所選專業或年級。")
    return page


def _text(tag: Tag | None) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()) if tag else ""


def _programme_scope(client: httpx.Client, programme: str, grade: int) -> dict[str, Any]:
    """Only send a programme/grade pair after checking the public selector's own options."""
    page = _read(client, OFFERINGS_URL)
    options = {
        option["value"]: _text(option)
        for option in page.select("#CollId option[value]:not([disabled])")
        if _ID.fullmatch(option["value"])
    }
    if not options:
        raise AppError("offering_programmes_unavailable", "無法確認公開專業選項。")
    if programme not in options:
        raise AppError(
            "invalid_programme",
            "請使用當期公開科目一覽列出的專業代碼。",
            details={"source_url": OFFERINGS_URL, "available_codes": sorted(options)},
        )
    try:
        choices = _fetch(client, _GRADES, _ZH, {"CollId": programme}).json()
    except ValueError:
        choices = None
    if not isinstance(choices, list) or not all(type(v) is int and 1 <= v <= 99 for v in choices):
        raise AppError("offering_grades_unavailable", "無法確認公開年級選項。")
    if grade not in choices:
        raise AppError(
            "invalid_grade",
            "請使用該專業的公開年級選項。",
            details={"source_url": OFFERINGS_URL, "available_grades": choices},
        )
    return {"programme": programme, "label": options[programme], "grade": grade}


def _term(page: BeautifulSoup) -> dict[str, str]:
    title = _text(page.select_one("#main_title"))
    match = re.search(r"(20\d{2})\s*[/\-]\s*(20\d{2})學年度?第([一二三123])學期", title)
    if not match or int(match[1]) + 1 != int(match[2]):
        raise AppError("offering_term_unknown", "無法從選科公告標題確認學期。")
    term = str("一二三".index(match[3]) + 1) if match[3] in "一二三" else match[3]
    return {"academic_year": match[1], "semester": term, "title": title, "source_url": SELECTION_URL}


def _date_range(raw: str) -> tuple[str, str]:
    parts = re.findall(r"\b\d{4}/\d{1,2}/\d{1,2}\b", raw)
    if len(parts) == 2:
        try:
            start, end = (datetime.strptime(value, "%Y/%m/%d").date() for value in parts)
            if start <= end:
                return start.isoformat(), end.isoformat()
        except ValueError:
            pass
    return "", ""


def _weekly_periods(raw: str) -> list[dict[str, Any]]:
    """Allow both repeated weekdays and two explicitly numbered adjacent periods."""
    periods: list[dict[str, Any]] = []
    for part in filter(None, (part.strip() for part in re.split("[;；]", raw))):
        day = re.fullmatch(r"星期([一二三四五六日天])\s*(.*)", part)
        if not day:
            return []
        weekday = _WEEKDAYS.index(day[1].replace("天", "日")) + 1
        previous = None
        for slot in re.split(r"\s+-\s+", day[2]):
            match = _PERIOD.fullmatch(slot)
            if not match or match[2] >= match[3] or (previous is not None and int(match[1]) != previous + 1):
                return []
            previous = int(match[1])
            periods.append(
                {"weekday": weekday, "period": match[1], "start_time": match[2], "end_time": match[3]}
            )
    return periods


def _catalogue(page: BeautifulSoup) -> tuple[str, dict[str, dict[str, Any]], int]:
    table = page.select_one(".main_table table")
    headings = [_text(cell) for cell in table.select("th")] if table else []
    if headings == [
        "",
        "科目名稱",
        "選科規定",
        "學分",
        "必選",
        "容量",
        "授課語言",
        "教師姓名",
        "起迄日期",
        "上課時段",
        "教室",
        "選科說明",
    ]:
        locale = "zh"
    elif headings == [
        "",
        "Course",
        "Course selection regulations",
        "Credit",
        "Required",
        "Class Capacity",
        "Teaching language",
        "Teacher",
        "Start and end date",
        "Time",
        "Room",
        "Description of course selection",
    ]:
        locale = "en"
    else:
        raise AppError("offering_schema_unknown", "公開科目表的欄位結構無法識別。")
    items: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    skipped = 0
    for row in table.select("tr"):
        cells = row.find_all("td", recursive=False)
        if not cells:
            continue
        link = row.select_one("[data-clasid]")
        identifier = str(link.get("data-clasid", "")) if link else ""
        if len(cells) != len(headings) or not _ID.fullmatch(identifier):
            skipped += 1
            continue
        if identifier in items or identifier in duplicates:
            skipped += 1 + int(identifier in items)
            items.pop(identifier, None)
            duplicates.add(identifier)
            continue
        fields = [_text(cell) for cell in cells]
        if not fields[1]:
            skipped += 1
            continue
        start, end = _date_range(fields[8])
        items[identifier] = {
            "offering_id": identifier,
            "course_name": fields[1],
            "credits": float(fields[3]) if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", fields[3]) else None,
            "category": fields[4],
            "capacity": int(fields[5]) if re.fullmatch("[0-9]{1,5}", fields[5]) else None,
            "language": fields[6],
            "instructor": fields[7],
            "start_date": start,
            "end_date": end,
            "date_text": fields[8],
            "time_text": fields[9],
            "periods": _weekly_periods(fields[9]),
            **describe_location(fields[10]),
            "notes": fields[11],
            "rules_url": _RULES + identifier,
            "schedule_url": _SCHEDULE + identifier,
        }
    if not items and skipped:
        raise AppError("offering_schema_unknown", "公開科目表內沒有可辨識的班次編號。")
    return locale, items, skipped


def _bilingual_catalogue(
    client: httpx.Client, gaps: list[dict[str, Any]], programme: str, grade: int
) -> list[dict[str, Any]]:
    pages: dict[str, dict[str, dict[str, Any]]] = {}
    for expected, header in (("zh", _ZH), ("en", _EN)):
        try:
            locale, rows, skipped = _catalogue(
                _read(client, OFFERINGS_URL, header, programme=programme, grade=grade)
            )
        except AppError as exc:
            if not pages and expected == "en":
                raise
            gaps.append({"source": expected, "reason": exc.code})
            continue
        if skipped:
            gaps.append({"source": locale, "reason": "invalid_or_duplicate_rows", "count": skipped})
        if locale != expected:
            gaps.append({"source": expected, "reason": "unexpected_locale", "actual": locale})
        pages.setdefault(locale, rows)
    zh, en = pages.get("zh", {}), pages.get("en", {})
    if len(pages) == 2 and zh.keys() != en.keys():
        gaps.append({"source": "list", "reason": "locale_id_mismatch", "count": len(zh.keys() ^ en.keys())})
    items = []
    for identifier in dict.fromkeys([*zh, *en]):
        item = zh.get(identifier) or en[identifier]
        if identifier in zh and identifier in en:
            english = en[identifier]
            changed = [
                key
                for key in ("credits", "capacity", "instructor", "date_text", "time_text", "location")
                if item[key] != english[key]
            ]
            if changed:
                gaps.append({"offering_id": identifier, "reason": "locale_conflict", "fields": changed})
                item["alternate_values"] = {key: english[key] for key in changed}
        item["course_name_en"] = en.get(identifier, {}).get("course_name", "")
        item["category_en"] = en.get(identifier, {}).get("category", "")
        items.append(item)
    return items


def _rule_entry(line: str) -> dict[str, str]:
    code = re.search(r"\[\(([A-Z0-9-]+)\)", line)
    requirement = re.fullmatch(
        r"(?:[0-9]+\.)?\s*修過\s*科目[：:]\s*\[[^\]]+\]\s*(需及格\s*可選科|不限制分數\s*不可選科)",
        line,
    )
    if requirement:
        kind = "must_pass" if requirement[1].startswith("需及格") else "excluded_if_taken"
    elif line == "目前沒有任何擋修規定":
        kind = "none_listed"
    else:
        kind = "unclassified"
    return {"kind": kind, "course_code": code[1] if code else "", "text": line}


def _rules(page: BeautifulSoup) -> dict[str, Any]:
    sections: dict[str, list[str]] = {}
    for title in page.select(".degree_courseInfo"):
        detail = title.find_next_sibling()
        if not detail or "degree_courseDetail" not in detail.get("class", []):
            continue
        for br in detail.find_all("br"):
            br.replace_with("\x1f")
        lines = [" ".join(x.split()) for x in detail.get_text(" ").split("\x1f")]
        sections[_text(title)] = [line for line in lines if line]
    if not all(sections.get(key) for key in ("系級限制", "擋修規定", "選科權重")):
        raise AppError("offering_rules_unknown", "選科規定欄位不完整，請核對班次原頁。")
    programmes = []
    for line in sections["系級限制"]:
        code = re.search(r"\(([A-Z0-9]+)\)", line)
        decision = re.search(r"\[(不可選科|可選科)\]", line)
        programmes.append(
            {
                "programme": code[1] if code else "",
                "grades": re.findall(r"(\d+)年級", line),
                "restriction": decision[1] if decision else "",
                "text": line,
            }
        )
    return {
        "course_information": sections.get("科目資訊", []),
        "programme_restrictions": programmes,
        "course_restrictions": [_rule_entry(line) for line in sections["擋修規定"]],
        "lottery_weighting": sections["選科權重"],
    }


def _within_time(item: dict[str, Any], weekday: int, start: str, end: str) -> bool:
    if not (weekday or start or end):
        return True
    periods = [p for p in item["periods"] if not weekday or p["weekday"] == weekday]
    return bool(periods) and all(
        (not start or start <= p["start_time"]) and (not end or p["end_time"] <= end) for p in periods
    )


def _category_matches(item: dict[str, Any], category: str) -> bool:
    # 「課程選修」 is also a substring of 「跨課程選修」. Keep the two distinct
    # while still accepting broader queries such as 「選修」.
    if category in {"课程选修", "通识选修", "跨课程选修", "课程必修", "通识必修"}:
        return category == search_key(item["category"])
    return category in search_key(item["category"]) or category in search_key(item["category_en"])


def search_course_offerings(
    *,
    keyword: str = "",
    academic_year: str = "",
    semester: str = "",
    programme: str = "",
    grade: int = 0,
    category: str = "",
    instructor: str = "",
    weekday: int = 0,
    location: str = "",
    language: str = "",
    start_time: str = "",
    end_time: str = "",
    limit: int = 20,
    offset: int = 0,
    include_rules: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Search the current public listing. Only optional programme/grade choices go to URP."""
    if not 1 <= limit <= 100 or offset < 0 or not 0 <= weekday <= 7:
        raise AppError(
            "invalid_offering_filter", "limit 必須為 1–100，offset ≥ 0，weekday 為 1–7（0 不限）。"
        )
    if any(t and not re.fullmatch(_TIME, t) for t in (start_time, end_time)) or (
        start_time and end_time and start_time >= end_time
    ):
        raise AppError("invalid_time", "請使用 HH:MM 並確保結束時間晚於開始時間。")
    year = re.fullmatch(r"(20\d{2})(?:[-/](20\d{2}))?", academic_year.strip())
    if academic_year.strip() and (not year or (year[2] and int(year[1]) + 1 != int(year[2]))):
        raise AppError("invalid_academic_year", "請使用學年起始年份，例如 2026 或 2026/2027。")
    term_code = normalize_semester_code(semester)
    programme = programme.strip().upper()
    if (
        bool(programme) != bool(grade)
        or not 0 <= grade <= 99
        or (programme and not re.fullmatch("[A-Z0-9]{1,16}", programme))
    ):
        raise AppError("invalid_programme_filter", "專業代碼與年級必須同時指定，或同時省略。")
    category_key = search_key(category)
    language_key = {"english": "英語", "英文": "英語", "cantonese": "廣東話", "chinese": "中文"}.get(
        search_key(language), language
    )
    location_key = {"golden dragon": "golden_dragon", "city viva": "city_viva"}.get(
        search_key(location), location
    )
    criteria = [
        (search_key(value), fields)
        for value, fields in (
            (keyword, ("course_name", "course_name_en", "offering_id")),
            (instructor, ("instructor",)),
            (location_key, ("location", "campus", "campus_name", "building")),
            (language_key, ("language",)),
        )
        if value.strip()
    ]
    gaps: list[dict[str, Any]] = []
    term: dict[str, str] = {}
    with _client(transport) as client:
        try:
            term = _term(_read(client, SELECTION_URL))
        except AppError as exc:
            if year or term_code:
                raise
            gaps.append({"source": "selection_home", "reason": exc.code})
        if (year and year[1] != term["academic_year"]) or (
            term_code and term_code != f"10:{term['semester']}0"
        ):
            raise AppError(
                "semester_not_available",
                "科目一覽只展示當前選科期的公開班次，無法查詢指定學期。",
                details={"announced_term": term},
            )
        scope = _programme_scope(client, programme, grade) if programme else None
        items = _bilingual_catalogue(client, gaps, programme, grade)
        matches = [
            item
            for item in items
            if all(any(key in search_key(item[field]) for field in fields) for key, fields in criteria)
            and _category_matches(item, category_key)
            and _within_time(item, weekday, start_time, end_time)
        ]
        page = matches[offset : offset + limit]
        if include_rules:
            for item in page[:_MAX_RULES]:
                try:
                    item["rules"] = _rules(_read(client, item["rules_url"]))
                except AppError as exc:
                    gaps.append({"source": "rules", "offering_id": item["offering_id"], "reason": exc.code})
            if len(page) > _MAX_RULES:
                gaps.append({"source": "rules", "reason": "budget", "count": len(page) - _MAX_RULES})

    if not items:
        gaps.append({"source": "list", "reason": "no_public_rows"})
    missing = {
        key: sum(not row[key] for row in items)
        for key in ("language", "periods", "start_date", "instructor", "category")
    }
    missing["campus"] = sum(row["campus"] == "unknown" for row in items)
    for key, requested in (
        ("periods", weekday or start_time or end_time),
        ("language", language.strip()),
        ("campus", location.strip()),
        ("instructor", instructor.strip()),
        ("category", category.strip()),
    ):
        if requested and missing[key]:
            gaps.append(
                {"source": "list", "reason": "incomplete_filter_field", "field": key, "count": missing[key]}
            )
    return {
        "ok": True,
        "source_url": OFFERINGS_URL,
        "fetched_at": datetime.now(UTC).isoformat(),
        "timezone": DEFAULT_TIMEZONE,
        "announced_term": term,
        "programme_filter": scope,
        "coverage": {
            "listing_count": len(items),
            "categories": dict(Counter(row["category"] for row in items)),
            "languages": dict(Counter(row["language"] for row in items)),
            "missing": missing,
            "gaps": gaps,
            "complete": not gaps and offset == 0 and len(page) == len(matches),
        },
        "total": len(matches),
        "offset": offset,
        "has_more": offset + len(page) < len(matches),
        "offerings": page,
        "notes": [
            "只涵蓋公開科目一覽，學期取自選科首頁。班容量不代表餘位，公開班次不保證個人可選。",
            "時間篩選要求指定日的各節均在範圍內，實際日期請核對班次課表。",
            "選科規定按班次原文分列，多條規定的組合關係及個人資格需另核實。",
        ],
    }


@dataclass(frozen=True)
class _Meeting:
    source: str
    day: str
    start: str
    end: str
    location: str
    campus: str
    period: str = ""

    def summary(self) -> dict[str, str]:
        return {
            "source": self.source,
            "start_time": self.start,
            "end_time": self.end,
            "location": self.location,
            "campus": self.campus,
            "period": self.period,
        }


def _dated_periods(page: BeautifulSoup, identifier: str) -> tuple[list[_Meeting], int]:
    """Dates switch from day/month to month/day with locale. Validate the printed weekday."""
    table = page.select_one(".main_table table")
    labels = [_text(th) for th in table.select("th")] if table else []
    if labels == ["日期", "開始節次", "結束節次", "老師姓名", "教室ID"]:
        date_format, weekdays = "%d/%m/%Y", tuple("星期" + d for d in _WEEKDAYS)
    elif labels == ["Date", "Start Time", "End Time", "Teacher", "Room"]:
        date_format, weekdays = "%m/%d/%Y", _DAY_NAMES
    else:
        raise AppError("offering_schedule_unknown", "班次課表欄位不完整，請核對原頁。")
    periods: list[_Meeting] = []
    skipped = 0
    for row in table.select("tr"):
        cells = [_text(td) for td in row.find_all("td", recursive=False)]
        if not cells:
            continue
        if len(cells) != 5:
            skipped += 1
            continue
        day, _, weekday = cells[0].partition("(")
        try:
            parsed = datetime.strptime(day.strip(), date_format).date()
        except ValueError:
            skipped += 1
            continue
        start, end = (_PERIOD.fullmatch(cell) for cell in cells[1:3])
        # A combined row names the first and last periods, with a break
        # in between. Only adjacent period numbers make both times explicit.
        if (
            weekday != weekdays[parsed.weekday()] + ")"
            or not start
            or not end
            or start[2] >= start[3]
            or end[2] >= end[3]
            or (cells[1] != cells[2] and (int(end[1]) != int(start[1]) + 1 or end[2] < start[3]))
        ):
            skipped += 1
            continue
        for slot in [start] if cells[1] == cells[2] else [start, end]:
            periods.append(
                _Meeting(
                    identifier,
                    parsed.isoformat(),
                    slot[2],
                    slot[3],
                    cells[4],
                    identify_campus(cells[4]),
                    slot[1],
                )
            )
    if not periods:
        raise AppError("offering_schedule_unknown", "沒有可核對的逐日課節，不能判定無衝突。")
    return periods, skipped


def _schedule_patterns(periods: list[_Meeting]) -> list[dict[str, Any]]:
    """Group equal dated slots so the full evidence fits without inventing recurrences."""
    patterns: dict[tuple[str, ...], dict[str, Any]] = {}
    for meeting in sorted(periods, key=lambda item: (item.start, item.day)):
        key = (meeting.period, meeting.start, meeting.end, meeting.location)
        if key not in patterns:
            patterns[key] = {
                "period": meeting.period,
                "start_time": meeting.start,
                "end_time": meeting.end,
                "location": meeting.location,
                "campus": meeting.campus,
                "dates": [],
            }
        patterns[key]["dates"].append(meeting.day)
    return list(patterns.values())


def _personal_periods(rows: list[dict[str, Any]]) -> tuple[list[_Meeting], list[int], int]:
    if len(rows) > 500:
        raise AppError("too_many_sessions", "每次最多比較 500 個個人課節。")
    meetings: list[_Meeting] = []
    skipped: list[int] = []
    cancelled = 0
    for index, row in enumerate(rows):
        if row.get("is_cancelled") is True:
            cancelled += 1
            continue
        day, start, end, location = (row.get(k, "") for k in ("date", "start_time", "end_time", "location"))
        try:
            valid = (
                all(isinstance(x, str) for x in (day, start, end, location))
                and len(location) <= 300
                and row.get("is_cancelled", False) is False
                and date.fromisoformat(day).isoformat() == day
                and re.fullmatch(_TIME, start)
                and re.fullmatch(_TIME, end)
                and start < end
            )
        except ValueError:
            valid = False
        if not valid:
            skipped.append(index)
            continue
        # Use only a local index, never send course names, teachers or user data to URP.
        meetings.append(_Meeting(f"sessions[{index}]", day, start, end, location, identify_campus(location)))
    return meetings, skipped, cancelled


def _plans(
    ids: list[str],
    alternatives: bool,
    groups: list[list[str]] | None,
) -> tuple[list[str], list[tuple[str, ...]]]:
    if alternatives and groups:
        raise AppError("invalid_choices", "alternatives 與 choice_groups 請擇一。")
    groups = groups or []
    if any(not group or len(group) > _MAX_OFFERINGS for group in groups) or len(groups) > _MAX_OFFERINGS:
        raise AppError("invalid_choices", "各候選組須有班次，合計最多十個。")
    all_ids = [*ids, *(key for group in groups for key in group)]
    if (
        not 1 <= len(all_ids) <= _MAX_OFFERINGS
        or not all(isinstance(key, str) and _ID.fullmatch(key) for key in all_ids)
        or len(set(all_ids)) != len(all_ids)
    ):
        raise AppError("invalid_offering_ids", "請提供一至十個相異的公開班次 offering_id（含候選組）。")
    if alternatives:
        return ids, [(key,) for key in ids]
    return all_ids, [(*ids, *choice) for choice in product(*groups)]


def _minutes(hhmm: str) -> int:
    return int(hhmm[:2]) * 60 + int(hhmm[3:])


def _day_findings(
    rows: list[_Meeting],
    plan: tuple[str, ...],
    transfer_minutes: int,
) -> Iterator[tuple[str, _Meeting, _Meeting, int]]:
    # Compare each selected class against the other classes and user rows,
    # never user rows against one another. For a multi-period class, report
    # the shortest transfer per direction rather than a risk for every break.
    overlaps: set[frozenset[str]] = set()
    nearest: dict[tuple[str, str], tuple[int, _Meeting, _Meeting]] = {}
    for candidate in rows:
        if candidate.source not in plan:
            continue
        for other in rows:
            if other.source in plan and other.source <= candidate.source:
                continue
            first, second = (candidate, other) if candidate.start <= other.start else (other, candidate)
            gap = _minutes(second.start) - _minutes(first.end)
            if gap < 0:
                overlaps.add(frozenset((first.source, second.source)))
                yield "overlap", first, second, _minutes(min(first.end, second.end)) - _minutes(second.start)
            elif gap < transfer_minutes:
                pair = (first.source, second.source)
                if pair not in nearest or gap < nearest[pair][0]:
                    nearest[pair] = gap, first, second
    for pair, (gap, first, second) in nearest.items():
        if frozenset(pair) in overlaps:
            continue
        if "unknown" in (first.campus, second.campus):
            yield "unknown_transfer", first, second, gap
        elif first.campus != second.campus:
            yield "transfer_risk", first, second, gap


def _comparisons(
    plan: tuple[str, ...],
    schedules: dict[str, list[_Meeting]],
    personal: list[_Meeting],
    transfer_minutes: int,
) -> dict[tuple[Any, ...], dict[str, Any]]:
    days: dict[str, list[_Meeting]] = defaultdict(list)
    for key in plan:
        for meeting in schedules.get(key, []):
            days[meeting.day].append(meeting)
    for meeting in personal:
        if meeting.day in days:
            days[meeting.day].append(meeting)
    events: dict[tuple[Any, ...], dict[str, Any]] = {}
    for day, rows in sorted(days.items()):
        for kind, first, second, minutes in _day_findings(rows, plan, transfer_minutes):
            key = (
                kind,
                first.source,
                first.period,
                first.start,
                first.end,
                first.location,
                second.source,
                second.period,
                second.start,
                second.end,
                second.location,
            )
            if key not in events:
                measure = "overlap_minutes" if kind == "overlap" else "gap_minutes"
                events[key] = {
                    "type": kind,
                    "first": first.summary(),
                    "second": second.summary(),
                    measure: minutes,
                    "dates": [],
                }
            dates = events[key]["dates"]
            if not dates or dates[-1] != day:
                dates.append(day)
    return events


def check_schedule_conflicts(
    *,
    offering_ids: list[str],
    sessions: list[dict[str, Any]] | None = None,
    transfer_minutes: int = 30,
    alternatives: bool = False,
    choice_groups: list[list[str]] | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Enumerate bounded combinations, preserving unknowns and per-source failures."""
    if not 0 <= transfer_minutes <= 240:
        raise AppError("invalid_transfer_minutes", "跨校區預留時間須介乎 0 至 240 分鐘。")
    identifiers, combinations = _plans(offering_ids, alternatives, choice_groups)
    personal, invalid, cancelled = _personal_periods(sessions or [])
    schedules: dict[str, list[_Meeting]] = {}
    sources: dict[str, Any] = {}
    gaps: list[dict[str, Any]] = []
    if invalid:
        gaps.append({"source": "sessions", "reason": "invalid_sessions", "indices": invalid})
    with _client(transport) as client:
        _, listed, skipped = _catalogue(_read(client, OFFERINGS_URL))
        if skipped:
            gaps.append({"source": "list", "reason": "invalid_or_duplicate_rows", "count": skipped})
        for key in identifiers:
            if key not in listed:
                gaps.append({"source": key, "reason": "offering_not_listed"})
                continue
            item = listed[key]
            try:
                periods, missed = _dated_periods(_read(client, item["schedule_url"]), key)
            except AppError as exc:
                gaps.append({"source": key, "reason": exc.code})
                continue
            if missed:
                gaps.append({"source": key, "reason": "invalid_periods", "count": missed})
            schedules[key] = periods
            sources[key] = {
                "source_url": item["schedule_url"],
                "course_name": item["course_name"],
                "period_count": len(periods),
                "periods": _schedule_patterns(periods),
                "dates": sorted({period.day for period in periods}),
                "campuses": sorted({period.campus for period in periods}),
            }
    if not schedules:
        raise AppError("no_offering_schedules", "未取得可比較的班次課表。", details={"gaps": gaps})

    conflicts: list[dict[str, Any]] = []
    indices: dict[tuple[Any, ...], int] = {}
    plans = []
    truncated = False
    for plan in combinations:
        events = _comparisons(plan, schedules, personal, transfer_minutes)
        counts: Counter[str] = Counter()
        references = []
        for key, event in events.items():
            counts[event["type"]] += len(event["dates"])
            if key not in indices:
                if len(conflicts) >= 100:
                    truncated = True
                    continue
                indices[key] = len(conflicts)
                conflicts.append(event)
            references.append(indices[key])
        incomplete = any(gap["source"] in (*plan, "sessions") for gap in gaps)
        comparable = len(plan) >= 2 or bool(personal)
        plans.append(
            {
                "offering_ids": list(plan),
                "overlaps": counts["overlap"],
                "transfer_risks": counts["transfer_risk"],
                "unknown_transfers": counts["unknown_transfer"],
                "needs_verification": bool(
                    incomplete
                    or not comparable
                    or counts["unknown_transfer"]
                    or len(events) != len(references)
                ),
                "conflict_indices": references,
                "omitted_groups": len(events) - len(references),
            }
        )
    plans.sort(key=lambda p: (p["overlaps"], p["needs_verification"], p["transfer_risks"]))
    return {
        "ok": True,
        "source_url": OFFERINGS_URL,
        "fetched_at": datetime.now(UTC).isoformat(),
        "timezone": DEFAULT_TIMEZONE,
        "transfer_minutes": transfer_minutes,
        "coverage": {
            "complete": not gaps and not truncated and not any(p["needs_verification"] for p in plans),
            "gaps": gaps,
            "personal_sessions_used": len(personal),
            "scope": "selected_offerings_and_supplied_sessions",
            "personal_dates": sorted({meeting.day for meeting in personal}),
            "cancelled_sessions_skipped": cancelled,
            "conflicts_truncated": truncated,
            "schedules": sources,
        },
        "plans": plans,
        "conflicts": conflicts,
        "notes": [
            "僅比較所選班次與提供的逐日課節。個人課表由呼叫者提供，未核實是否涵蓋整個學期。",
            "個人課表缺少可核對的班次編號。如比較已選的班次，請確認是否與自身課節重複。",
            "重疊逐節計數，轉場取每天每對班次各方向最短間隔。跨校區預留分鐘數為自定門檻，並非實際交通時間。",
            "依重疊次數、待核實狀況及轉場風險排序，同分保留輸入順序。未核對選科資格、互斥及派位。",
        ],
    }
