"""CityU Macau URP (OuterStudWeeklySchedule.aspx) timetable parser and client."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel

from .config import DEFAULT_TIMEZONE, URP_HOST
from .errors import AppError
from .urp_base import UrpBaseClient
from .vault import SessionVault

WEEK_POSTBACK_RE = re.compile(r"__doPostBack\(\s*'([^']+)'\s*,\s*'([^']*)'\s*\)")
DDMMYYYY_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
TIME_SLOT_RE = re.compile(r"(\d{1,2}:\d{2})\s*[-–~]\s*(\d{1,2}:\d{2})")
YEAR_4_RE = re.compile(r"(20\d{2})")
WEEKDAY_TAIL_RE = re.compile(r"星期[日一二三四五六天]\s*(.*)")


class TimetableSession(BaseModel):
    """Concrete class meeting session parsed from URP weekly timetable."""

    date: str
    weekday: int
    start_time: str
    end_time: str
    course_name: str
    instructor: str = ""
    location: str = ""
    week_label: str = ""
    holiday_note: str = ""
    session_tag: str = ""
    is_cancelled: bool = False


class UrpWeekInfo(BaseModel):
    """Teaching week entry in `#ContentPlaceHolder1_gvWeeks`."""

    week_number: int
    week_label: str
    start_date: str
    event_target: str


def normalize_semester_code(value: str) -> str:
    """Normalize human semester labels to URP dropdown values (`10:10` / `10:20`)."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered in {"1", "10", "10:10", "first", "sem1", "term1", "第一學期", "第一学期"}:
        return "10:10"
    if lowered in {"2", "20", "10:20", "second", "sem2", "term2", "第二學期", "第二学期"}:
        return "10:20"
    raise AppError(
        "invalid_semester",
        f"無法識別的學期代碼：{value}",
        hint="請使用 `1` / `10:10`（第一學期）或 `2` / `10:20`（第二學期）。",
    )


