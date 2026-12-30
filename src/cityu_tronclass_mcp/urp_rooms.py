"""URP seminar room availability parsing and booking form helpers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from .config import DEFAULT_TIMEZONE
from .errors import AppError
from .privacy import (
    STUDENT_UID_TOKEN_RE,
    html_to_plain_text,
    scrub_sensitive_fields,
    strip_hidden_html,
)
from .urp_base import _strip_js_comments, extract_js_json_value, looks_like_login_html


@dataclass(frozen=True)
class RoomCampus:
    key: str
    category: str
    level_id: str
    template_id: str
    label: str
    room_id_prefix: str
    aliases: frozenset[str]


ROOM_CAMPUSES: dict[str, RoomCampus] = {
    "taipa": RoomCampus(
        key="taipa",
        category="01",
        level_id="TL",
        template_id="4145",
        label="氹仔校區圖書館研討室",
        room_id_prefix="HLG",
        aliases=frozenset(
            {
                "taipa",
                "taipa_main",
                "taipa_main_campus",
                "氹仔",
                "氹仔校區",
                "氹仔校区",
                "主校區",
                "主校区",
                "tl",
                "01",
            }
        ),
    ),
    "golden_dragon": RoomCampus(
        key="golden_dragon",
        category="05",
        level_id="GD20",
        template_id="4089",
        label="金龍校區圖書館研討室",
        room_id_prefix="GDCF",
        aliases=frozenset(
            {
                "golden_dragon",
                "goldendragon",
                "golden dragon",
                "金龍",
                "金龙",
                "金龍校區",
                "金龙校区",
                "gd20",
                "gd",
                "05",
            }
        ),
    ),
}

WEEKDAY_LABELS = {
    1: "星期一",
    2: "星期二",
    3: "星期三",
    4: "星期四",
    5: "星期五",
    6: "星期六",
    7: "星期日",
}

PURPOSE_MAP = {
    "自習": "自習",
    "自习": "自習",
    "study": "自習",
    "self_study": "自習",
    "self-study": "自習",
    "會議": "會議",
    "会议": "會議",
    "meeting": "會議",
    "其他": "其他",
    "其它": "其他",
    "other": "其他",
}

ROOM_CODE_RE = re.compile(r"^([A-Za-z]{1,5}\d{3,5}[A-Za-z]?)\s*(.*)$")
COMPACT_TIME_RANGE_RE = re.compile(r"(?<!\d)(\d{3,4})\s*[-–~]\s*(\d{3,4})(?!\d)")
BOOKING_TIME_STEP_MINUTES = 10

BOOKING_NEUTRAL_TEXT_STRINGS = frozenset(
    {
        "0",
        "0000",
        "false",
        "none",
        "null",
        "ok",
        "okay",
        "succeed",
        "succeeded",
        "success",
        "successful",
        "successfully",
        "no error",
        "no errors",
        "no_error",
        "no_errors",
        "no-error",
        "no-errors",
        "error-free",
        "error free",
    }
)

BOOKING_ERROR_TEXT_KEYS = frozenset(
    {
        "message",
        "messages",
        "msg",
        "msgs",
        "title",
        "titles",
        "error",
        "errors",
        "errmsg",
        "errmsgs",
        "errormsg",
        "errormsgs",
        "errormessage",
        "errormessages",
        "errordetail",
        "errordetails",
        "errorinfo",
        "errorinfos",
        "errortext",
        "errortexts",
    }
)

BOOKING_EXPLICIT_ERROR_KEYS = frozenset(
    {
        "error",
        "errors",
        "errmsg",
        "errmsgs",
        "errormsg",
        "errormsgs",
        "errormessage",
        "errormessages",
        "errordetail",
        "errordetails",
        "errorinfo",
        "errorinfos",
        "errortext",
        "errortexts",
    }
)


def normalize_booking_key(key: Any) -> str:
    """Normalize response flag/error key aliases (case, `_`, `-`, spaces)."""
    if not isinstance(key, str):
        return ""
    return re.sub(r"[^a-z0-9]+", "", key.casefold())


def is_booking_neutral_text(value: Any) -> bool:
    """Return True for empty or neutral/success wording (case/space normalized)."""
    if not isinstance(value, str):
        return False
    normalized = " ".join(value.strip().casefold().split())
    if not normalized:
        return True
    return normalized.rstrip(".!。！") in BOOKING_NEUTRAL_TEXT_STRINGS


def ceil_to_booking_step(
    minutes: int,
    *,
    step: int = BOOKING_TIME_STEP_MINUTES,
) -> int:
    return ((minutes + step - 1) // step) * step


def align_interval_to_booking_grid(
    start: int,
    end: int,
    *,
    step: int = BOOKING_TIME_STEP_MINUTES,
) -> tuple[int, int] | None:
    """Round an interval inward to the booking grid (ceil start, floor end)."""
    aligned_start = ceil_to_booking_step(start, step=step)
    aligned_end = (end // step) * step
    if aligned_end <= aligned_start:
        return None
    return aligned_start, aligned_end


def align_intervals_to_booking_grid(
    intervals: list[tuple[int, int]],
    *,
    step: int = BOOKING_TIME_STEP_MINUTES,
) -> list[tuple[int, int]]:
    aligned_intervals: list[tuple[int, int]] = []
    for start, end in intervals:
        aligned = align_interval_to_booking_grid(start, end, step=step)
        if aligned is not None:
            aligned_intervals.append(aligned)
    return aligned_intervals


def current_bookable_cutoff(
    moment: datetime,
    *,
    step: int = BOOKING_TIME_STEP_MINUTES,
) -> int:
    """First grid-aligned minute at/after `moment`, rounding seconds/microseconds up."""
    total_microseconds = (
        (moment.hour * 3600 + moment.minute * 60 + moment.second) * 1_000_000
        + moment.microsecond
    )
    step_microseconds = step * 60 * 1_000_000
    units = (total_microseconds + step_microseconds - 1) // step_microseconds
    return min(1440, units * step)


def macau_now() -> datetime:
    return datetime.now(ZoneInfo(DEFAULT_TIMEZONE))


def macau_today() -> date:
    return macau_now().date()


def resolve_room_campus(value: str) -> RoomCampus:
    cleaned = " ".join(str(value or "").strip().lower().split())
    if not cleaned:
        raise AppError(
            "invalid_campus",
            "請指定研討室校區。",
            hint="支援 `taipa`（氹仔校區）或 `golden_dragon`（金龍校區）。",
        )
    compact = cleaned.replace(" ", "_")
    for campus in ROOM_CAMPUSES.values():
        if cleaned in campus.aliases or compact in campus.aliases:
            return campus
    if "氹仔" in cleaned or "taipa" in cleaned:
        return ROOM_CAMPUSES["taipa"]
    if "金龍" in cleaned or "金龙" in cleaned or "golden" in cleaned:
        return ROOM_CAMPUSES["golden_dragon"]
    raise AppError(
        "invalid_campus",
        f"無法識別的校區：{value}",
        hint="支援 `taipa`（氹仔校區）或 `golden_dragon`（金龍校區）。",
    )


def parse_booking_date(value: str) -> date:
    cleaned = str(value or "").strip()
    if not cleaned:
        raise AppError("invalid_date", "請提供日期。", hint="請使用 YYYY-MM-DD，例如 2026-12-18。")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise AppError(
        "invalid_date",
        f"無法識別日期：{value}",
        hint="請使用 YYYY-MM-DD，例如 2026-12-18。",
    )


def parse_time_to_minutes(value: str) -> int:
    cleaned = str(value or "").strip()
    if not cleaned.isascii():
        raise AppError(
            "invalid_time",
            f"無法識別時間：{value}",
            hint="請使用 24 小時制 HH:MM，例如 09:30。",
        )
    match = re.fullmatch(r"(\d{1,2}):(\d{1,2})", cleaned)
    if not match:
        raise AppError(
            "invalid_time",
            f"無法識別時間：{value}",
            hint="請使用 24 小時制 HH:MM，例如 09:30。",
        )
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour == 24 and minute == 0:
        return 1440
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise AppError("invalid_time", f"時間超出範圍：{value}")
    return hour * 60 + minute


def format_minutes(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def normalize_purpose(value: str) -> str:
    cleaned = str(value or "").strip()
    mapped = PURPOSE_MAP.get(cleaned.lower()) or PURPOSE_MAP.get(cleaned)
    if not mapped:
        raise AppError(
            "invalid_purpose",
            f"無法識別用途：{value}",
            hint="用途可選：`自習`、`會議` 或 `其他`。",
        )
    return mapped


def _extract_js_json(text: str, variable: str) -> Any:
    return extract_js_json_value(text, rf"\$scope\.{re.escape(variable)}\s*=\s*")


def _extract_named_js_json(text: str, variable: str) -> Any:
    return extract_js_json_value(text, rf"(?:const|var|let)\s+{re.escape(variable)}\s*=\s*")


def _eval_small_int_expr(expr: str) -> int:
    cleaned = re.sub(r"\s+", "", expr)
    if not re.fullmatch(r"[+-]?\d+(?:[+-]\d+)*", cleaned):
        raise ValueError(expr)
    return sum(int(part) for part in re.findall(r"[+-]?\d+", cleaned))


def _parse_js_date(text: str, variable: str) -> date | None:
    match = re.search(
        rf"\$scope\.{re.escape(variable)}\s*=\s*new\s+Date\(\s*(\d+)\s*,\s*([^,]+?)\s*,\s*(\d+)\s*\)",
        text,
    )
    if not match:
        return None
    try:
        year = int(match.group(1))
        month_zero_based = _eval_small_int_expr(match.group(2))
        day = int(match.group(3))
        return date(year, month_zero_based + 1, day)
    except (ValueError, TypeError):
        return None


def _parse_clock_part(part: Any) -> int | None:
    if not isinstance(part, dict):
        return None
    try:
        hour = int(part.get("Hour"))
        minute = int(part.get("Minute"))
    except (TypeError, ValueError):
        return None
    if hour == 24 and minute == 0:
        return 1440
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    cleaned = sorted((start, end) for start, end in intervals if end > start)
    if not cleaned:
        return []
    merged = [cleaned[0]]
    for start, end in cleaned[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def subtract_intervals(
    base_intervals: list[tuple[int, int]],
    blocked_intervals: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    blocked = merge_intervals(blocked_intervals)
    result: list[tuple[int, int]] = []
    for start, end in merge_intervals(base_intervals):
        cursor = start
        for block_start, block_end in blocked:
            if block_end <= cursor:
                continue
            if block_start >= end:
                break
            if block_start > cursor:
                result.append((cursor, min(block_start, end)))
            cursor = max(cursor, block_end)
            if cursor >= end:
                break
        if cursor < end:
            result.append((cursor, end))
    return merge_intervals(result)


@dataclass(frozen=True)
class RoomBookingConfig:
    campus: RoomCampus
    floor_name: str
    open_windows_by_weekday: dict[int, tuple[tuple[int, int], ...]]
    booking_start: date
    date_limit_days: int
    min_duration_minutes: int
    max_duration_minutes: int
    rent_once_room_ids: tuple[str, ...]

    @property
    def booking_end(self) -> date:
        return self.booking_start + timedelta(days=self.date_limit_days)

    def is_in_booking_window(self, day: date) -> bool:
        return self.booking_start <= day <= self.booking_end

    def open_windows_for(self, day: date) -> list[tuple[int, int]]:
        return list(self.open_windows_by_weekday.get(day.isoweekday(), ()))


def parse_room_booking_config(html: str, campus: RoomCampus) -> RoomBookingConfig:
    """Parse server-rendered AngularJS config from `customizedroomrental`."""
    open_times = _extract_js_json(html, "openTimes")
    if not isinstance(open_times, list) or not open_times:
        raise AppError("urp_parse_error", "未能解析研討室開放時段設定。")

    windows: dict[int, list[tuple[int, int]]] = {}
    for entry in open_times:
        if not isinstance(entry, dict):
            continue
        start = _parse_clock_part(entry.get("StartTime"))
        end = _parse_clock_part(entry.get("EndTime"))
        if start is None or end is None or end <= start:
            continue
        raw_days = entry.get("DayOfWeeks")
        if not isinstance(raw_days, list):
            continue
        for day_raw in raw_days:
            try:
                weekday = int(day_raw)
            except (TypeError, ValueError):
                continue
            if weekday == 0:
                weekday = 7
            if 1 <= weekday <= 7:
                windows.setdefault(weekday, []).append((start, end))
    if not windows:
        raise AppError("urp_parse_error", "研討室開放時段設定為空或格式異常。")

    open_windows_by_weekday = {
        weekday: tuple(merge_intervals(intervals))
        for weekday, intervals in windows.items()
    }

    floors = _extract_named_js_json(html, "floors")
    floor_name = campus.label
    if isinstance(floors, list) and floors:
        matching_floor = next(
            (item for item in floors if isinstance(item, dict) and str(item.get("Id") or "") == campus.level_id),
            None,
        )
        if matching_floor is None:
            keyword = "金龍" if campus.key == "golden_dragon" else "氹仔"
            matching_floor = next(
                (
                    item
                    for item in floors
                    if isinstance(item, dict) and keyword in str(item.get("Name") or "")
                ),
                None,
            )
        if matching_floor is None and len(floors) == 1 and isinstance(floors[0], dict):
            matching_floor = floors[0]
        if matching_floor is not None and matching_floor.get("Name"):
            floor_name = str(matching_floor["Name"]).strip()
    cleaned = _strip_js_comments(html)
    booking_start = _parse_js_date(cleaned, "startMinDate") or macau_today()

    date_limit_raw = re.search(r"\$scope\.dateLimitRange\s*=\s*(\d+)", cleaned)
    date_limit_days = int(date_limit_raw.group(1)) if date_limit_raw else 6

    duration = _extract_js_json(html, "reservationDuration")
    min_duration = 30
    max_duration = 180
    if isinstance(duration, dict):
        try:
            min_duration = max(1, int(duration.get("Min", min_duration)))
            max_duration = max(min_duration, int(duration.get("Max", max_duration)))
        except (TypeError, ValueError):
            pass

    rent_once_raw = _extract_js_json(html, "rentOnceInSameDay")
    rent_once_room_ids = tuple(
        str(item).strip().upper()
        for item in rent_once_raw
        if isinstance(item, (str, int))
    ) if isinstance(rent_once_raw, list) else ()

    return RoomBookingConfig(
        campus=campus,
        floor_name=floor_name,
        open_windows_by_weekday=open_windows_by_weekday,
        booking_start=booking_start,
        date_limit_days=date_limit_days,
        min_duration_minutes=min_duration,
        max_duration_minutes=max_duration,
        rent_once_room_ids=rent_once_room_ids,
    )


def normalize_room_identifier(value: str) -> str:
    """Normalize user-facing room IDs (`G2031` / `GDCF2031` / `HLG101`)."""
    cleaned = re.sub(r"\s+", "", str(value or "")).upper()
    if not cleaned:
        return ""
    match = ROOM_CODE_RE.match(str(value or "").strip())
    token = match.group(1).upper() if match else cleaned
    if re.fullmatch(r"G\d{3,5}[A-Za-z]?", token):
        return f"GDCF{token[1:]}"
    return token


def split_room_identity(display_name: str) -> tuple[str, str]:
    """Map a timetable room label to `(room_id, display_name)`."""
    normalized = " ".join(str(display_name or "").split())
    match = ROOM_CODE_RE.match(normalized)
    if not match:
        return normalized, normalized
    token = match.group(1).upper()
    rest = match.group(2).strip()
    room_id = f"GDCF{token[1:]}" if re.fullmatch(r"G\d{3,5}[A-Za-z]?", token) else token
    display = f"{token} {rest}".strip()
    return room_id, display


def _parse_compact_time(raw: str) -> int | None:
    digits = raw.strip()
    if len(digits) == 3:
        digits = f"0{digits}"
    if len(digits) != 4 or not digits.isascii() or not digits.isdigit():
        return None
    hour, minute = int(digits[:2]), int(digits[2:])
    if hour == 24 and minute == 0:
        return 1440
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def parse_single_day_room_timetable(html: str) -> list[dict[str, Any]]:
    """Parse `RoomListForForm.aspx?id=DiscussionRoom` timetable rows."""
    if looks_like_login_html(html):
        raise AppError(
            "needs_browser_sso",
            "URP 回傳登入頁面，無法讀取研討室時刻表。",
            hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
        )
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("#ContentPlaceHolder1_uiTable")
    if table is None:
        raise AppError("urp_parse_error", "未能解析研討室單日時刻表。")

    rooms: list[dict[str, Any]] = []
    for tr in table.find_all("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 2:
            continue
        raw_name = " ".join(cells[0].get_text(" ", strip=True).split())
        if not raw_name or raw_name == "教室名稱":
            continue
        capacity_raw = " ".join(cells[1].get_text(" ", strip=True).split())
        try:
            capacity = int(capacity_raw)
        except ValueError:
            capacity = None

        busy_intervals: list[tuple[int, int]] = []
        for cell in cells[2:]:
            text = " ".join(cell.get_text(" ", strip=True).split())
            classes = cell.get("class") or []
            if "Used" not in classes and not text:
                continue
            parsed_cell = False
            for match in COMPACT_TIME_RANGE_RE.finditer(text):
                start = _parse_compact_time(match.group(1))
                end = _parse_compact_time(match.group(2))
                if start is not None and end is not None and end > start:
                    busy_intervals.append((start, end))
                    parsed_cell = True
            if "Used" in classes and not parsed_cell:
                raise AppError(
                    "urp_parse_error",
                    "URP 研討室時刻表出現無法解析的已佔用時段，已停止判斷以免誤報空閒。",
                )

        room_id, room_name = split_room_identity(raw_name)
        rooms.append(
            {
                "room_id": room_id,
                "room_name": room_name,
                "capacity": capacity,
                "busy_intervals": merge_intervals(busy_intervals),
            }
        )
    if not rooms:
        raise AppError("urp_parse_error", "研討室單日時刻表沒有可解析的房間資料。")
    return rooms


def rooms_for_campus(rooms: list[dict[str, Any]], campus: RoomCampus) -> list[dict[str, Any]]:
    return [
        room
        for room in rooms
        if str(room.get("room_id") or "").upper().startswith(campus.room_id_prefix)
    ]


def _slot_dict(interval: tuple[int, int]) -> dict[str, str]:
    return {
        "start": format_minutes(interval[0]),
        "end": format_minutes(interval[1]),
    }


def build_room_availability(
    config: RoomBookingConfig,
    day: date,
    parsed_rooms: list[dict[str, Any]],
    *,
    requested_start: int | None = None,
    requested_end: int | None = None,
    current_minutes: int | None = None,
) -> dict[str, Any]:
    """Build room list with free/busy slots for one campus and date."""
    open_windows = config.open_windows_for(day)
    past_block: list[tuple[int, int]] = []
    if current_minutes is not None and current_minutes > 0:
        cutoff = min(1440, ceil_to_booking_step(current_minutes))
        if cutoff > 0:
            past_block = [(0, cutoff)]
    effective_open_windows = subtract_intervals(open_windows, past_block) if past_block else open_windows
    requested_slot = None
    if requested_start is not None and requested_end is not None:
        requested_slot = {
            "start": format_minutes(requested_start),
            "end": format_minutes(requested_end),
            "duration_minutes": requested_end - requested_start,
        }

    rooms_out: list[dict[str, Any]] = []
    available_rooms: list[dict[str, Any]] = []
    for room in rooms_for_campus(parsed_rooms, config.campus):
        busy = list(room.get("busy_intervals") or [])
        free_all = align_intervals_to_booking_grid(
            subtract_intervals(effective_open_windows, busy)
        )
        free_bookable = [
            slot
            for slot in free_all
            if (slot[1] - slot[0]) >= config.min_duration_minutes
        ]
        available_for_requested = False
        if requested_start is not None and requested_end is not None:
            available_for_requested = any(
                start <= requested_start and requested_end <= end
                for start, end in free_all
            )
        room_out = {
            "room_id": room["room_id"],
            "room_name": room["room_name"],
            "capacity": room.get("capacity"),
            "free_slots": [_slot_dict(slot) for slot in free_bookable],
            "busy_slots": [_slot_dict(slot) for slot in busy],
        }
        if requested_slot is not None:
            room_out["available_for_requested_slot"] = available_for_requested
        rooms_out.append(room_out)
        if requested_slot is not None and available_for_requested:
            available_rooms.append(
                {
                    "room_id": room["room_id"],
                    "room_name": room["room_name"],
                    "capacity": room.get("capacity"),
                }
            )

    return {
        "open": bool(open_windows),
        "open_windows": [_slot_dict(slot) for slot in open_windows],
        "requested_slot": requested_slot,
        "available_rooms": available_rooms if requested_slot is not None else None,
        "rooms": rooms_out,
    }


def build_venue_string(
    config: RoomBookingConfig,
    day: date,
    start_minutes: int,
    end_minutes: int,
    room_id: str,
    room_name: str,
) -> str:
    """Build the exact `Venue` string expected by the URP room workflow form."""
    date_text = f"{day.day}/{day.month}/{day.year}"
    time_text = (
        f"{start_minutes // 60:02d}{start_minutes % 60:02d}-"
        f"{end_minutes // 60:02d}{end_minutes % 60:02d}"
    )
    return (
        f"date：{date_text}-{date_text} | week：{day.isoweekday()} | "
        f"time：{time_text} | {config.floor_name} | room：({room_id}){room_name}"
    )


def parse_workflow_room_templates(html: str) -> dict[str, str]:
    """Resolve current seminar room template IDs from `/urp/ican/workflow`."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    templates: dict[str, str] = {}
    for link in soup.find_all("a", href=True):
        href = str(link.get("href") or "")
        match = re.search(r"templateId=([0-9]+)", href)
        if not match:
            continue
        cell = link.find_parent("td")
        name = ""
        if cell is not None:
            previous_cell = cell.find_previous_sibling("td")
            if previous_cell is not None:
                name_el = previous_cell.select_one(".form-template-name")
                name = " ".join(
                    (name_el or previous_cell).get_text(" ", strip=True).split()
                )
            if not name:
                name_span = cell.find_previous(class_="form-template-name")
                if name_span is not None:
                    name = " ".join(name_span.get_text(" ", strip=True).split())
        if not name:
            row = link.find_parent("tr")
            name = (
                " ".join(row.get_text(" ", strip=True).split())
                if row is not None
                else link.get_text(" ", strip=True)
            )
        folded = name.casefold()
        if not any(
            marker in folded
            for marker in ("研討室", "研讨室", "討論室", "讨论室", "discussion room")
        ):
            continue
        if "氹仔" in name or "taipa" in folded:
            templates.setdefault("taipa", match.group(1))
        elif "金龍" in name or "金龙" in name or "golden dragon" in folded:
            templates.setdefault("golden_dragon", match.group(1))
    return templates


