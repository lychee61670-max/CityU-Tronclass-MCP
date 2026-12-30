"""CityU Macau URP (OuterStudWeeklySchedule.aspx) timetable parser and client."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel

from .config import DEFAULT_TIMEZONE, URP_HOST
from .errors import AppError
from .http_client import is_login_redirect_url
from .urp_base import UrpBaseClient, resolve_urp_target
from .vault import SessionVault

WEEK_POSTBACK_RE = re.compile(r"__doPostBack\(\s*'([^']+)'\s*,\s*'([^']*)'\s*\)")
WEEK_NUMBER_RE = re.compile(r"(?:第\s*(\d+)\s*[周週]|Week\s*(\d+))", re.IGNORECASE)
DDMMYYYY_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
TIME_SLOT_RE = re.compile(r"(\d{1,2}:\d{2})\s*[-–~]\s*(\d{1,2}:\d{2})")
YEAR_4_RE = re.compile(r"(20\d{2})")
WEEKDAY_TAIL_RE = re.compile(
    r"(?:星期[日一二三四五六天]|"
    r"(?<![A-Za-z])(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    r"Mon|Tue(?:s)?|Wed(?:s)?|Thu(?:r(?:s)?)?|Fri|Sat|Sun)(?![A-Za-z])\.?)"
    r"\s*[,，、:：;；]?\s*(.*)",
    re.IGNORECASE,
)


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
    """Normalize human semester labels to URP dropdown values (`10:10` / `10:20` / `10:30`)."""
    cleaned = value.strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered in {"1", "10", "10:10", "first", "sem1", "term1", "第一學期", "第一学期"}:
        return "10:10"
    if lowered in {"2", "20", "10:20", "second", "sem2", "term2", "第二學期", "第二学期"}:
        return "10:20"
    if lowered in {
        "3",
        "30",
        "10:30",
        "third",
        "sem3",
        "term3",
        "summer",
        "summer term",
        "summer semester",
        "第三學期",
        "第三学期",
        "暑期",
        "暑期學期",
        "暑期学期",
        "夏季學期",
        "夏季学期",
    }:
        return "10:30"
    raise AppError(
        "invalid_semester",
        f"無法識別的學期代碼：{value}",
        hint="請使用 `1` / `10:10`（第一學期）、`2` / `10:20`（第二學期）或 `3` / `10:30`（第三學期／暑期）。",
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


def option_value(option: Any) -> str:
    """Return an `<option>`'s submitted value, falling back to its text when value= is absent."""
    if option is None:
        return ""
    if option.has_attr("value"):
        return str(option.get("value") or "").strip()
    return " ".join(option.get_text(" ", strip=True).split())


def _option_disabled(option: Tag) -> bool:
    """Return True when an `<option>` or its ancestor `<optgroup>` is disabled."""
    if option.has_attr("disabled"):
        return True
    optgroup = option.find_parent("optgroup")
    return optgroup is not None and optgroup.has_attr("disabled")


def extract_aspnet_form_state(soup: BeautifulSoup) -> dict[str, str]:
    """Extract ASP.NET WebForms hidden inputs and active select values."""
    form = soup.find("form")
    if form is None:
        return {}
    data: dict[str, str] = {}
    for inp in form.find_all("input"):
        name = inp.get("name")
        if not name or inp.has_attr("disabled"):
            continue
        input_type = str(inp.get("type") or "text").strip().lower()
        if input_type in {"file", "submit", "button", "image", "reset"}:
            continue
        if input_type in {"checkbox", "radio"}:
            if not inp.has_attr("checked"):
                continue
            raw_value = inp.get("value")
            data[str(name)] = "on" if raw_value is None else str(raw_value)
            continue
        data[str(name)] = str(inp.get("value") or "")
    for sel in form.find_all("select"):
        name = sel.get("name")
        if not name or sel.has_attr("disabled"):
            continue
        options = [opt for opt in sel.find_all("option") if not _option_disabled(opt)]
        selected = next((opt for opt in options if opt.has_attr("selected")), None)
        if selected is None:
            selected = options[0] if options else None
        if selected is not None:
            data[str(name)] = option_value(selected)
    for textarea in form.find_all("textarea"):
        name = textarea.get("name")
        if not name or textarea.has_attr("disabled"):
            continue
        data[str(name)] = textarea.get_text()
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


_HOLIDAY_NOTE_SEPARATORS = " ,，、:：;；"


