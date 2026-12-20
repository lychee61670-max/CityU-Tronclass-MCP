"""Regression tests for Issue #13 P2-11 (todo alarms) and P2-12 (ICS exclusive write fallback)."""

from __future__ import annotations

import errno
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from icalendar import Calendar

from cityu_tronclass_mcp import ics_export
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_timetable import TimetableSession


def _components(ics_text: str, name: str) -> list[Any]:
    parsed = Calendar.from_ical(ics_text)
    return [component for component in parsed.walk() if component.name == name]


# --- P2-11: todo VALARM must be relative to DTEND (the due time) -------------


def test_todos_valarm_triggers_relative_to_due_end() -> None:
    due = datetime(2026, 10, 15, 23, 59, tzinfo=timezone(timedelta(hours=8)))
    ics_text, summary = ics_export.build_todos_ics(
        [
            {
                "id": 101,
                "course_id": 55,
                "course_name": "Data Mining",
                "title": "Lab 1 Report",
                "type": "homework",
                "end_time": "2026-10-15T23:59:00+08:00",
            }
        ],
        reminder_minutes=60,
    )
    assert summary["events_created"] == 1

    events = _components(ics_text, "VEVENT")
    assert len(events) == 1
    event = events[0]
    dtstart = event.get("DTSTART").dt
    dtend = event.get("DTEND").dt
    assert dtend == due
    assert dtstart == due - timedelta(minutes=30)

    alarms = _components(ics_text, "VALARM")
    assert len(alarms) == 1
    trigger = alarms[0].get("TRIGGER")
    assert trigger.dt == timedelta(minutes=-60)
    assert str(trigger.params["RELATED"]).upper() == "END"
    # Effective reminder instant: due time minus 60 minutes (not start minus 60).
    assert dtend + trigger.dt == due - timedelta(minutes=60)
    assert "TRIGGER;RELATED=END:-PT1H" in ics_text


def test_todos_valarm_related_end_applies_to_all_items_and_zero_skips_alarm() -> None:
    todos = [
        {"id": 1, "title": "Essay", "end_time": "2026-10-15T23:59:00+08:00"},
        {"id": 2, "title": "Quiz", "end_time": "2026-10-16T12:00:00+08:00"},
    ]
    ics_text, summary = ics_export.build_todos_ics(todos, reminder_minutes=90)
    assert summary["events_created"] == 2
    alarms = _components(ics_text, "VALARM")
    assert len(alarms) == 2
    for alarm in alarms:
        trigger = alarm.get("TRIGGER")
        assert trigger.dt == timedelta(minutes=-90)
        assert str(trigger.params["RELATED"]).upper() == "END"

    no_alarm_text, _ = ics_export.build_todos_ics(todos, reminder_minutes=0)
    assert _components(no_alarm_text, "VALARM") == []
    assert "BEGIN:VALARM" not in no_alarm_text


def test_timetable_and_session_valarms_stay_start_relative() -> None:
    meeting = ics_export.CourseMeeting(
        course_name="Calculus",
        course_code="MATH101",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        weeks=[1],
    )
    timetable_text, _ = ics_export.build_timetable_ics(
        [meeting],
        "2026-09-07",
        reminder_minutes=15,
    )
    session = TimetableSession(
        date="2026-09-07",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        course_name="Calculus",
    )
    sessions_text, _ = ics_export.build_sessions_ics([session], reminder_minutes=15)

    for ics_text in (timetable_text, sessions_text):
        alarms = _components(ics_text, "VALARM")
        assert len(alarms) == 1
        trigger = alarms[0].get("TRIGGER")
        assert trigger.dt == timedelta(minutes=-15)
        related = trigger.params.get("RELATED")
        assert related is None or str(related).upper() == "START"


# --- P2-12: overwrite=False must survive filesystems without hard links ------


_HARDLINK_FALLBACK_ERRNO_NAMES = ("EOPNOTSUPP", "ENOTSUP", "EXDEV", "EPERM", "EACCES")