def parse_room_workflow_form(html: str) -> dict[str, Any]:
    """Extract form metadata needed to submit a room booking (internal use only)."""
    soup = BeautifulSoup(html, "html.parser")
    form_json_el = soup.find("input", {"name": "form-json"})
    if form_json_el is None or not form_json_el.get("value"):
        raise AppError("urp_parse_error", "未能解析 URP 研討室借用表單設定。")
    try:
        form_json = json.loads(str(form_json_el.get("value")))
    except ValueError as exc:
        raise AppError("urp_parse_error", "URP 研討室借用表單設定格式異常。") from exc
    fields = form_json.get("fields") if isinstance(form_json, dict) else None
    if not isinstance(fields, list) or not fields:
        raise AppError("urp_parse_error", "URP 研討室借用表單缺少欄位定義。")

    create_for_id_el = soup.find(id="createForId")
    create_for_no_el = soup.find(id="create-for-no")
    submit_el = soup.find(id="wg-form-submit")
    if create_for_id_el is None or create_for_no_el is None or submit_el is None:
        raise AppError("urp_parse_error", "URP 研討室借用表單缺少必要提交欄位。")
    create_for_id = str(create_for_id_el.get("value") or "").strip()
    create_for_no = str(create_for_no_el.get("value") or "").strip()
    metadata_id = str(submit_el.get("data-form-id") or "").strip()
    if not create_for_id or not create_for_no or not metadata_id:
        raise AppError("urp_parse_error", "URP 研討室借用表單的申請人資料不完整。")

    title_el = soup.find("input", {"name": "title"})
    send_mail_el = soup.find(id="sendMail")
    return {
        "metadata_id": metadata_id,
        "create_for_id": create_for_id,
        "create_for_no": create_for_no,
        "title": str(title_el.get("value") or "") if title_el is not None else "",
        "send_mail": bool(send_mail_el is not None and send_mail_el.has_attr("checked")),
        "fields": fields,
    }