def _clean_holiday_note(tail_text: str) -> str:
    """Remove DD/MM/YYYY date text from a weekday tail and normalize its separators."""
    without_dates = DDMMYYYY_RE.sub(" ", tail_text)
    note = " ".join(without_dates.split())
    note = re.sub(r"\s+([,，、:：;；])", r"\1", note)
    note = re.sub(r"([,，、:：;；])(?:\s*[,，、:：;；])+", r"\1", note)
    return note.strip(_HOLIDAY_NOTE_SEPARATORS)


def parse_week_list(soup: BeautifulSoup) -> list[UrpWeekInfo]:
    """Parse teaching weeks from `#ContentPlaceHolder1_gvWeeks`."""
    gv = soup.select_one("#ContentPlaceHolder1_gvWeeks")
    if gv is None:
        return []
    weeks: list[UrpWeekInfo] = []
    for row in gv.find_all("tr"):
        link = row.find("a", href=True)
        if link is None:
            continue
        href = str(link["href"])
        pm = WEEK_POSTBACK_RE.search(href)
        if not pm:
            continue
        row_text = " ".join(row.get_text(" ", strip=True).split())
        week_match = WEEK_NUMBER_RE.search(row_text)
        week_num = (
            int(week_match.group(1) or week_match.group(2)) if week_match else len(weeks) + 1
        )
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


def _time_sort_key(hhmm: str) -> int:
    try:
        return _hhmm_to_minutes(hhmm)
    except (ValueError, AttributeError):
        return 10**6


def _normalize_hhmm(hhmm: str) -> str:
    hour, minute = hhmm.split(":", 1)
    return f"{int(hour):02d}:{minute}"


def _time_range_from_text(text: str) -> tuple[str, str] | None:
    match = TIME_SLOT_RE.search(text or "")
    if match is None:
        return None
    try:
        return _normalize_hhmm(match.group(1)), _normalize_hhmm(match.group(2))
    except ValueError:
        return None


def _ancestor_direct_text(ancestor: Tag) -> str:
    parts: list[str] = []
    for child in ancestor.children:
        name = getattr(child, "name", None)
        if name == "div":
            continue
        if name is None:
            parts.append(str(child))
        else:
            parts.append(child.get_text(" ", strip=True))
    return " ".join(parts)


def _extract_cell_blocks(cell: Tag) -> list[tuple[list[str], tuple[str, str] | None]]:
    """Extract course blocks and their own time ranges from leaf div blocks."""
    leaf_divs = [div for div in cell.find_all("div") if not div.find("div")]
    containers: list[Tag] = leaf_divs if leaf_divs else ([cell] if cell.get_text(strip=True) else [])
    blocks: list[tuple[list[str], tuple[str, str] | None]] = []
    for container in containers:
        raw_text = container.get_text("\n", strip=True)
        block_time: tuple[str, str] | None = None
        lines: list[str] = []
        for raw_line in raw_text.splitlines():
            line = " ".join(raw_line.split())
            if not line:
                continue
            if TIME_SLOT_RE.fullmatch(line):
                if block_time is None:
                    block_time = _time_range_from_text(line)
                continue
            if block_time is None and TIME_SLOT_RE.search(line):
                block_time = _time_range_from_text(line)
            lines.append(line)
        if block_time is None and container is not cell:
            for ancestor in container.parents:
                if ancestor is cell:
                    break
                if getattr(ancestor, "name", None) is None:
                    continue
                block_time = _time_range_from_text(_ancestor_direct_text(ancestor))
                if block_time is not None:
                    break
        if lines:
            blocks.append((lines, block_time))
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
    covered_dates: set[str] | None = None,
) -> tuple[list[TimetableSession], list[dict[str, str]]]:
    """Parse one week's grid, optionally recording the dates with readable columns."""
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
        if tail:
            holiday_note = _clean_holiday_note(tail.group(1))
            if holiday_note and iso_d:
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
    # A query can straddle a term boundary or a partially rendered grid. Never
    # turn an absent column or a dropped class into a day of apparent free time.
    incomplete: set[int] = set()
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
            for dr in range(min(rowspan, len(body_rows) - r_idx)):
                for dc in range(min(colspan, num_days - col_cursor)):
                    rr, cc = r_idx + dr, col_cursor + dc
                    occupied[rr][cc] = True

            blocks = _extract_cell_blocks(cell)
            day_info = day_cols[col_cursor]
            start_slot = time_slots[r_idx]
            end_row_idx = min(len(body_rows) - 1, r_idx + rowspan - 1)
            end_slot = time_slots[end_row_idx] or start_slot

            if blocks and (
                colspan != 1
                or r_idx + rowspan > len(body_rows)
                or (not time_slots[end_row_idx] and any(not block_time for _, block_time in blocks))
            ):
                incomplete.update(range(col_cursor, min(col_cursor + colspan, num_days)))

            if blocks and day_info["date"]:
                for lines, block_time in blocks:
                    if block_time is not None:
                        block_start, block_end = block_time
                    elif start_slot and end_slot:
                        block_start, block_end = start_slot[0], end_slot[1]
                    else:
                        incomplete.add(col_cursor)
                        continue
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
                            start_time=block_start,
                            end_time=block_end,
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

    if covered_dates is not None and any(time_slots):
        headers = [column["date"] for column in day_cols]
        for index, column in enumerate(day_cols):
            if (
                column["date"]
                and headers.count(column["date"]) == 1
                and index not in incomplete
                and all(row[index] for row in occupied)
            ):
                covered_dates.add(column["date"])
    return sessions, holidays


