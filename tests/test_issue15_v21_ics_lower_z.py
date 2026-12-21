"""Regression tests for Issue #15 V-21: RFC 3339 lowercase `z` deadlines in ICS export."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from icalendar import Calendar

from cityu_tronclass_mcp import ics_export
from cityu_tronclass_mcp.config import DEFAULT_TIMEZONE


def _components(ics_text: str, name: str) -> list[Any]:
    parsed = Calendar.from_ical(ics_text)
    return [component for component in parsed.walk() if component.name == name]


@pytest.mark.parametrize(
    "raw",
    [
        "2026-10-01T15:59:00Z",
        "2026-10-01T15:59:00z",
        " 2026-10-01T15:59:00z ",
        "2026-10-01T15:59:00.000z",
    ],
)
def test_v21_parse_iso_datetime_accepts_upper_and_lower_z(raw: str) -> None:
    tz = ZoneInfo(DEFAULT_TIMEZONE)
    parsed = ics_export._parse_iso_datetime(raw, tz)
    assert parsed == datetime(2026, 10, 1, 23, 59, tzinfo=tz)
    assert parsed is not None
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(hours=8)


def test_v21_lower_and_upper_z_produce_identical_result() -> None:
    tz = ZoneInfo(DEFAULT_TIMEZONE)
    upper = ics_export._parse_iso_datetime("2026-10-01T15:59:00Z", tz)
    lower = ics_export._parse_iso_datetime("2026-10-01T15:59:00z", tz)
    assert lower is not None
    assert lower == upper


def test_v21_existing_datetime_parsing_semantics_unchanged() -> None:
    tz = ZoneInfo(DEFAULT_TIMEZONE)

    # Pure date stays 23:59 in the local timezone.
    pure = ics_export._parse_iso_datetime("2026-10-01", tz)
    assert pure == datetime(2026, 10, 1, 23, 59, tzinfo=tz)

    # Naive datetime is interpreted in the local timezone.
    naive = ics_export._parse_iso_datetime("2026-10-01T09:30:00", tz)
    assert naive == datetime(2026, 10, 1, 9, 30, tzinfo=tz)

    # Aware datetimes with explicit offsets are converted into the local timezone.
    offset = ics_export._parse_iso_datetime("2026-10-01T15:59:00+00:00", tz)
    assert offset == datetime(2026, 10, 1, 23, 59, tzinfo=tz)
    other_offset = ics_export._parse_iso_datetime("2026-10-01T15:59:00-04:00", tz)
    assert other_offset == datetime(2026, 10, 2, 3, 59, tzinfo=tz)

    # Invalid inputs still return None.
    for invalid in (
        "",
        "   ",
        "not-a-date",
        "2026-13-40",
        "2026-10-01T25:61:00z",
        "2026-10-01T15:59:00zz",
        "z",
    ):
        assert ics_export._parse_iso_datetime(invalid, tz) is None


def test_v21_build_todos_ics_keeps_lowercase_z_deadline_and_reminder() -> None:
    todos = [
        {
            "id": 1,
            "course_id": 11,
            "course_name": "Data Mining",
            "title": "Lab 1 Report",
            "type": "homework",
            "end_time": "2026-10-01T15:59:00z",
        },
        {
            "id": 2,
            "course_name": "Networks",
            "title": "Quiz",
            "end_time": "2026-10-02T12:00:00+08:00",
        },
        {
            "id": 3,
            "title": "Pure date task",
            "due_date": "2026-10-03",
        },
        {
            "id": 4,
            "title": "No deadline task",
            "end_time": None,
        },
    ]
    ics_text, summary = ics_export.build_todos_ics(todos, reminder_minutes=60)
    assert summary["todos_input_count"] == 4
    assert summary["events_created"] == 3
    assert summary["skipped_without_due"] == 1

    due = datetime(2026, 10, 1, 23, 59, tzinfo=timezone(timedelta(hours=8)))
    events = _components(ics_text, "VEVENT")
    assert len(events) == 3
    lab_event = next(
        event for event in events if "Lab 1 Report" in str(event.get("SUMMARY"))
    )
    assert lab_event.get("DTEND").dt == due
    assert lab_event.get("DTSTART").dt == due - timedelta(minutes=30)

    alarms = _components(ics_text, "VALARM")
    assert len(alarms) == 3
    for alarm in alarms:
        trigger = alarm.get("TRIGGER")
        assert trigger.dt == timedelta(minutes=-60)
        assert str(trigger.params["RELATED"]).upper() == "END"


def test_v21_build_todos_ics_all_lowercase_z_only() -> None:
    ics_text, summary = ics_export.build_todos_ics(
        [{"id": 9, "title": "Only task", "end_time": "2026-10-01T15:59:00z"}],
        reminder_minutes=0,
    )
    assert summary["events_created"] == 1
    assert summary["skipped_without_due"] == 0
    assert _components(ics_text, "VALARM") == []
    event = _components(ics_text, "VEVENT")[0]
    assert event.get("DTEND").dt == datetime(
        2026, 10, 1, 23, 59, tzinfo=timezone(timedelta(hours=8))
    )