def _field_code(field: dict[str, Any]) -> str:
    for constraint in field.get("constraints") or []:
        if isinstance(constraint, dict) and constraint.get("type") == "code":
            params = constraint.get("parameters")
            if isinstance(params, dict):
                return str(params.get("value") or "")
    return ""


def _field_category_link(field: dict[str, Any]) -> str | None:
    link = str(field.get("link") or "").strip()
    if not link or "customizedroomrental" not in link.lower():
        return None
    try:
        parsed = urlparse(link)
        _ = parsed.port
    except ValueError:
        return None
    match = re.search(r"(?:^|&)category=([^&]*)", parsed.query, re.IGNORECASE)
    if not match:
        return None
    category = match.group(1).strip()
    return category or None


def build_room_booking_payload(
    form_info: dict[str, Any],
    *,
    campus: RoomCampus,
    venue: str,
    purpose: str,
) -> dict[str, str]:
    """Build the AJAX form payload matching the URP front-end's `submitForm`."""
    fields = form_info.get("fields") or []
    form_categories = {
        category
        for field in fields
        if isinstance(field, dict)
        for category in [_field_category_link(field)]
        if category
    }
    if form_categories and campus.category not in form_categories:
        raise AppError(
            "urp_template_mismatch",
            "URP 研討室表單與指定校區不一致，已中止提交。",
        )

    student_number = str(form_info.get("create_for_no") or "").strip()
    json_values: dict[str, Any] = {}
    seen_codes: set[str] = set()
    purpose_seen = False

    for field in fields:
        if not isinstance(field, dict):
            continue
        field_id = str(field.get("id") or "").strip()
        if not field_id:
            continue
        code = _field_code(field)
        field_type = str(field.get("type") or "")
        default_value = field.get("defaultValue")
        name = str(field.get("name") or "")
        is_purpose = field_type == "select" and ("用途" in name or "Purpose" in name)

        if code == "RentalUse":
            value: Any = student_number
            seen_codes.add(code)
        elif code == "RoomRental":
            value = venue
            seen_codes.add(code)
        elif is_purpose:
            options = field.get("options")
            if isinstance(options, list) and options and purpose not in options:
                raise AppError(
                    "urp_template_mismatch",
                    "URP 研討室表單不支援所選用途。",
                )
            value = purpose
            purpose_seen = True
        elif field_type == "link":
            value = None
        elif code == "Attendees":
            value = None
            seen_codes.add(code)
        elif default_value not in (None, ""):
            value = default_value
        else:
            value = None

        if value is None:
            has_not_null = any(
                isinstance(constraint, dict) and constraint.get("type") == "not_null"
                for constraint in (field.get("constraints") or [])
            )
            if has_not_null:
                raise AppError(
                    "urp_template_mismatch",
                    f"URP 研討室表單有無法自動填寫的必填欄位：{name or field_id}",
                )
        json_values[field_id] = value

    if "RentalUse" not in seen_codes or "RoomRental" not in seen_codes or not purpose_seen:
        raise AppError("urp_template_mismatch", "URP 研討室表單欄位結構已變更，已中止提交。")

    return {
        "metadataId": str(form_info.get("metadata_id") or ""),
        "createForId": str(form_info.get("create_for_id") or ""),
        "createForNo": student_number,
        "json": json.dumps(json_values, ensure_ascii=False),
        "comment": "",
        "commentFiles": "",
        "title": str(form_info.get("title") or ""),
        "sendMail": "true" if form_info.get("send_mail") else "false",
        "sendMailToApplicant": "",
        "commissioned": "",
    }


