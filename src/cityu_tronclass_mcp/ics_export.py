"""RFC 5545 (.ics) iCalendar generator for CityU Macau schedules and TronClass deadlines."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sys
import tempfile
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from icalendar import Alarm, Calendar, Event
from platformdirs import user_downloads_dir
from pydantic import BaseModel, Field, field_validator

from .config import BASE_URL, DEFAULT_TIMEZONE
from .errors import AppError
from .urp_timetable import TimetableSession

MAX_COURSE_WEEKS = 30
MAX_MEETINGS_INPUT = 100


def _parse_hhmm(value: str) -> time:
    text = value.strip()
    parts = text.split(":")
    if len(parts) not in {2, 3}:
        raise AppError("invalid_time", f"無效的時間格式：{value}，請使用 HH:MM（例如 09:00）。")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
        return time(hour=hour, minute=minute, second=second)
    except ValueError as exc:
        raise AppError("invalid_time", f"無效的時間數值：{value}") from exc


def _parse_hhmm_or_end(value: str) -> tuple[time, int]:
    """Parse HH:MM, treating `24:00` / `24:00:00` cleanly as midnight of the next day."""
    cleaned = value.strip()
    if cleaned in {"24:00", "24:00:00"}:
        return time(0, 0), 1
    return _parse_hhmm(cleaned), 0


def _parse_iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise AppError("invalid_date", f"無效的日期格式：{value}，請使用 YYYY-MM-DD。") from exc


def _parse_iso_datetime(value: str, tz: ZoneInfo) -> datetime | None:
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def _single_line(value: str, *, max_chars: int = 500) -> str:
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or ""))
    return " ".join(cleaned.split())[:max_chars]


class CourseMeeting(BaseModel):
    """Single recurring class meeting slot to expand onto a semester calendar."""

    course_name: str
    weekday: int = Field(ge=1, le=7, description="1=Monday .. 7=Sunday")
    start_time: str
    end_time: str
    weeks: list[int] = Field(min_length=1, max_length=MAX_COURSE_WEEKS)
    location: str = ""
    instructor: str = ""
    course_code: str = ""
    notes: str = ""

    @field_validator("weeks")
    @classmethod
    def _validate_weeks(cls, value: list[int]) -> list[int]:
        if any(w < 1 or w > MAX_COURSE_WEEKS for w in value):
            raise ValueError(f"weeks values must be between 1 and {MAX_COURSE_WEEKS}")
        cleaned = sorted(set(value))
        if not cleaned:
            raise ValueError("weeks must contain at least one week")
        return cleaned


def _new_calendar(calendar_name: str, timezone_name: str) -> Calendar:
    cal = Calendar()
    cal.add("prodid", "-//CityU-Tronclass-MCP//CityU Macau Schedule//ZH")
    cal.add("version", "2.0")
    cal.add("calscale", "GREGORIAN")
    cal.add("method", "PUBLISH")
    cal.add("X-WR-CALNAME", _single_line(calendar_name, max_chars=200))
    cal.add("X-WR-TIMEZONE", _single_line(timezone_name, max_chars=80))
    return cal


def _add_valarm(event: Event, reminder_minutes: int, description: str) -> None:
    if reminder_minutes <= 0:
        return
    alarm = Alarm()
    alarm.add("action", "DISPLAY")
    alarm.add("description", description)
    alarm.add("trigger", timedelta(minutes=-reminder_minutes))
    event.add_component(alarm)


def _render_ics_text(cal: Calendar) -> str:
    cal.add_missing_timezones()
    raw = cal.to_ical().decode("utf-8")
    normalized = raw.replace("\r\n", "\n").replace("\r", "").replace("\n", "\r\n")
    if not normalized.endswith("\r\n"):
        normalized += "\r\n"
    return normalized


def build_timetable_ics(
    meetings: list[CourseMeeting],
    semester_start_date: str,
    *,
    exclude_dates: list[str] | None = None,
    reminder_minutes: int = 15,
    calendar_name: str = "CityU Macau 課表",
    timezone_name: str = DEFAULT_TIMEZONE,
) -> tuple[str, dict[str, Any]]:
    """Expand weekly class meetings across semester weeks into an RFC 5545 .ics string."""
    if not meetings:
        raise AppError("empty_meetings", "至少需要提供一筆課程上課時段。")
    if len(meetings) > MAX_MEETINGS_INPUT:
        raise AppError("too_many_meetings", f"單次最多僅支援匯入 {MAX_MEETINGS_INPUT} 筆課程時段。")

    tz = ZoneInfo(timezone_name)
    start_d = _parse_iso_date(semester_start_date)
    sunday_week_system = start_d.isoweekday() == 7
    if sunday_week_system:
        week1_anchor = start_d
        week1_monday = start_d + timedelta(days=1)
        adjusted_to_monday = False
    else:
        week1_monday = start_d - timedelta(days=start_d.weekday())
        week1_anchor = week1_monday
        adjusted_to_monday = start_d.weekday() != 0

    excluded: set[date] = {_parse_iso_date(item) for item in (exclude_dates or []) if item.strip()}

    cal = _new_calendar(calendar_name, timezone_name)
    created_events = 0
    skipped_holidays = 0
    skipped_before_start = 0
    now_utc = datetime.now(UTC)

    for meeting in meetings:
        start_t = _parse_hhmm(meeting.start_time)
        end_t, end_day_offset = _parse_hhmm_or_end(meeting.end_time)
        if end_day_offset == 0 and end_t <= start_t:
            raise AppError(
                "invalid_time_range",
                f"課程 `{meeting.course_name}` 的結束時間 ({meeting.end_time}) 必須晚於開始時間 ({meeting.start_time})。",
            )

        for week in meeting.weeks:
            weekday_offset = meeting.weekday % 7 if sunday_week_system else meeting.weekday - 1
            class_date = week1_anchor + timedelta(days=(week - 1) * 7 + weekday_offset)
            if class_date < start_d:
                skipped_before_start += 1
                continue
            if class_date in excluded:
                skipped_holidays += 1
                continue

            dt_start = datetime.combine(class_date, start_t, tzinfo=tz)
            dt_end = datetime.combine(class_date + timedelta(days=end_day_offset), end_t, tzinfo=tz)

            uid_seed = f"{meeting.course_code or meeting.course_name}|{class_date.isoformat()}|{start_t.isoformat()}"
            uid_hash = hashlib.sha256(uid_seed.encode("utf-8")).hexdigest()[:16]

            event = Event()
            event.add("uid", f"cityu-class-{uid_hash}@cityu-tronclass-mcp")
            event.add("dtstamp", now_utc)
            event.add("last-modified", now_utc)
            event.add("dtstart", dt_start)
            event.add("dtend", dt_end)
            summary_raw = (
                f"[{meeting.course_code}] {meeting.course_name}"
                if meeting.course_code
                else meeting.course_name
            )
            summary = _single_line(summary_raw, max_chars=500)
            event.add("summary", summary)
            if meeting.location:
                event.add("location", _single_line(meeting.location, max_chars=300))

            desc_lines = [f"第 {week} 週"]
            if meeting.course_code:
                desc_lines.append(f"課程編號：{meeting.course_code}")
            if meeting.instructor:
                desc_lines.append(f"授課教師：{meeting.instructor}")
            if meeting.notes:
                desc_lines.append(f"備註：{meeting.notes}")
            event.add("description", "\n".join(desc_lines))

            _add_valarm(event, reminder_minutes, f"即將上課：{summary}")
            cal.add_component(event)
            created_events += 1

    ics_text = _render_ics_text(cal)
    summary_info = {
        "calendar_name": calendar_name,
        "timezone": timezone_name,
        "semester_start_date": start_d.isoformat(),
        "week1_start": week1_anchor.isoformat(),
        "week1_monday": week1_monday.isoformat(),
        "adjusted_start_to_monday": adjusted_to_monday,
        "meetings_input_count": len(meetings),
        "events_created": created_events,
        "skipped_holidays_count": skipped_holidays,
        "skipped_before_start_count": skipped_before_start,
        "reminder_minutes": reminder_minutes,
    }
    return ics_text, summary_info


def build_todos_ics(
    todos: list[dict[str, Any]],
    *,
    reminder_minutes: int = 60,
    calendar_name: str = "CityU Macau 作業 DDL",
    timezone_name: str = DEFAULT_TIMEZONE,
) -> tuple[str, dict[str, Any]]:
    """Convert TronClass todo/homework deadlines into an RFC 5545 .ics string."""
    tz = ZoneInfo(timezone_name)
    cal = _new_calendar(calendar_name, timezone_name)
    now_utc = datetime.now(UTC)

    created_events = 0
    skipped_without_due = 0

    for item in todos:
        raw_due = str(item.get("end_time") or item.get("due_date") or "").strip()
        due_dt = _parse_iso_datetime(raw_due, tz)
        if due_dt is None:
            skipped_without_due += 1
            continue

        title = str(item.get("title") or "未命名待辦").strip()
        course_name = str(item.get("course_name") or "").strip()
        todo_type = str(item.get("type") or "todo").strip()
        item_id = str(item.get("id") or "")
        course_id = item.get("course_id")

        summary = _single_line(
            f"[DDL] {course_name} - {title}" if course_name else f"[DDL] {title}",
            max_chars=500,
        )
        start_dt = due_dt - timedelta(minutes=30)

        uid_seed = f"todo|id|{item_id}" if item_id else f"todo|{course_id}|{title}"
        uid_hash = hashlib.sha256(uid_seed.encode("utf-8")).hexdigest()[:16]

        event = Event()
        event.add("uid", f"cityu-ddl-{uid_hash}@cityu-tronclass-mcp")
        event.add("dtstamp", now_utc)
        event.add("last-modified", now_utc)
        event.add("dtstart", start_dt)
        event.add("dtend", due_dt)
        event.add("summary", summary)

        desc_lines = [f"類型：{todo_type}", f"截止時間：{due_dt.strftime('%Y-%m-%d %H:%M %Z')}"]
        if course_id:
            desc_lines.append(f"課程頁面：{BASE_URL}/course/{course_id}/content#/")
        event.add("description", "\n".join(desc_lines))

        _add_valarm(event, reminder_minutes, f"作業即將截止：{summary}")
        cal.add_component(event)
        created_events += 1

    ics_text = _render_ics_text(cal)
    summary_info = {
        "calendar_name": calendar_name,
        "timezone": timezone_name,
        "todos_input_count": len(todos),
        "events_created": created_events,
        "skipped_without_due": skipped_without_due,
        "reminder_minutes": reminder_minutes,
    }
    return ics_text, summary_info


def build_sessions_ics(
    sessions: list[TimetableSession],
    *,
    reminder_minutes: int = 15,
    include_cancelled: bool = False,
    calendar_name: str = "CityU Macau 課表",
    timezone_name: str = DEFAULT_TIMEZONE,
) -> tuple[str, dict[str, Any]]:
    """Convert concrete URP TimetableSession records into an RFC 5545 .ics string."""
    if not sessions:
        raise AppError("empty_sessions", "該學期未查到任何課程時段，無法生成課表 .ics。")

    tz = ZoneInfo(timezone_name)
    cal = _new_calendar(calendar_name, timezone_name)
    now_utc = datetime.now(UTC)

    created_events = 0
    skipped_cancelled = 0
    skipped_invalid_time = 0
    for item in sessions:
        if item.is_cancelled and not include_cancelled:
            skipped_cancelled += 1
            continue
        try:
            class_date = _parse_iso_date(item.date)
            start_t = _parse_hhmm(item.start_time)
            end_t, end_day_offset = _parse_hhmm_or_end(item.end_time)
        except AppError:
            skipped_invalid_time += 1
            continue
        if end_day_offset == 0 and end_t <= start_t:
            skipped_invalid_time += 1
            continue

        dt_start = datetime.combine(class_date, start_t, tzinfo=tz)
        dt_end = datetime.combine(class_date + timedelta(days=end_day_offset), end_t, tzinfo=tz)
        uid_seed = (
            f"urp|{item.date}|{item.start_time}|{item.course_name}|"
            f"{item.session_tag}|{int(item.is_cancelled)}"
        )
        uid_hash = hashlib.sha256(uid_seed.encode("utf-8")).hexdigest()[:16]

        summary_title = _single_line(
            f"[{item.session_tag}] {item.course_name}" if item.session_tag else item.course_name,
            max_chars=500,
        )
        event = Event()
        event.add("uid", f"cityu-urp-{uid_hash}@cityu-tronclass-mcp")
        event.add("dtstamp", now_utc)
        event.add("last-modified", now_utc)
        event.add("dtstart", dt_start)
        event.add("dtend", dt_end)
        event.add("summary", summary_title)
        if item.location:
            event.add("location", _single_line(item.location, max_chars=300))

        desc_lines: list[str] = []
        if item.week_label:
            desc_lines.append(item.week_label)
        if item.session_tag:
            desc_lines.append(f"課程狀態：{item.session_tag}")
        if item.instructor:
            desc_lines.append(f"授課教師：{item.instructor}")
        if item.holiday_note:
            desc_lines.append(f"當日備註：{item.holiday_note}")
        if desc_lines:
            event.add("description", "\n".join(desc_lines))

        _add_valarm(event, reminder_minutes, f"即將上課：{summary_title}")
        cal.add_component(event)
        created_events += 1

    ics_text = _render_ics_text(cal)
    summary_info = {
        "calendar_name": calendar_name,
        "timezone": timezone_name,
        "sessions_input_count": len(sessions),
        "events_created": created_events,
        "skipped_cancelled_count": skipped_cancelled,
        "skipped_invalid_time_count": skipped_invalid_time,
        "reminder_minutes": reminder_minutes,
    }
    return ics_text, summary_info


def _is_fs_root(path: Path) -> bool:
    resolved = path.resolve()
    return bool(resolved.anchor) and resolved == Path(resolved.anchor)


def get_allowed_export_roots(*, include_cwd: bool = False) -> list[Path]:
    """Return resolved non-root directory subtrees where .ics exports are permitted."""
    candidates: list[Path] = []
    if include_cwd:
        candidates.append(Path.cwd().resolve())

    downloads_raw = ""
    with contextlib.suppress(Exception):
        downloads_raw = user_downloads_dir()
    if downloads_raw:
        candidates.append(Path(downloads_raw).expanduser().resolve())
    else:
        candidates.append((Path.home() / "Downloads").resolve())

    xdg_dl = os.environ.get("XDG_DOWNLOAD_DIR", "").strip()
    if xdg_dl and sys.platform.startswith("linux") and Path(xdg_dl).expanduser().is_absolute():
        candidates.append(Path(xdg_dl).expanduser().resolve())
    extra = os.environ.get("CITYU_TRONCLASS_MCP_EXPORT_DIR", "").strip()
    if extra and Path(extra).expanduser().is_absolute():
        candidates.append(Path(extra).expanduser().resolve())

    unique: list[Path] = []
    for root in candidates:
        if _is_fs_root(root):
            continue
        if root not in unique:
            unique.append(root)
    return unique


def resolve_safe_ics_output_path(
    output_path: str,
    *,
    allow_overwrite: bool = False,
    allowed_roots: list[Path] | None = None,
    include_cwd: bool = False,
) -> tuple[Path, Path]:
    """Validate an .ics output path against allowed roots, suffix, and overwrite policy."""
    raw = output_path.strip()
    if not raw:
        raise AppError("invalid_output_path", "輸出路徑不可為空。")

    candidate = Path(raw).expanduser()
    if candidate.suffix.lower() != ".ics":
        raise AppError(
            "invalid_output_path",
            "匯出檔案副檔名必須為 `.ics`。",
            hint="請提供以 `.ics` 結尾的檔名或路徑。",
        )

    raw_roots = allowed_roots if allowed_roots is not None else get_allowed_export_roots(include_cwd=include_cwd)
    roots = [r.resolve() for r in raw_roots if not _is_fs_root(r)]
    if not roots:
        raise AppError("disallowed_output_path", "找不到安全的 .ics 匯出目錄（已拒絕檔案系統根目錄）。")

    base = roots[0] if not candidate.is_absolute() else None
    target_candidate = (base / candidate) if base is not None else candidate
    if target_candidate.is_symlink():
        raise AppError(
            "invalid_output_path",
            f"拒絕透過符號連結匯出：{target_candidate}",
        )
    resolved = target_candidate.resolve()
    if resolved.suffix.lower() != ".ics":
        raise AppError(
            "invalid_output_path",
            "匯出檔案副檔名必須為 `.ics`（解析符號連結後亦須符合）。",
        )

    matched_root: Path | None = None
    for root in roots:
        if resolved == root or resolved.is_relative_to(root):
            matched_root = root
            break

    if matched_root is None:
        raise AppError(
            "disallowed_output_path",
            f"拒絕寫入允許目錄以外的路徑：{resolved}",
            hint="MCP 匯出僅允許寫入下載目錄（~/Downloads）或 CITYU_TRONCLASS_MCP_EXPORT_DIR 之下。",
        )

    if resolved.exists():
        if resolved.is_dir():
            raise AppError("invalid_output_path", f"目標路徑是資料夾而非檔案：{resolved}")
        if not allow_overwrite:
            raise AppError(
                "file_exists",
                f"目標檔案已存在：{resolved}",
                hint="若確認要覆蓋既有檔案，請顯式傳入 overwrite=true。",
            )

    return resolved, matched_root


def write_ics_file(ics_text: str, output_path: Path, *, overwrite: bool = True) -> Path:
    """Atomically write .ics content preserving CRLF line endings."""
    if output_path.is_symlink():
        raise AppError("invalid_output_path", f"拒絕透過符號連結匯出：{output_path}")
    resolved = output_path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".ics_", suffix=".tmp", dir=str(resolved.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with tmp_path.open("w", encoding="utf-8", newline="") as fh:
            fh.write(ics_text)
        if overwrite:
            os.replace(tmp_path, resolved)
        else:
            try:
                os.link(tmp_path, resolved)
            except FileExistsError as exc:
                raise AppError(
                    "file_exists",
                    f"目標檔案已存在：{resolved}",
                    hint="若確認要覆蓋既有檔案，請顯式傳入 overwrite=true。",
                ) from exc
            finally:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)
        return resolved
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