@pytest.mark.parametrize("errno_name", _HARDLINK_FALLBACK_ERRNO_NAMES)
def test_overwrite_false_falls_back_when_hardlinks_unsupported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    errno_name: str,
) -> None:
    err_no = getattr(errno, errno_name, None)
    if err_no is None:
        pytest.skip(f"errno.{errno_name} is unavailable on this platform")
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "nested" / "schedule.ics"
    payload = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nSUMMARY:中文課表\r\nEND:VCALENDAR\r\n"
    link_calls: list[tuple[Path, Path]] = []

    def fail_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        link_calls.append((Path(src), Path(dst)))
        raise OSError(err_no, f"simulated {errno_name}")

    monkeypatch.setattr(ics_export.os, "link", fail_link)
    saved = ics_export.write_ics_file(
        payload,
        target,
        overwrite=False,
        allowed_roots=[root],
    )
    assert saved == target.resolve()
    assert len(link_calls) == 1
    assert saved.read_bytes() == payload.encode("utf-8")
    assert not list(target.parent.glob(".ics_*.tmp"))


def test_overwrite_false_fallback_refuses_existing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "existing.ics"
    target.write_text("original", encoding="utf-8")

    def fail_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError(errno.EOPNOTSUPP, "simulated unsupported hard link")

    monkeypatch.setattr(ics_export.os, "link", fail_link)
    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file(
            "replacement",
            target,
            overwrite=False,
            allowed_roots=[root],
        )
    assert exc.value.code == "file_exists"
    assert target.read_text(encoding="utf-8") == "original"
    assert not list(root.glob(".ics_*.tmp"))


def test_overwrite_false_success_without_fallback_and_native_hardlink(
    tmp_path: Path,
) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "fresh.ics"
    payload = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n"
    saved = ics_export.write_ics_file(
        payload,
        target,
        overwrite=False,
        allowed_roots=[root],
    )
    assert saved == target.resolve()
    assert saved.read_bytes() == payload.encode("utf-8")
    assert not list(root.glob(".ics_*.tmp"))


def test_overwrite_false_fallback_rejects_symlink_planted_during_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("original", encoding="utf-8")
    target = root / "raced.ics"

    def planting_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        Path(dst).symlink_to(victim)
        raise OSError(errno.EOPNOTSUPP, "simulated unsupported hard link")

    monkeypatch.setattr(ics_export.os, "link", planting_link)
    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file(
            "malicious",
            target,
            overwrite=False,
            allowed_roots=[root],
        )
    assert exc.value.code == "invalid_output_path"
    assert victim.read_text(encoding="utf-8") == "original"
    assert target.is_symlink()
    assert not list(root.glob(".ics_*.tmp"))


def test_fallback_exclusive_open_never_follows_symlink(tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_text("original", encoding="utf-8")
    src = tmp_path / "staged.tmp"
    src.write_text("replacement", encoding="utf-8")
    target = tmp_path / "link.ics"
    try:
        target.symlink_to(victim)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable on this platform")

    with pytest.raises(AppError) as exc:
        ics_export._write_new_file_without_hardlink(src, target)
    assert exc.value.code in {"file_exists", "invalid_output_path"}
    assert victim.read_text(encoding="utf-8") == "original"
    assert target.is_symlink()


def test_overwrite_false_fallback_cleans_up_partial_file_on_copy_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "partial.ics"

    def fail_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError(errno.EOPNOTSUPP, "simulated unsupported hard link")

    def failing_copy(src_fh: Any, dst_fh: Any, *args: Any, **kwargs: Any) -> None:
        dst_fh.write(b"partial")
        raise OSError(errno.ENOSPC, "simulated disk full")

    monkeypatch.setattr(ics_export.os, "link", fail_link)
    monkeypatch.setattr(ics_export.shutil, "copyfileobj", failing_copy)
    with pytest.raises(OSError) as exc:
        ics_export.write_ics_file(
            "payload",
            target,
            overwrite=False,
            allowed_roots=[root],
        )
    assert exc.value.errno == errno.ENOSPC
    assert not target.exists()
    assert not list(root.glob(".ics_*.tmp"))


def test_unrelated_hardlink_error_is_not_hidden(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "exports"
    root.mkdir()
    target = root / "io-error.ics"

    def fail_link(src: Any, dst: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError(errno.EIO, "simulated i/o error")

    monkeypatch.setattr(ics_export.os, "link", fail_link)
    with pytest.raises(OSError) as exc:
        ics_export.write_ics_file(
            "payload",
            target,
            overwrite=False,
            allowed_roots=[root],
        )
    assert exc.value.errno == errno.EIO
    assert not target.exists()
    assert not list(root.glob(".ics_*.tmp"))