def _redact_known_values(text: str, values: Any) -> str:
    cleaned = str(text or "")
    candidates: set[str] = set()
    if isinstance(values, str):
        values = (values,)
    for item in values or ():
        raw = str(item).strip() if item else ""
        if not raw:
            continue
        if len(raw) >= 4:
            candidates.add(raw)
        for part in re.split(
            r"\s*(?:/|／|\||\s+[-–—]\s+|\s*[–—]\s*|(?<!\d)-(?!\d))\s*",
            raw,
        ):
            segment = part.strip()
            if len(segment) >= 2:
                candidates.add(segment)
    for value in sorted(candidates, key=len, reverse=True):
        if value:
            cleaned = re.sub(re.escape(value), "<redacted>", cleaned, flags=re.IGNORECASE)
    cleaned = STUDENT_UID_TOKEN_RE.sub("<redacted>", cleaned)
    cleaned = re.sub(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        "<redacted>",
        cleaned,
    )
    return cleaned


def _slice_centered(text: str, index: int, max_chars: int) -> str:
    """Return at most max_chars around index after the text has been redacted."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    start = max(0, index - max_chars // 2)
    end = start + max_chars
    if end > len(text):
        end = len(text)
        start = max(0, end - max_chars)
    return text[start:end]


def _redacted_text(
    text: str,
    *,
    redact_values: Any = (),
    max_chars: int = 400,
    focus: int | None = None,
) -> str:
    """Redact before truncating so a token crossing the boundary cannot leak."""
    cleaned = _redact_known_values(text, redact_values)
    if focus is None:
        return cleaned if max_chars <= 0 else cleaned[:max_chars]
    return _slice_centered(cleaned, focus, max_chars)


def _redacted_marker_snippet(
    text: str,
    markers: tuple[str, ...],
    *,
    redact_values: Any = (),
    max_chars: int = 400,
    search_limit: int | None = None,
) -> str:
    """Find a rejection marker after redaction and return a redacted window around it."""
    redacted = _redact_known_values(text, redact_values)
    haystack = redacted if search_limit is None else redacted[:search_limit]
    for marker in markers:
        index = haystack.find(marker)
        if index != -1:
            return _slice_centered(redacted, index, max_chars)
    return ""


def _booking_error_value_text(value: Any) -> str:
    """Flatten a JSON error value into readable text without truncating it."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, str):
        return " ".join(html_to_plain_text(value, max_chars=0).split())
    if isinstance(value, (int, float)):
        return "" if value == 0 else str(value)
    if isinstance(value, (list, tuple, set)):
        parts = [
            text
            for item in value
            for text in (_booking_error_value_text(item),)
            if text and not is_booking_neutral_text(text)
        ]
        return "；".join(parts)
    if isinstance(value, dict):
        has_message_alias = False
        for key, item in value.items():
            if normalize_booking_key(key) not in BOOKING_ERROR_TEXT_KEYS:
                continue
            has_message_alias = True
            text = _booking_error_value_text(item)
            if text and not is_booking_neutral_text(text):
                return text
        if has_message_alias:
            return ""
        parts = []
        for key, item in value.items():
            text = _booking_error_value_text(item)
            if text and not is_booking_neutral_text(text):
                parts.append(f"{key}：{text}")
        return "；".join(parts)
    return ""