def normalize_academic_year(value: str) -> str:
    """Extract the starting 4-digit academic year (e.g. `2026-2027` -> `2026`)."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    match = YEAR_4_RE.search(cleaned)
    if not match:
        raise AppError("invalid_academic_year", f"無效的學年格式：{value}，請使用例如 `2026` 或 `2026-2027`。")
    return match.group(1)


def extract_aspnet_form_state(soup: BeautifulSoup) -> dict[str, str]:
    """Extract ASP.NET WebForms hidden inputs and active select values."""
    form = soup.find("form")
    if form is None:
        return {}
    data: dict[str, str] = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if not name or inp.get("type") in {"submit", "button", "image", "reset"}:
            continue
        data[str(name)] = str(inp.get("value") or "")
    for sel in form.find_all("select"):
        name = sel.get("name")
        if not name:
            continue
        selected = sel.find("option", selected=True) or sel.find("option")
        if selected is not None:
            data[str(name)] = str(selected.get("value") or "")
    return data


def _parse_ddmmyyyy(text: str) -> str:
    match = DDMMYYYY_RE.search(text)
    if not match:
        return ""
    day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def parse_week_list(soup: BeautifulSoup) -> list[UrpWeekInfo]:
    """Parse teaching weeks from `#ContentPlaceHolder1_gvWeeks`."""
    gv = soup.select_one("#ContentPlaceHolder1_gvWeeks")
    if gv is None:
        return []
    weeks: list[UrpWeekInfo] = []
    for idx, row in enumerate(gv.find_all("tr"), start=1):
        link = row.find("a", href=True)
        if link is None:
            continue
        href = str(link["href"])
        pm = WEEK_POSTBACK_RE.search(href)
        if not pm:
            continue
        row_text = " ".join(row.get_text(" ", strip=True).split())
        week_match = re.search(r"第\s*(\d+)\s*[周週]", row_text)
        week_num = int(week_match.group(1)) if week_match else idx
        week_label = f"第{week_num}周"
        start_date = _parse_ddmmyyyy(row_text)
        weeks.append(
            UrpWeekInfo(
                week_number=week_num,
                week_label=week_label,
                start_date=start_date,
                event_target=pm.group(1),
            )
        )
    return weeks


def _hhmm_to_minutes(hhmm: str) -> int:
    h, m = hhmm.split(":", 1)
    return int(h) * 60 + int(m)


def _extract_cell_blocks(cell: Tag) -> list[list[str]]:
    """Extract `[course_name, instructor, location, ...]` line lists from leaf div blocks."""
    leaf_divs = [div for div in cell.find_all("div") if not div.find("div")]
    containers: list[Tag] = leaf_divs if leaf_divs else ([cell] if cell.get_text(strip=True) else [])
    blocks: list[list[str]] = []
    for container in containers:
        raw_text = container.get_text("\n", strip=True)
        lines = [
            " ".join(ln.split())
            for ln in raw_text.splitlines()
            if ln.strip() and not TIME_SLOT_RE.fullmatch(" ".join(ln.split()))
        ]
        if lines:
            blocks.append(lines)
    return blocks


def _safe_int(value: Any, default: int = 1) -> int:
    try:
        parsed = int(value)
        return max(1, parsed)
    except (TypeError, ValueError):
        return default


def parse_weekly_schedule_table(
    soup: BeautifulSoup,
    *,
    week_label: str = "",
) -> tuple[list[TimetableSession], list[dict[str, str]]]:
    """Parse one week's schedule grid (`#ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule`)."""
    table = soup.select_one("#ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule")
    if table is None:
        return [], []

    rows = table.find_all("tr")
    if len(rows) < 2:
        return [], []

    header_cells = rows[0].find_all(["th", "td"])
    day_cols: list[dict[str, Any]] = []
    holidays: list[dict[str, str]] = []
    for cell in header_cells[1:]:
        htext = " ".join(cell.get_text(" ", strip=True).split())
        iso_d = _parse_ddmmyyyy(htext)
        weekday = date.fromisoformat(iso_d).isoweekday() if iso_d else 0
        holiday_note = ""
        tail = WEEKDAY_TAIL_RE.search(htext)
        if tail and tail.group(1).strip():
            holiday_note = tail.group(1).strip()
            if iso_d:
                holidays.append({"date": iso_d, "label": holiday_note})
        day_cols.append({"date": iso_d, "weekday": weekday, "holiday_note": holiday_note})

    body_rows = rows[1:]
    time_slots: list[tuple[str, str] | None] = []
    for row in body_rows:
        cells = row.find_all(["th", "td"])
        slot_text = " ".join(cells[0].get_text(" ", strip=True).split()) if cells else ""
        tm = TIME_SLOT_RE.search(slot_text)
        if tm:
            start_hm = f"{int(tm.group(1).split(':')[0]):02d}:{tm.group(1).split(':')[1]}"
            end_hm = f"{int(tm.group(2).split(':')[0]):02d}:{tm.group(2).split(':')[1]}"
            time_slots.append((start_hm, end_hm))
        else:
            time_slots.append(None)

    num_days = len(day_cols)
    occupied: list[list[bool]] = [[False] * num_days for _ in range(len(body_rows))]
    sessions: list[TimetableSession] = []

    for r_idx, row in enumerate(body_rows):
        cells = row.find_all(["th", "td"])
        data_cells = cells[1:]
        col_cursor = 0
        for cell in data_cells:
            while col_cursor < num_days and occupied[r_idx][col_cursor]:
                col_cursor += 1
            if col_cursor >= num_days:
                break

            rowspan = _safe_int(cell.get("rowspan"), 1)
            colspan = _safe_int(cell.get("colspan"), 1)
            for dr in range(rowspan):
                for dc in range(colspan):
                    rr, cc = r_idx + dr, col_cursor + dc
                    if rr < len(body_rows) and cc < num_days:
                        occupied[rr][cc] = True

            blocks = _extract_cell_blocks(cell)
            day_info = day_cols[col_cursor]
            start_slot = time_slots[r_idx]
            end_row_idx = min(len(body_rows) - 1, r_idx + rowspan - 1)
            end_slot = time_slots[end_row_idx] or start_slot

            if blocks and day_info["date"] and start_slot and end_slot:
                for lines in blocks:
                    remaining = list(lines)
                    session_tag = ""
                    is_cancelled = False
                    if len(remaining) >= 2 and remaining[-1] in {"停課", "停课", "補課", "补课"}:
                        session_tag = remaining.pop()
                        is_cancelled = session_tag in {"停課", "停课"}
                    course_name = remaining[0]
                    instructor = remaining[1] if len(remaining) >= 2 else ""
                    location = " / ".join(remaining[2:]) if len(remaining) >= 3 else ""
                    sessions.append(
                        TimetableSession(
                            date=day_info["date"],
                            weekday=day_info["weekday"],
                            start_time=start_slot[0],
                            end_time=end_slot[1],
                            course_name=course_name,
                            instructor=instructor,
                            location=location,
                            week_label=week_label,
                            holiday_note=day_info["holiday_note"],
                            session_tag=session_tag,
                            is_cancelled=is_cancelled,
                        )
                    )

            col_cursor += colspan

    return sessions, holidays