def merge_adjacent_sessions(
    sessions: list[TimetableSession],
    *,
    max_gap_minutes: int = 0,
) -> list[TimetableSession]:
    """Deduplicate, sort chronologically, and optionally merge adjacent same-course slots."""
    seen: set[tuple[str, str, str, str, str, str, bool, str]] = set()
    unique: list[TimetableSession] = []
    for item in sessions:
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

    def _sort_key(session: TimetableSession) -> tuple[Any, ...]:
        return (
            session.date,
            _time_sort_key(session.start_time),
            _time_sort_key(session.end_time),
            session.course_name,
            session.instructor,
            session.location,
            session.is_cancelled,
            session.session_tag,
        )

    if max_gap_minutes <= 0:
        return sorted(unique, key=_sort_key)

    groups: dict[tuple[Any, ...], list[TimetableSession]] = {}
    for item in unique:
        group_key = (
            item.date,
            item.course_name,
            item.instructor,
            item.location,
            item.is_cancelled,
            item.session_tag,
        )
        groups.setdefault(group_key, []).append(item)

    merged_all: list[TimetableSession] = []
    for group_items in groups.values():
        ordered = sorted(group_items, key=_sort_key)
        current = ordered[0]
        for item in ordered[1:]:
            current_start_key = _time_sort_key(current.start_time)
            current_end_key = _time_sort_key(current.end_time)
            item_start_key = _time_sort_key(item.start_time)
            item_end_key = _time_sort_key(item.end_time)
            gap = item_start_key - current_end_key
            if (
                max(current_start_key, current_end_key, item_start_key, item_end_key) < 10**6
                and gap <= max_gap_minutes
            ):
                later_end = item.end_time if item_end_key >= current_end_key else current.end_time
                current = current.model_copy(update={"end_time": later_end})
            else:
                merged_all.append(current)
                current = item
        merged_all.append(current)
    return sorted(merged_all, key=_sort_key)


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


def _find_schedule_select(soup: BeautifulSoup, element_id: str, token: str) -> Tag | None:
    select = soup.find(id=element_id)
    if select is not None:
        return select
    token_lower = token.lower()
    for candidate in soup.find_all("select"):
        hay = f"{candidate.get('id') or ''} {candidate.get('name') or ''}".lower()
        if token_lower in hay:
            return candidate
    return None


def _schedule_field_name(select: Tag | None, fallback: str) -> str:
    """Use the current ASP.NET control name (also used as `__EVENTTARGET`) when available."""
    if select is not None:
        name = str(select.get("name") or "").strip()
        if name:
            return name
    return fallback


def _selected_option_of(select: Tag | None) -> Tag | None:
    if select is None:
        return None
    options = [opt for opt in select.find_all("option") if not _option_disabled(opt)]
    for option in options:
        if option.has_attr("selected"):
            return option
    return options[0] if options else None