def _booking_field_errors_text(
    errors: Any,
    names_by_id: dict[str, str],
) -> str:
    """Format URP field errors from either a mapping or a list payload."""
    if isinstance(errors, dict):
        parts: list[str] = []
        for key, value in errors.items():
            text = _booking_error_value_text(value)
            if not text or is_booking_neutral_text(text):
                continue
            field_name = names_by_id.get(str(key)) or str(key)
            parts.append(f"{field_name}：{text}")
        return "；".join(parts)
    if isinstance(errors, (list, tuple, set)):
        parts = []
        for item in errors:
            text = _booking_error_value_text(item)
            if not text or is_booking_neutral_text(text):
                continue
            field_key = ""
            if isinstance(item, dict):
                for key in (
                    "field",
                    "Field",
                    "fieldId",
                    "FieldId",
                    "property",
                    "PropertyName",
                    "key",
                    "Key",
                    "name",
                    "Name",
                ):
                    raw_key = item.get(key)
                    if raw_key not in (None, ""):
                        field_key = str(raw_key)
                        break
            if field_key:
                field_name = names_by_id.get(field_key) or field_key
                if not text.startswith(field_name):
                    text = f"{field_name}：{text}"
            parts.append(text)
        return "；".join(parts)
    return _booking_error_value_text(errors)