def merge_adjacent_sessions(
    sessions: list[TimetableSession],
    *,
    max_gap_minutes: int = 0,
) -> list[TimetableSession]:
    """Deduplicate, sort chronologically, and optionally merge adjacent same-course slots."""
    seen: set[tuple[str, str, str, str, str, str, bool, str]] = set()
    unique: list[TimetableSession] = []
    for item in sorted(sessions, key=lambda s: (s.date, s.start_time, s.end_time, s.course_name, s.is_cancelled)):
        key = (
            item.date,
            item.start_time,
            item.end_time,
            item.course_name,
            item.instructor,
            item.location,
            item.is_cancelled,
            item.session_tag,
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)

    if max_gap_minutes <= 0:
        return unique

    merged: list[TimetableSession] = []
    for item in unique:
        if not merged:
            merged.append(item)
            continue
        prev = merged[-1]
        same_class = (
            prev.date == item.date
            and prev.course_name == item.course_name
            and prev.instructor == item.instructor
            and prev.location == item.location
            and prev.is_cancelled == item.is_cancelled
            and prev.session_tag == item.session_tag
        )
        if same_class:
            gap = _hhmm_to_minutes(item.start_time) - _hhmm_to_minutes(prev.end_time)
            if 0 <= gap <= max_gap_minutes:
                later_end = (
                    item.end_time
                    if _hhmm_to_minutes(item.end_time) >= _hhmm_to_minutes(prev.end_time)
                    else prev.end_time
                )
                merged[-1] = prev.model_copy(update={"end_time": later_end})
                continue
        merged.append(item)
    return merged


def detect_current_week_number(weeks: list[UrpWeekInfo], today: date | None = None) -> int:
    """Return the teaching week containing `today`, or the nearest upcoming/last week."""
    if not weeks:
        return 0
    ref = today or datetime.now(ZoneInfo(DEFAULT_TIMEZONE)).date()
    parsed: list[tuple[date, int]] = []
    for wk in weeks:
        try:
            start_d = date.fromisoformat(wk.start_date)
        except ValueError:
            continue
        parsed.append((start_d, wk.week_number))
        if start_d <= ref <= start_d + timedelta(days=6):
            return wk.week_number
    parsed.sort()
    for start_d, num in parsed:
        if start_d > ref:
            return num
    return parsed[-1][1] if parsed else weeks[0].week_number


def _rendered_schedule_first_date(soup: BeautifulSoup) -> str:
    table = soup.select_one("#ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule")
    if table is None:
        return ""
    rows = table.find_all("tr")
    if not rows:
        return ""
    cells = rows[0].find_all(["th", "td"])
    if len(cells) < 2:
        return ""
    return _parse_ddmmyyyy(" ".join(cells[1].get_text(" ", strip=True).split()))


