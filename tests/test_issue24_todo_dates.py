"""Issue #24 — a malformed primary deadline must not mask a usable due date."""

from icalendar import Calendar

from cityu_tronclass_mcp.ics_export import build_todos_ics


def test_todo_deadline_uses_first_parseable_value():
    text, stats = build_todos_ics(
        [
            {"id": 1, "end_time": "2026-11-30", "due_date": "2026-12-09"},
            {"id": 2, "end_time": " ", "due_date": " 2026-12-09 "},
            {"id": 3, "end_time": "bad date", "due_date": "2026-12-10T09:15:00+08:00"},
            {"id": 4, "end_time": "bad date", "due_date": " "},
        ]
    )
    assert stats["events_created"] == 3
    assert stats["skipped_without_due"] == 1
    assert [
        e.decoded("dtend").strftime("%Y-%m-%d %H:%M") for e in Calendar.from_ical(text).walk("VEVENT")
    ] == [
        "2026-11-30 23:59",
        "2026-12-09 23:59",
        "2026-12-10 09:15",
    ]