def extract_booking_error_message(
    response_text: str,
    fields: list[dict[str, Any]] | None = None,
    *,
    redact_values: Any = (),
) -> str:
    """Turn URP's JSON validation error into a safe readable message."""
    names_by_id = {
        str(field.get("id")): str(field.get("name") or "")
        for field in (fields or [])
        if isinstance(field, dict) and field.get("id")
    }
    try:
        payload = json.loads(response_text)
    except ValueError:
        return ""

    if isinstance(payload, str):
        cleaned = html_to_plain_text(payload, max_chars=0)
        if not cleaned or is_booking_neutral_text(cleaned):
            return ""
        return _redacted_text(cleaned, redact_values=redact_values, max_chars=400)
    if isinstance(payload, dict):
        payload = {key: scrub_sensitive_fields(value) for key, value in payload.items()}
        error_parts: list[str] = []
        for key, value in payload.items():
            if normalize_booking_key(key) != "errors":
                continue
            formatted = _booking_field_errors_text(
                value,
                names_by_id,
            )
            if formatted and not is_booking_neutral_text(formatted):
                error_parts.append(formatted)
        if error_parts:
            return _redacted_text(
                "；".join(error_parts),
                redact_values=redact_values,
                max_chars=600,
            )
        for key, value in payload.items():
            normalized_key = normalize_booking_key(key)
            if normalized_key not in BOOKING_ERROR_TEXT_KEYS or normalized_key == "errors":
                continue
            text = _booking_error_value_text(value)
            if not text or is_booking_neutral_text(text):
                continue
            cleaned = html_to_plain_text(
                text,
                max_chars=0,
            )
            if not cleaned or is_booking_neutral_text(cleaned):
                continue
            return _redacted_text(
                cleaned,
                redact_values=redact_values,
                max_chars=400,
            )
    return ""


