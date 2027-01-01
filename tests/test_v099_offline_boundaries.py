"""Offline regressions for local validation, source policy and archived implementations."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import Mock

import pytest
from icalendar import Calendar
from retained.clients import TronClassClient as RetainedTopics
from retained.clients import UrpServicesClient as RetainedServices

from cityu_tronclass_mcp import server
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.ics_export import build_sessions_ics, build_todos_ics
from cityu_tronclass_mcp.urp_timetable import TimetableSession


def _call(app, name, **args):
    result = asyncio.run(app.call_tool(name, args))
    value = json.loads(result.content[0].text)
    assert result.is_error == (not value["ok"])
    return value


def _stop(*args, **kwargs):
    pytest.fail("Unexpected service, storage or transport call")


@pytest.mark.parametrize(
    ("filters", "code"),
    [
        ({"start_date": "2027-02-29"}, "invalid_date"),
        ({"end_date": "20270103"}, "invalid_date"),
        ({"start_date": "2027-01-03", "end_date": "2027-01-02"}, "invalid_date_range"),
        ({"event_type": "unknown"}, "invalid_event_type"),
    ],
)
def test_calendar_validates_filters_before_fetch(monkeypatch, filters, code):
    monkeypatch.setattr(server, "read_calendar_pdf", _stop)
    app = server.build_server()
    assert _call(app, "read_academic_calendar", **filters)["error"]["code"] == code
    disabled = server.build_server(disabled_tools=["list_academic_calendars"])
    assert _call(disabled, "read_academic_calendar", **filters)["error"]["code"] == "tool_disabled"


@pytest.mark.parametrize(("weeks", "end"), [([1], "24:00"), ([2], "23:45"), ([1, 2], "23:45")])
def test_expansion_beyond_supported_dates_keeps_existing_file(tmp_path, monkeypatch, weeks, end):
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    target = tmp_path / "boundary.ics"
    target.write_bytes(b"original")
    result = _call(
        server.build_server(), "export_timetable_to_ics",
        semester_start_date="9999-12-31", output_path=str(target), overwrite=True,
        meetings=[{"course_name": "Lab", "weekday": 5, "weeks": weeks, "start_time": "23:30", "end_time": end}],
    )
    assert target.read_bytes() == b"original"
    assert not list(tmp_path.glob(".ics_*.tmp"))
    assert result["error"]["code"] == "invalid_date"


def test_bad_midnight_session_does_not_drop_neighbor():
    row = TimetableSession(date="9999-12-31", weekday=5, start_time="22:00", end_time="24:00", course_name="Lab")
    text, counts = build_sessions_ics([row, row.model_copy(update={"date": "2027-01-01"})])
    events = Calendar.from_ical(text).walk("VEVENT")
    assert len(events) == counts["skipped_invalid_time_count"] == 1
    assert events[0].decoded("dtend").date().isoformat() == "2027-01-02"


@pytest.mark.parametrize("stamp", ["0001-01-01T00:05", "9999-12-31T23:59:59Z"])
def test_bad_due_date_does_not_drop_neighbor(stamp):
    text, counts = build_todos_ics([
        {"id": 1, "title": "Overflow", "due_date": stamp},
        {"id": 2, "title": "Expected", "due_date": "2027-01-01"},
    ])
    events = Calendar.from_ical(text).walk("VEVENT")
    assert len(events) == counts["skipped_without_due"] == 1
    assert "Expected" in str(events[0]["SUMMARY"])


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("get_discussion_topic", {"topic_id": 1}),
        ("get_graduation_document_download_link", {"document": "GradCert"}),
        ("get_teaching_evaluations", {}),
        ("search_thesis_base", {"query": "example"}),
        ("book_seminar_room", {
            "campus": "taipa", "date": "2027-01-04", "start_time": "09:00", "end_time": "10:00",
            "room_id": "TEST", "submit": False,
        }),
    ],
)
def test_retained_clients_require_mock_transport_before_access(monkeypatch, name, args):
    monkeypatch.setattr(TronClassHttpClient, "get_json", _stop)
    monkeypatch.setattr(RetainedServices, "_session_client", _stop)
    monkeypatch.setattr(RetainedServices, "_load_record", _stop)
    monkeypatch.setattr(RetainedServices, "_graduation_owner", _stop)
    client = RetainedTopics(TronClassHttpClient()) if name == "get_discussion_topic" else RetainedServices()
    with pytest.raises(AssertionError, match="requires a mock transport"):
        getattr(client, name)(**args)


@pytest.mark.parametrize("primary", ["resource", "homework", "exam"])
@pytest.mark.parametrize("hidden_first", [True, False])
@pytest.mark.parametrize("tool", ["list_course_materials", "list_todos", "list_course_files", "get_learning_tasks"])
def test_both_activity_fields_must_be_checked(primary, hidden_first, tool):
    hidden = "Urp-Pending-Survey"
    row = {
        "course_id": 7, "id": 1, "activity_id": 1,
        "type": hidden if hidden_first else primary,
        "activity_type": primary if hidden_first else hidden,
        "title": "WITHHELD-SYNTHETIC", "uploads": [{"id": 123, "name": "WITHHELD-SYNTHETIC.pdf"}],
    }
    tc = Mock()
    tc.list_todos.return_value = {"ok": True, "count": 1, "todos": [row], "complete": True}
    tc.list_course_materials.return_value = {"ok": True, "count": 1, "activities": [row], "complete": True}
    tc.get_course_modules.return_value = {"ok": True, "modules": [], "complete": True}
    args = {"course_id": 7} if tool.startswith("list_course_") else {}
    if tool == "get_learning_tasks":
        args = {"mode": "todos", "course_ids": [7]}
    # Keep this a feed test. No owner or stored preview is needed.
    app = server.build_server(tronclass=tc, disabled_tools=["export_todos_to_ics"])
    result = _call(app, tool, **args)
    assert result["ok"] and "WITHHELD-SYNTHETIC" not in str(result)
    assert "get_teaching_evaluations" not in str(result)
    if tool == "get_learning_tasks":
        assert result["coverage"]["gaps"] and not result["coverage"]["complete"]
    else:
        assert result["policy_filtered"] and not result["complete"]
        assert result.get("count", result.get("file_count")) == 0
    assert row["title"] == "WITHHELD-SYNTHETIC"


@pytest.mark.parametrize("output", ["wrong.txt", "invalid\x00path.ics", "already.ics"])
def test_todo_export_rejects_bad_target_before_reading_courses(monkeypatch, tmp_path, output):
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    existing = tmp_path / "already.ics"
    existing.write_bytes(b"existing user file")
    tc = Mock()
    tc.list_todos.side_effect = _stop
    app = server.build_server(tronclass=tc)
    failed = _call(app, "export_todos_to_ics", output_path=str(tmp_path / output))
    expected = "file_exists" if output == "already.ics" else "invalid_output_path"
    assert failed["error"]["code"] == expected
    assert not tc.method_calls and existing.read_bytes() == b"existing user file"


def test_todo_preview_ignores_output_and_file_created_during_refresh_is_preserved(monkeypatch, tmp_path):
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    target = tmp_path / "taken.ics"
    tc = Mock()
    rows = {"ok": True, "todos": [{"id": 7, "title": "Task", "due_date": "2027-01-01"}]}
    tc.list_todos.return_value = rows
    app = server.build_server(tronclass=tc)
    preview = _call(app, "export_todos_to_ics", output_path=str(tmp_path / "unused.txt"), preview=True)
    assert preview["ok"] and preview["output_path"] is None and not (tmp_path / "unused.txt").exists()

    def refresh():
        target.write_bytes(b"another writer")
        return rows

    tc.list_todos.side_effect = refresh
    response = _call(app, "export_todos_to_ics", output_path=str(target))
    assert response["error"]["code"] == "file_exists"
    assert target.read_bytes() == b"another writer"
