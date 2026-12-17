"""Tests for RFC 5545 (.ics) timetable and todo calendar export."""

from __future__ import annotations

from pathlib import Path

from icalendar import Calendar

from cityu_tronclass_mcp.ics_export import CourseMeeting, build_timetable_ics, build_todos_ics, write_ics_file


def test_build_timetable_ics_and_holiday_exclusion(tmp_path: Path) -> None:
    meetings = [
        CourseMeeting(
            course_name="AI Systems",
            course_code="CS301",
            weekday=1,
            start_time="09:00",
            end_time="11:30",
            weeks=[1, 2, 3],
            location="L203",
            instructor="Prof. Chan",
        )
    ]
    # Week 1 Monday: 2026-09-07; Week 2 Monday: 2026-09-14 (excluded); Week 3 Monday: 2026-09-21
    ics_text, summary = build_timetable_ics(
        meetings,
        semester_start_date="2026-09-07",
        exclude_dates=["2026-09-14"],
        reminder_minutes=15,
    )
    assert summary["events_created"] == 2
    assert summary["skipped_holidays_count"] == 1
    assert "\r\n" in ics_text

    parsed = Calendar.from_ical(ics_text)
    events = [comp for comp in parsed.walk() if comp.name == "VEVENT"]
    assert len(events) == 2
    assert str(events[0].get("SUMMARY")) == "[CS301] AI Systems"
    assert str(events[0].get("LOCATION")) == "L203"
    alarms = [comp for comp in parsed.walk() if comp.name == "VALARM"]
    assert len(alarms) == 2

    out = write_ics_file(ics_text, tmp_path / "out" / "timetable.ics")
    assert out.exists()


def test_build_todos_ics() -> None:
    todos = [
        {
            "id": 101,
            "course_id": 55,
            "course_name": "Data Mining",
            "title": "Lab 1 Report",
            "type": "homework",
            "end_time": "2026-10-15T23:59:00Z",
        },
        {
            "id": 102,
            "title": "No deadline task",
            "end_time": None,
        },
    ]
    ics_text, summary = build_todos_ics(todos, reminder_minutes=60)
    assert summary["events_created"] == 1
    assert summary["skipped_without_due"] == 1

    parsed = Calendar.from_ical(ics_text)
    events = [comp for comp in parsed.walk() if comp.name == "VEVENT"]
    assert len(events) == 1
    assert "[DDL] Data Mining - Lab 1 Report" in str(events[0].get("SUMMARY"))