def extract_booking_html_error_message(
    html: str,
    *,
    redact_values: Any = (),
    include_plain: bool = True,
) -> str:
    """Extract visible validation/rejection messages from an HTML error response.

    ``include_plain=False`` limits extraction to explicit error nodes and
    alert() calls so callers can verify whether an application was actually
    created before falling back to broad page-text markers.
    """
    if not html or "<" not in html:
        return ""
    rejection_markers = (
        "超過",
        "超过",
        "衝突",
        "冲突",
        "上限",
        "拒絕",
        "拒绝",
        "不可借用",
        "已被預約",
        "已被预约",
        "不符合",
        "錯誤",
        "失败",
        "失敗",
    )
    # ASP.NET rejection alerts live in <script>alert('...')</script> and would be
    # removed by strip_hidden_html. Only inspect alert string literals (not console.error
    # or ordinary JS variables) to preserve the false-positive hardening.
    raw_soup = BeautifulSoup(html, "html.parser")
    alert_messages: list[str] = []
    alert_re = re.compile(
        r"(?<![\w$.])(?:window\.)?alert\s*\(\s*(['\"`])((?:\\.|(?!\1).)*)\1\s*\)",
        re.DOTALL,
    )
    for script in raw_soup.find_all("script"):
        script_text = script.string if script.string is not None else script.get_text()
        for match in alert_re.finditer(script_text or ""):
            message = re.sub(r"\\(['\"`\\])", r"\1", match.group(2))
            message = " ".join(html_to_plain_text(message, max_chars=0).split())
            if message:
                alert_messages.append(message)
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    for selector in (
        ".validation-summary-errors",
        ".field-validation-error",
        ".alert-danger",
        ".alert-error",
        ".error-message",
        "#error",
    ):
        # ASP.NET forms commonly render one validation span per field, with most
        # of them empty; inspect every matching node instead of only the first.
        for el in soup.select(selector):
            text = " ".join(el.get_text(" ", strip=True).split())
            if text:
                return _redacted_text(
                    text,
                    redact_values=redact_values,
                    max_chars=400,
                )
    for message in alert_messages:
        snippet = _redacted_marker_snippet(
            message,
            rejection_markers,
            redact_values=redact_values,
            max_chars=400,
        )
        if snippet:
            return snippet
    if not include_plain:
        return ""
    plain = " ".join(soup.get_text(" ", strip=True).split())
    return _redacted_marker_snippet(
        plain,
        rejection_markers,
        redact_values=redact_values,
        max_chars=400,
        search_limit=600,
    )