class UrpTimetableClient(UrpBaseClient):
    """Read-only client for CityU Macau URP `OuterStudWeeklySchedule.aspx`."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        timeout: float = 20.0,
        rpm: int | None = None,
        transport: Any = None,
        tronclass: Any = None,
        rate_limiter: Any = None,
        circuit_breaker: Any = None,
    ) -> None:
        super().__init__(
            vault,
            timeout=timeout,
            rpm=rpm,
            transport=transport,
            tronclass=tronclass,
            rate_limiter=rate_limiter,
            circuit_breaker=circuit_breaker,
        )

    def _open_schedule_page(self, client: Any) -> tuple[BeautifulSoup, str]:
        resp = self._open_campus_app(client, ("課表", "课表", "teaching timetable", "timetable"))
        if (resp.url.host or "").lower() != URP_HOST or resp.status_code != 200:
            raise AppError(
                "urp_fetch_failed",
                f"無法開啟 URP 課表頁面（HTTP {resp.status_code}）。",
            )
        return BeautifulSoup(resp.text, "html.parser"), str(resp.url)

    def _postback(
        self,
        client: Any,
        page_url: str,
        soup: BeautifulSoup,
        *,
        event_target: str,
        event_argument: str = "",
        overrides: dict[str, str] | None = None,
    ) -> BeautifulSoup:
        self._ensure_allowed_host(page_url)
        data = extract_aspnet_form_state(soup)
        if overrides:
            data.update(overrides)
        data["__EVENTTARGET"] = event_target
        data["__EVENTARGUMENT"] = event_argument
        try:
            resp = self._request_post(client, page_url, data=data)
        except httpx.HTTPError as exc:
            raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
        if 300 <= resp.status_code < 400 and resp.headers.get("location"):
            resp = self._follow_urp_url(client, urljoin(page_url, resp.headers["location"]))
        if resp.status_code >= 400:
            raise AppError("urp_postback_failed", f"切換 URP 課表週次或學期失敗（HTTP {resp.status_code}）。")
        if self._looks_like_login_response(resp):
            raise AppError(
                "needs_browser_sso",
                "URP 教務會話已過期，無法切換課表學年、學期或週次。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 重新登入後重試。",
            )
        return BeautifulSoup(resp.text, "html.parser")

    def fetch_semester_timetable(
        self,
        *,
        academic_year: str = "",
        semester: str = "",
        week_number: int = 0,
        scope: str = "semester",
        start_date: str = "",
        end_date: str = "",
        merge_gap_minutes: int = 0,
        sessions_offset: int = 0,
        sessions_limit: int = 0,
    ) -> dict[str, Any]:
        """Fetch official URP schedule sessions for a single week or semester (without student PII)."""
        normalized_scope = (scope or "semester").strip().lower()
        if normalized_scope not in {"week", "semester"}:
            raise AppError("invalid_scope", "scope 僅支援 `week` 或 `semester`。")

        target_year = normalize_academic_year(academic_year)
        target_sem = normalize_semester_code(semester)
        try:
            range_start = date.fromisoformat(start_date.strip()) if start_date.strip() else None
            range_end = date.fromisoformat(end_date.strip()) if end_date.strip() else None
        except ValueError as exc:
            raise AppError("invalid_date", "日期篩選需使用 YYYY-MM-DD 格式。") from exc
        if range_start and range_end and range_end < range_start:
            raise AppError("invalid_date_range", "end_date 不可早於 start_date。")

        with self._session_client() as client:
            soup, page_url = self._open_schedule_page(client)

            cur_year_opt = soup.select_one("#ContentPlaceHolder1_ddlOpenSemeYear option[selected]")
            cur_sem_opt = soup.select_one("#ContentPlaceHolder1_ddlOpenSemeSter option[selected]")
            cur_year = str(cur_year_opt["value"]) if cur_year_opt else ""
            cur_sem = str(cur_sem_opt["value"]) if cur_sem_opt else ""

            if target_year and target_year != cur_year:
                soup = self._postback(
                    client,
                    page_url,
                    soup,
                    event_target="ctl00$ContentPlaceHolder1$ddlOpenSemeYear",
                    overrides={"ctl00$ContentPlaceHolder1$ddlOpenSemeYear": target_year},
                )
                cur_year = target_year
                cur_sem_opt = soup.select_one("#ContentPlaceHolder1_ddlOpenSemeSter option[selected]")
                cur_sem = str(cur_sem_opt["value"]) if cur_sem_opt else cur_sem

            if target_sem and target_sem != cur_sem:
                soup = self._postback(
                    client,
                    page_url,
                    soup,
                    event_target="ctl00$ContentPlaceHolder1$ddlOpenSemeSter",
                    overrides={"ctl00$ContentPlaceHolder1$ddlOpenSemeSter": target_sem},
                )
                cur_sem = target_sem

            weeks = parse_week_list(soup)
            if not weeks:
                raise AppError("urp_no_weeks", "未能從 URP 課表頁面解析出學期週次清單。")

            target_week = week_number
            if target_week <= 0 and normalized_scope == "week" and not (range_start or range_end):
                target_week = detect_current_week_number(weeks)

            selected_weeks = (
                [w for w in weeks if w.week_number == target_week]
                if target_week > 0
                else weeks
            )
            if target_week > 0 and not selected_weeks:
                raise AppError(
                    "invalid_week",
                    f"第 {target_week} 週不在目前學期的週次範圍內（共 {len(weeks)} 週）。",
                )
            if range_start or range_end:
                filtered_weeks: list[UrpWeekInfo] = []
                for week in selected_weeks:
                    try:
                        week_start = date.fromisoformat(week.start_date)
                    except ValueError:
                        continue
                    week_end = week_start + timedelta(days=6)
                    if range_start and week_end < range_start:
                        continue
                    if range_end and week_start > range_end:
                        continue
                    filtered_weeks.append(week)
                selected_weeks = filtered_weeks
                if not selected_weeks:
                    raise AppError(
                        "no_weeks_in_date_range",
                        "指定日期範圍內沒有可讀取的教學週次。",
                    )

            all_sessions: list[TimetableSession] = []
            holidays_map: dict[str, str] = {}
            for wk in selected_weeks:
                if _rendered_schedule_first_date(soup) != wk.start_date:
                    soup = self._postback(client, page_url, soup, event_target=wk.event_target)
                    rendered_date = _rendered_schedule_first_date(soup)
                    if rendered_date != wk.start_date:
                        raise AppError(
                            "urp_postback_failed",
                            "URP 週次切換後回傳的課表日期與預期不符，可能登入已過期或頁面格式變更。",
                            hint="請執行 `cityu-tronclass-mcp login-browser` 後重試。",
                        )
                wk_sessions, wk_holidays = parse_weekly_schedule_table(soup, week_label=wk.week_label)
                all_sessions.extend(wk_sessions)
                for h in wk_holidays:
                    holidays_map[h["date"]] = h["label"]

        if range_start or range_end:
            start_iso = range_start.isoformat() if range_start else ""
            end_iso = range_end.isoformat() if range_end else ""
            all_sessions = [
                session
                for session in all_sessions
                if (not start_iso or session.date >= start_iso)
                and (not end_iso or session.date <= end_iso)
            ]
            holidays_map = {
                day: label
                for day, label in holidays_map.items()
                if (not start_iso or day >= start_iso) and (not end_iso or day <= end_iso)
            }

        merged = merge_adjacent_sessions(all_sessions, max_gap_minutes=merge_gap_minutes)
        courses_map: dict[str, dict[str, Any]] = {}
        cancelled_count = 0
        for s in merged:
            if s.is_cancelled:
                cancelled_count += 1
                continue
            entry = courses_map.setdefault(
                s.course_name,
                {
                    "course_name": s.course_name,
                    "instructors": set(),
                    "locations": set(),
                    "session_count": 0,
                },
            )
            if s.instructor:
                entry["instructors"].add(s.instructor)
            if s.location:
                entry["locations"].add(s.location)
            entry["session_count"] += 1

        courses_summary = [
            {
                "course_name": v["course_name"],
                "instructors": sorted(v["instructors"]),
                "locations": sorted(v["locations"]),
                "session_count": v["session_count"],
            }
            for v in courses_map.values()
        ]
        courses_summary.sort(key=lambda item: item["course_name"])

        safe_offset = max(0, sessions_offset)
        total_sessions = len(merged)
        if sessions_limit > 0:
            sliced = merged[safe_offset : safe_offset + sessions_limit]
            has_more = (safe_offset + len(sliced)) < total_sessions
            next_offset = safe_offset + len(sliced) if has_more else None
        else:
            sliced = merged[safe_offset:] if safe_offset else merged
            has_more = False
            next_offset = None

        if target_week > 0:
            effective_scope = "week"
        elif range_start or range_end:
            effective_scope = "date_range" if normalized_scope == "week" else normalized_scope
        else:
            effective_scope = normalized_scope

        sem_label = "第一學期" if cur_sem == "10:10" else ("第二學期" if cur_sem == "10:20" else cur_sem)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}/ClassManagement/Pages/OuterStudWeeklySchedule.aspx",
            "fetched_at": datetime.now(UTC).isoformat(),
            "academic_year": cur_year,
            "semester_code": cur_sem,
            "semester_label": sem_label,
            "scope": effective_scope,
            "selected_week_number": target_week if target_week > 0 else None,
            "date_range": {
                "start_date": range_start.isoformat() if range_start else None,
                "end_date": range_end.isoformat() if range_end else None,
            },
            "weeks_scanned": len(selected_weeks),
            "total_weeks_in_semester": len(weeks),
            "session_count": total_sessions,
            "returned_sessions": len(sliced),
            "sessions_offset": safe_offset,
            "has_more_sessions": has_more,
            "next_sessions_offset": next_offset,
            "cancelled_count": cancelled_count,
            "courses_summary": courses_summary,
            "holidays": [{"date": d, "label": lbl} for d, lbl in sorted(holidays_map.items())],
            "sessions": [s.model_dump() for s in sliced],
        }