def _safe_year_key(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    try:
        return normalize_academic_year(cleaned)
    except AppError:
        return cleaned


def _safe_semester_key(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    try:
        return normalize_semester_code(cleaned)
    except AppError:
        return cleaned


def _match_option_value(
    options: list[Tag],
    target_key: str,
    *,
    exact_value: str = "",
    key_fn: Any = _safe_year_key,
) -> str:
    enabled_options = [opt for opt in options if not _option_disabled(opt)]
    if exact_value:
        for opt in enabled_options:
            value = option_value(opt)
            if value == exact_value:
                return value
    for opt in enabled_options:
        value = option_value(opt)
        if key_fn(value) == target_key:
            return value
    return ""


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
        if 300 <= resp.status_code < 400:
            location = resp.headers.get("location", "").strip()
            if not location:
                raise AppError(
                    "needs_browser_sso",
                    "URP 教務會話已過期，切換課表時收到登入重新導向。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新登入後重試。",
                )
            next_url = resolve_urp_target(page_url, location)
            if is_login_redirect_url(next_url):
                raise AppError(
                    "needs_browser_sso",
                    "URP 教務會話已過期，切換課表時被重導向至登入頁面。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新登入後重試。",
                )
            resp = self._follow_urp_url(client, next_url)
        if resp.status_code in (401, 403):
            raise AppError(
                "needs_browser_sso",
                "URP 教務會話已過期或無權存取課表。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 重新登入後重試。",
            )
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

            year_select = _find_schedule_select(
                soup, "ContentPlaceHolder1_ddlOpenSemeYear", "ddlopensemeyear"
            )
            sem_select = _find_schedule_select(
                soup, "ContentPlaceHolder1_ddlOpenSemeSter", "ddlopensemester"
            )
            cur_year_raw = option_value(_selected_option_of(year_select))
            cur_year_key = _safe_year_key(cur_year_raw)
            cur_sem_raw = option_value(_selected_option_of(sem_select))
            cur_sem_key = _safe_semester_key(cur_sem_raw)
            year_field_name = _schedule_field_name(
                year_select, "ctl00$ContentPlaceHolder1$ddlOpenSemeYear"
            )
            sem_field_name = _schedule_field_name(
                sem_select, "ctl00$ContentPlaceHolder1$ddlOpenSemeSter"
            )

            if target_year and target_year != cur_year_key:
                year_options = year_select.find_all("option") if year_select is not None else []
                matched_year = _match_option_value(
                    year_options,
                    target_year,
                    exact_value=target_year,
                    key_fn=_safe_year_key,
                )
                if not matched_year:
                    raise AppError(
                        "semester_not_available",
                        f"URP 課表目前不提供學年 `{academic_year}`。",
                        hint="請確認可查詢的學年後再試。",
                    )
                soup = self._postback(
                    client,
                    page_url,
                    soup,
                    event_target=year_field_name,
                    overrides={year_field_name: matched_year},
                )
                year_select = _find_schedule_select(
                    soup, "ContentPlaceHolder1_ddlOpenSemeYear", "ddlopensemeyear"
                )
                sem_select = _find_schedule_select(
                    soup, "ContentPlaceHolder1_ddlOpenSemeSter", "ddlopensemester"
                )
                year_field_name = _schedule_field_name(year_select, year_field_name)
                sem_field_name = _schedule_field_name(sem_select, sem_field_name)
                cur_year_raw = option_value(_selected_option_of(year_select))
                cur_year_key = _safe_year_key(cur_year_raw)
                if cur_year_key != target_year:
                    raise AppError(
                        "semester_not_available",
                        f"URP 課表未能切換至指定學年 `{academic_year}`。",
                        hint="請確認該學年是否已開放查詢後再試。",
                    )
                cur_sem_raw = option_value(_selected_option_of(sem_select))
                cur_sem_key = _safe_semester_key(cur_sem_raw)

            if target_sem and target_sem != cur_sem_key:
                sem_options = sem_select.find_all("option") if sem_select is not None else []
                matched_sem = _match_option_value(
                    sem_options,
                    target_sem,
                    exact_value=target_sem,
                    key_fn=_safe_semester_key,
                )
                if not matched_sem:
                    raise AppError(
                        "semester_not_available",
                        f"URP 課表目前不提供學期 `{semester}`。",
                        hint="請確認可查詢的學期後再試。",
                    )
                soup = self._postback(
                    client,
                    page_url,
                    soup,
                    event_target=sem_field_name,
                    overrides={sem_field_name: matched_sem},
                )
                sem_select = _find_schedule_select(
                    soup, "ContentPlaceHolder1_ddlOpenSemeSter", "ddlopensemester"
                )
                sem_field_name = _schedule_field_name(sem_select, sem_field_name)
                cur_sem_raw = option_value(_selected_option_of(sem_select))
                cur_sem_key = _safe_semester_key(cur_sem_raw)
                if cur_sem_key != target_sem:
                    raise AppError(
                        "semester_not_available",
                        f"URP 課表未能切換至指定學期 `{semester}`。",
                        hint="請確認該學期是否已開放查詢後再試。",
                    )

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
            # parse_week_list emits an ISO date or "" for an unparseable date.
            # An undated candidate cannot safely be excluded by the range filter.
            for wk in selected_weeks:
                if not wk.start_date:
                    raise AppError(
                        "urp_parse_error",
                        f"URP 週次清單第 {wk.week_number} 週缺少開始日期，無法確認課表對應週次。",
                        hint="頁面格式可能已變更或登入已過期，請執行 `cityu-tronclass-mcp login-browser` 後重試。",
                    )
            if range_start or range_end:
                filtered_weeks: list[UrpWeekInfo] = []
                for week in selected_weeks:
                    week_start = date.fromisoformat(week.start_date)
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
            covered_dates: set[str] = set()
            for wk in selected_weeks:
                if _rendered_schedule_first_date(soup) != wk.start_date:
                    soup = self._postback(client, page_url, soup, event_target=wk.event_target)
                    rendered_date = _rendered_schedule_first_date(soup)
                    if not rendered_date:
                        raise AppError(
                            "urp_postback_failed",
                            "URP 週次切換後回傳頁面缺少課表或可辨識的課表日期，可能登入已過期或頁面格式變更。",
                            hint="請執行 `cityu-tronclass-mcp login-browser` 後重試。",
                        )
                    if rendered_date != wk.start_date:
                        raise AppError(
                            "urp_postback_failed",
                            "URP 週次切換後回傳的課表日期與預期不符，可能登入已過期或頁面格式變更。",
                            hint="請執行 `cityu-tronclass-mcp login-browser` 後重試。",
                        )
                wk_sessions, wk_holidays = parse_weekly_schedule_table(
                    soup, week_label=wk.week_label, covered_dates=covered_dates
                )
                all_sessions.extend(wk_sessions)
                for h in wk_holidays:
                    holidays_map[h["date"]] = h["label"]

            final_year_opt = _selected_option_of(
                _find_schedule_select(
                    soup, "ContentPlaceHolder1_ddlOpenSemeYear", "ddlopensemeyear"
                )
            )
            final_sem_opt = _selected_option_of(
                _find_schedule_select(
                    soup, "ContentPlaceHolder1_ddlOpenSemeSter", "ddlopensemester"
                )
            )
            final_year_raw = option_value(final_year_opt) or cur_year_raw
            final_sem_raw = option_value(final_sem_opt) or cur_sem_raw
            final_year_key = _safe_year_key(final_year_raw)
            final_sem_key = _safe_semester_key(final_sem_raw)
            if target_year and final_year_key != target_year:
                raise AppError(
                    "semester_not_available",
                    f"URP 課表未能切換至指定學年 `{academic_year}`。",
                    hint="請確認該學年是否已開放查詢後再試。",
                )
            if target_sem and final_sem_key != target_sem:
                raise AppError(
                    "semester_not_available",
                    f"URP 課表未能切換至指定學期 `{semester}`。",
                    hint="請確認該學期是否已開放查詢後再試。",
                )
            cur_year = final_year_key or final_year_raw
            cur_sem = final_sem_key or final_sem_raw
            if cur_sem == "10:10":
                sem_label = "第一學期"
            elif cur_sem == "10:20":
                sem_label = "第二學期"
            elif cur_sem == "10:30":
                sem_label = "第三學期"
            else:
                sem_label = (
                    " ".join(final_sem_opt.get_text(" ", strip=True).split())
                    if final_sem_opt is not None
                    else cur_sem
                )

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
            covered_dates = {
                day for day in covered_dates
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

        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}/ClassManagement/Pages/OuterStudWeeklySchedule.aspx",
            "fetched_at": datetime.now(UTC).isoformat(),
            "academic_year": cur_year,
            "semester_code": cur_sem,
            "semester_label": sem_label,
            "scope": effective_scope,
            "selected_week_number": target_week if target_week > 0 else None,
            "week_start_date": selected_weeks[0].start_date if target_week > 0 else None,
            "date_range": {
                "start_date": range_start.isoformat() if range_start else None,
                "end_date": range_end.isoformat() if range_end else None,
            },
            "weeks_scanned": len(selected_weeks),
            "covered_dates": sorted(covered_dates),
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
