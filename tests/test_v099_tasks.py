"""Synthesized edge cases for task selection. Live evidence is recorded separately."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from icalendar import Calendar

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.learning_tasks import get_learning_tasks, prepare_task_calendar, task_status

NOW = datetime(2026, 12, 31, 18, 0, tzinfo=UTC)  # 2027-01-01 02:00 in Macau


def client(*, todos=(), assignments=(), exams=()):
    tc = Mock()
    tc.list_todos.return_value = {"todos": list(todos)}
    tc.list_courses.return_value = {"courses": [{"id": 1, "name": "Writing"}]}
    tc.list_course_assignments.return_value = {
        "homework_activities": list(assignments),
        "meta": {"pages": 1, "total": len(assignments)},
    }
    tc.list_course_exams.return_value = {"exams": list(exams)}
    return tc


def query(tc, **kwargs):
    return get_learning_tasks(tc, now=NOW, **kwargs)


def test_phase_transition_and_cross_source_deduplication():
    shared = {"type": "homework", "title": "Essay", "end_time": "2027-01-04T03:00:00Z"}
    tc = client(
        todos=[
            {**shared, "course_id": 1, "id": 11, "activity_id": 7},
            {**shared, "course_id": 1, "id": 8},
            {**shared, "course_id": 1, "id": 9, "title": "Different"},
        ],
        assignments=[{**shared, "id": i, "submitted": False} for i in (7, 8, 9)],
        exams=[{**shared, "type": "exam", "id": 7, "submission_count": 1}],
    )
    tc.list_courses.return_value = {
        "courses": [
            {"id": 1, "start_date": "2027-01-04", "end_date": "2027-04-21", "name": "Writing"},
            {"id": 2, "start_date": "2025-01-04", "end_date": "2025-04-21"},
            {"id": 3, "start_date": "2027-01-15", "end_date": "2027-04-20"},
        ]
    }
    result = query(tc)
    tc.list_courses.assert_called_once_with(status="all")
    tc.list_course_assignments.assert_called_once_with(course_id=1, page=1, page_size=50)
    assert result["coverage"]["complete"] and result["coverage"]["outside_window_course_count"] == 2
    assert result["scope"]["start_date"] == "2027-01-01"
    assert result["scope"]["end_date"] == "2027-01-14"
    assert result["count"] == result["calendar_preview"]["events_count"] == 5
    by_key = {t["key"]: t for t in result["tasks"]}
    assert (
        by_key["assignment:1:7"]["sources"]
        == by_key["assignment:1:8"]["sources"]
        == ["list_course_assignments", "list_todos"]
    )
    assert by_key["assignment:1:9"]["title"] != by_key["todo:assignment:1:9"]["title"]
    assert by_key["exam:1:7"]["status"] == "unknown"
    assert by_key["assignment:1:7"]["status"] == "pending"
    assert by_key["assignment:1:7"]["course_url"].endswith("/course/1/content#/")


def test_same_activity_id_in_different_courses_remains_distinct():
    tc = client(assignments=[{"id": 8, "title": "Short essay"}])
    result = query(tc, course_ids=[3, 2, 3])
    tc.list_courses.assert_not_called()
    assert {t["key"] for t in result["tasks"]} == {"assignment:2:8", "assignment:3:8"}
    assert result["coverage"]["checked_course_ids"] == [3, 2]


def test_deadline_precision_unknown_status_and_invalid_times():
    data = [
        {"title": "X", "end_time": "bad date", "due_date": "2027-01-03"},
        {"title": "Bad", "end_time": "2027-02-31"},
        {"title": "Missing"},
        {"title": "After", "end_time": "2027-01-14T16:00:00Z"},
        {"title": "Before", "end_time": "2026-12-31T15:59:59z"},
        {"title": "Exact", "end_time": "2027-01-14T15:59:59z"},
        {"title": "Preferred", "end_time": "2027-01-02", "due_date": "2027-01-01"},
    ]
    tc = client(todos=data)
    result = query(tc)
    assert [t["title"] for t in result["tasks"]] == ["Preferred", "X", "Exact", "Bad", "Missing"]
    assert result["tasks"][1]["deadline_evidence"][0]["invalid"]
    assert result["tasks"][1]["due_at"] == "2027-01-03T23:59:00+08:00"
    assert result["tasks"][1]["due_precision"] == "date"
    assert result["undated_indices"] == [3, 4]
    assert result["calendar_preview"]["skipped_by_reason"] == {"invalid": 1, "missing": 1}
    assert result["calendar_preview"]["events_count"] == 3
    assert query(tc, include_undated=False)["count"] == 3
    assert query(tc, include_overdue=True)["count"] == 6
    assert query(tc, mode="todos")["count"] == len(data)
    exported = prepare_task_calendar(result)
    assert exported["summary"]["skipped_without_due"] == 2
    events = Calendar.from_ical(exported["ics_content"]).walk("VEVENT")
    assert [event.decoded("dtend").isoformat() for event in events] == [
        line["due_at"] for line in result["calendar_preview"]["included"]
    ]
    assert "23:59" in str(events[1]["description"])


def test_status_conflict_and_deadline_conflict_are_not_silently_overwritten():
    tc = client(
        todos=[
            {
                "course_id": 1,
                "type": "homework",
                "activity_id": 7,
                "submitted": True,
                "end_time": "2027-01-05",
            }
        ],
        assignments=[{"id": 7, "title": "Essay", "submitted": False, "end_time": "2027-01-07"}],
    )
    result = query(tc)
    assert result["count"] == 1
    task = result["tasks"][0]
    assert task["status"] == "unknown" and task["conflicts"] == ["submitted"]
    assert task["due_precision"] == "conflict" and task["due_at"] is None
    assert {row["raw"] for row in task["deadline_evidence"]} == {"2027-01-05", "2027-01-07"}
    assert result["calendar_preview"]["skipped_by_reason"] == {"conflict": 1}
    assert query(tc, status="pending")["count"] == 0


@pytest.mark.parametrize(
    "raw,expected",
    [
        ({"submitted": True, "is_resubmit_open": True, "score_published": True}, "submitted"),
        ({"submit_by_group": True, "submitted": True}, "unknown"),
        ({"submit_by_group": True, "submitted": False}, "unknown"),
        ({"submit_by_group": True, "completed": True}, "completed"),
        ({"submitted": "false", "is_closed": True}, "unknown"),
        ({"user_submit_count": 1, "score": 89, "completion_criterion_key": "submitted"}, "unknown"),
        ({"inter_score_map": {"id": 0}, "rubric_instance": {"id": 0}}, "unknown"),
        ({"can_make_up_homework": True}, "unknown"),
        ({"submitted": False}, "pending"),
        ({"is_completed": True}, "completed"),
        ({"completed": True, "submitted": False}, "unknown"),
        ({"submitted": True, "peer_review_pending": True}, "pending"),
    ],
)
def test_conservative_status_semantics(raw, expected):
    assert task_status([raw])["status"] == expected


def test_independent_followups_and_no_duplicate_submission_reminder():
    tc = client(
        assignments=[
            {
                "id": 33,
                "title": "Essay",
                "end_time": "2026-12-04",
                "submitted": True,
                "peer_review_pending": True,
                "peer_review_end_time": "2027-01-05",
            },
            {
                "id": 34,
                "title": "Make-up",
                "submitted": False,
                "is_closed": True,
                "end_time": "2026-12-10",
                "need_make_up": True,
                "can_make_up_homework": True,
                "make_up_closed_time": "2027-01-06",
            },
            {"id": 35, "title": "Returned", "submitted": True, "resubmit_required": True},
            {"id": 36, "title": "No action", "submitted": True},
            {"id": 37, "title": "Closed", "submitted": False, "is_closed": True},
        ]
    )
    result = query(tc, status="actionable")
    peer, makeup, returned = result["tasks"]
    assert peer["status_label"] == "已交，互評待完成"
    assert peer["due_at"].startswith("2026-12-04") and peer["actions"][0]["due_at"].startswith("2027-01-05")
    assert makeup["is_overdue"] and makeup["actions"][0]["action"] == "make_up"
    assert returned["actions"][0]["due_at"] is None
    assert result["calendar_preview"]["events_count"] == 2
    events = Calendar.from_ical(prepare_task_calendar(result)["ics_content"]).walk("VEVENT")
    assert "互評" in str(events[0]["summary"])
    assert "補交" in str(events[1]["summary"])
    assert query(tc, status="pending")["count"] == 4


def test_restricted_sources_are_not_called_or_exported_by_alias():
    tc = client(
        todos=[
            {"id": 1, "course_id": 1, "type": "quiz", "title": "hidden_exam", "end_time": "2027-01-02"},
            {"type": "urp_pending_survey", "title": "hidden_eval", "survey_url": "private"},
        ]
    )
    restricted = frozenset({"list_course_exams", "get_teaching_evaluations", "list_course_assignments"})
    result = query(tc, mode="details", disabled=restricted)
    tc.list_course_exams.assert_not_called()
    tc.list_course_assignments.assert_not_called()
    tc.get_assignment_detail.assert_not_called()
    assert result["count"] == 0 and not result["coverage"]["complete"]
    assert "hidden_" not in json.dumps(result)
    assert {g["source"] for g in result["coverage"]["gaps"]} == {
        "list_course_exams", "list_course_assignments", "list_todos"
    }
    assert "get_teaching_evaluations" not in json.dumps(result)
    tc.reset_mock()
    with pytest.raises(AppError) as err:
        query(tc, mode="todos", disabled=frozenset({"list_todos"}))
    assert err.value.code == "source_disabled"
    tc.list_todos.assert_not_called()


def test_disabled_course_discovery_and_independent_explicit_scope():
    tc = client(assignments=[{"id": 1}])
    disabled = frozenset({"list_courses", "get_assignment_detail", "list_todos"})
    result = query(tc, mode="details", course_ids=[1], disabled=disabled)
    tc.list_courses.assert_not_called()
    tc.list_todos.assert_not_called()
    tc.get_assignment_detail.assert_not_called()
    assert result["count"] == 1 and not result["coverage"]["complete"]
    assert {g["source"] for g in result["coverage"]["gaps"]} == {"list_todos", "get_assignment_detail"}


def test_pagination_overlap_missing_pages_and_other_failures_preserve_valid_tasks():
    tc = client()
    tc.list_courses.return_value = {"courses": [{"id": 1}, {"id": 2}, {"id": 3}], "complete": False}
    page = {"homework_activities": [{"id": 8}], "meta": {"pages": 2, "total": 2}}
    tc.list_course_assignments.side_effect = [
        page,
        page,
        AppError("forbidden", "do not expose this"),
        page,
        {"homework_activities": []},
    ]
    result = query(tc)
    assert result["count"] == 2
    assert not result["coverage"]["complete"]
    assert {g["reason"] for g in result["coverage"]["gaps"]} == {
        "incomplete",
        "overlap",
        "forbidden",
        "early_end",
    }
    assert "do not expose" not in json.dumps(result)


def test_pagination_honors_upstream_short_page_and_total():
    tc = client()
    tc.list_course_assignments.side_effect = [
        {"homework_activities": [{"id": p}], "meta": {"page": p, "page_size": 1, "total": 2}} for p in [1, 2]
    ]
    result = query(tc)
    assert result["count"] == 2 and result["coverage"]["complete"]
    assert tc.list_course_assignments.call_args.kwargs["page"] == 2


def test_budget_limits_and_visible_truncation():
    tc = client()
    tc.list_course_assignments.return_value = {"homework_activities": [{"id": 1}], "meta": {"pages": 99}}
    result = query(tc, course_ids=[1, 2], max_courses=1, max_pages=1, mode="details", max_details=0)
    assert result["coverage"]["unchecked_course_ids"] == [2]
    assert {gap["reason"] for gap in result["coverage"]["gaps"]} == {
        "course_limit",
        "page_limit",
        "detail_limit",
    }
    assert result["count"] == 1


def test_source_failure_does_not_become_successful_empty_feed():
    tc = client()
    tc.list_todos.side_effect = AppError("not_authenticated", "private")
    with pytest.raises(AppError) as err:
        query(tc, mode="todos")
    assert err.value.code == "not_authenticated"
    assert "private" not in str(err.value)
    tc.list_todos.side_effect = None
    tc.list_todos.return_value = {"todos": "bad"}
    with pytest.raises(AppError) as err:
        query(tc, mode="todos")
    assert err.value.code == "unexpected_upstream_schema"


def test_detail_fallback_does_not_leak_payload_or_assume_completion():
    tc = client(
        assignments=[
            {
                "title": "<b>Essay</b> https://example.invalid/grant",
                "id": 2,
                "data": {"description": "Private explanation", "reference_answer": "Private answer"},
                "submitted_status": "",
                "user_submit_count": 0,
            }
        ]
    )
    tc.get_assignment_detail.return_value = {
        "source_url": "https://tronclass.cityu.edu.mo/api/activities/2",
        "course_id": 1,
        "assignment": {
            "id": 2,
            "course_id": 1,
            "score": "Private score",
            "is_resubmit_open": True,
            "submitted": True,
            "completed": True,
            "resubmit_required": True,
        },
    }
    result = query(tc, mode="details")
    assert result["tasks"][0]["status"] == "unknown"
    assert result["tasks"][0]["sources"] == ["list_course_assignments", "get_assignment_detail"]
    assert result["coverage"]["reads"][-1]["activity_fallback"]
    assert result["tasks"][0]["requirement_digest"]
    assert all(word not in json.dumps(result) for word in ("Private", "grant", "<b>", "reference_answer"))
    tc.get_assignment_detail.return_value["assignment"].update({"course_id": 2, "submitted": True})
    result = query(tc, mode="details")
    assert result["tasks"][0]["status"] == "unknown"
    assert not result["coverage"]["complete"]


def test_exam_deadlines_separate_from_official_exam_slots():
    tc = client(
        assignments=[{"title": "Unrequested"}],
        exams=[
            {
                "id": 5,
                "title": "Quiz A",
                "start_time": "2027-01-03T11:00:00+08:00",
                "end_time": "2027-01-04",
                "limit_time": 90,
            },
            {"id": 6, "title": "Quiz B", "is_in_progress": True, "end_time": "2027-01-05"},
        ],
    )
    result = query(tc, task_type="exam")
    tc.list_course_assignments.assert_not_called()
    assert [t["time_status"] for t in result["tasks"]] == ["not_started", "open"]
    assert result["tasks"][0]["limit_time_raw"] == 90
    assert result["calendar_preview"]["events_count"] == 2
    assert "正式考試" in result["calendar_preview"]["date_convention"]


@pytest.mark.parametrize(
    "opts,code",
    [
        ({"start_date": "2027-02-29"}, "invalid_date"),
        ({"start_date": "20270101"}, "invalid_date"),
        ({"start_date": "2027-01-02", "end_date": "2027-01-01"}, "invalid_date_range"),
        ({"start_date": "9999-12-31"}, "invalid_date"),
        ({"course_ids": []}, "invalid_course_id"),
        ({"course_ids": [True]}, "invalid_course_id"),
        ({"course_ids": [-3]}, "invalid_course_id"),
        ({"max_pages": 6}, "invalid_task_budget"),
        ({"max_courses": 0}, "invalid_task_budget"),
        ({"status": "all_done"}, "invalid_task_filter"),
    ],
)
def test_invalid_request_rejected_before_traffic(opts, code):
    tc = client()
    with pytest.raises(AppError) as err:
        query(tc, **opts)
    assert err.value.code == code
    tc.list_todos.assert_not_called()


def test_preview_export_and_current_comparison(tmp_path, monkeypatch):
    target = tmp_path / "result.ics"
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    tc = client(assignments=[{"id": 1, "title": "A", "end_time": "2027-01-05"}])
    old = query(tc)
    preview = prepare_task_calendar(old, preview=True, output_path=str(target))
    assert not target.exists() and preview["selection_id"] == old["selection_id"]
    tc.list_course_assignments.return_value["homework_activities"][0]["end_time"] = "2027-01-09"
    new = query(tc)
    with pytest.raises(AppError) as err:
        prepare_task_calendar(new, expected_selection_id=old["selection_id"], output_path=str(target))
    assert err.value.code == "task_selection_changed"
    assert not target.exists()
    for expected in (old["selection_id"], new["selection_id"]):
        with pytest.raises(AppError) as err:
            prepare_task_calendar(
                new, previous_result=old, expected_selection_id=expected, output_path=str(target)
            )
        assert err.value.code == "task_selection_changed"
        assert not target.exists()
    payload = prepare_task_calendar(
        new,
        previous_result=old,
        output_path=str(target),
        extra_reminders=[60, 1440, 1440],
    )
    assert payload["comparison"]["changed_keys"] == ["assignment:1:1"]
    assert not payload["comparison"]["same_selection"]
    assert "ics_content" not in payload and payload["ics_content_omitted"]
    parsed = Calendar.from_ical(target.read_bytes())
    assert parsed.walk("VEVENT")[0].decoded("dtend").isoformat() == "2027-01-05T23:59:00+08:00"
    assert [a["trigger"].dt for a in parsed.walk("VALARM")] == [timedelta(minutes=-60), timedelta(days=-1)]
    with pytest.raises(AppError) as err:
        prepare_task_calendar(old, output_path=str(target))
    assert err.value.code == "file_exists"
    with pytest.raises(AppError) as err:
        prepare_task_calendar(old, output_path=str(tmp_path.parent / "outside.ics"))
    assert err.value.code == "disallowed_output_path"
    with pytest.raises(AppError) as err:
        prepare_task_calendar(old, extra_reminders=[10081])
    assert err.value.code == "invalid_reminder"


def test_empty_and_invalid_dates_never_overwrite_an_existing_calendar(tmp_path, monkeypatch):
    target = tmp_path / "fixture.ics"
    target.write_text("keep me")
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    result = query(client(todos=[{"id": 3, "end_time": "not a date"}]))
    preview = prepare_task_calendar(result, preview=True)
    assert preview["calendar_preview"]["skipped_by_reason"] == {"invalid": 1}
    with pytest.raises(AppError) as err:
        prepare_task_calendar(result, output_path=str(target), overwrite=True)
    assert err.value.code == "empty_calendar_events"
    assert target.read_text() == "keep me"


def test_macau_cutoff_and_opening_date_do_not_use_deadline_time():
    tc = client(
        todos=[{"title": "Before now", "end_time": "2027-01-01T01:59:59+08:00"}],
        exams=[{"title": "Today", "start_time": "2027-01-01", "end_time": "2027-01-01T02:00:00+08:00"}],
    )
    result = query(tc)
    assert result["window"]["start_at"] == "2027-01-01T02:00:00+08:00"
    assert result["window"]["end_at"].startswith("2027-01-14T23:59:59")
    assert result["count"] == 1
    task = result["tasks"][0]
    assert task["time_status"] != "not_started"
    assert task["start_at"] is None and task["start_date"] == "2027-01-01"
    assert query(tc, start_date="2027-01-01")["count"] == 2
    assert query(tc, include_overdue=True)["count"] == 2


@pytest.mark.parametrize("meta", [{"pages": "3"}, {"total": "3"}, {"has_more": True}])
def test_broken_pagination_promise_is_not_success(meta):
    tc = client()
    tc.list_course_assignments.side_effect = [
        {"homework_activities": [{"id": 1}], "meta": meta},
        {"homework_activities": []},
    ]
    result = query(tc)
    assert result["count"] == 1
    assert not result["coverage"]["complete"]
    assert result["coverage"]["gaps"][0]["reason"] == "early_end"


def test_synthetic_mcp_metrics_and_preview_selection(tmp_path, monkeypatch):
    """Compare native feeds and task selection on identical synthetic inputs."""
    import asyncio

    from cityu_tronclass_mcp.config import TRONCLASS_HOST
    from cityu_tronclass_mcp.server import build_server
    from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

    first = {"course_id": 1, "title": "A", "type": "homework", "end_time": "2027-01-04", "submitted": False}
    tc = client(
        todos=[
            {**first, "id": 101, "activity_id": 11},
            {**first, "id": 102, "title": "Done", "submitted": True},
            {**first, "id": 103, "title": "Later", "end_time": "2027-01-25"},
            {**first, "id": 104, "title": "No date", "end_time": None},
        ],
        assignments=[{**first, "id": 11}, {**first, "id": 12, "title": "B"}],
        exams=[{**first, "id": 13, "title": "C", "type": "exam"}],
    )
    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[StoredCookie(name="session", value="local_fixture", domain=TRONCLASS_HOST)],
        )
    )
    app = build_server(tronclass=tc, vault=vault)

    def call(tool, **kwargs):
        return json.loads(asyncio.run(app.call_tool(tool, kwargs)).content[0].text)

    assert call("get_capabilities")["ok"]
    result = call(
        "get_learning_tasks", course_ids=[1], status="pending", start_date="2027-01-01", end_date="2027-01-14"
    )
    assert result["ok"] and result["preview_id"]
    assert [t["title"] for t in result["tasks"]] == ["A", "B", "C", "No date"]
    assert result["calendar_preview"]["events_count"] == 3
    assert result["calendar_preview"]["skipped_by_reason"] == {"missing": 1}
    assert result["calendar_preview"]["excluded_by_filter"] == {
        "outside_date_range": 1,
        "status_submitted": 1,
    }
    exported = call("export_todos_to_ics", preview_id=result["preview_id"])
    assert exported["ok"] and exported["comparison"]["same_selection"]
    assert len(tc.method_calls) == 6
    events = Calendar.from_ical(exported["ics_content"]).walk("VEVENT")
    assert [str(e["summary"]) for e in events] == ["[DDL] A", "[DDL] B", "[DDL] C"]

    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    target = tmp_path / "preview.ics"
    tc.list_course_assignments.return_value["homework_activities"][1]["end_time"] = "2027-01-08"
    rejected = call(
        "export_todos_to_ics",
        preview_id=result["preview_id"],
        expected_selection_id=result["selection_id"],
        output_path=str(target),
    )
    assert rejected["error"]["code"] == "task_selection_changed" and not target.exists()
    exported = call("export_todos_to_ics", preview_id=result["preview_id"], output_path=str(target))
    assert exported["comparison"]["changed_keys"] == ["assignment:1:12"]
    assert Calendar.from_ical(target.read_bytes()).walk("VEVENT")[1].decoded("dtend").day == 4


@pytest.mark.parametrize(
    "row",
    [
        {"activity_type": "quiz-activity"},
        {"type": "exam_activity"},
        {"type": "assignment_activity"},
        {"type": "bulletin"},
        {"type": "discussion_activity"},
        {"is_hidden": True},
        {"deleted": True},
        {"published": False},
    ],
)
def test_hidden_or_restricted_alternate_sources_cannot_escape_via_export(row):
    tc = client(todos=[{**row, "id": 4, "course_id": 1, "title": "hidden title", "end_time": "2027-01-04"}])
    result = query(
        tc,
        mode="todos",
        disabled=frozenset(
            {"list_course_exams", "list_course_assignments", "list_announcements", "list_course_discussions"}
        ),
    )
    assert not result["tasks"] and "hidden title" not in json.dumps(result)
    assert not prepare_task_calendar(result, preview=True)["calendar_preview"]["events_count"]


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "exam"},
        {"activity_type": "quiz-activity"},
        {"type": "forum"},
        {"type": "material"},
        {"published": False},
        {"is_hidden": True},
        {"deleted": True},
        {"activity_id": 999},
        {"course_id": 2},
    ],
)
def test_detail_fallback_cannot_substitute_another_resource(payload):
    tc = client(assignments=[{"id": 7, "title": "Original"}])
    tc.get_assignment_detail.return_value = {
        "course_id": 1,
        "assignment": {"id": 7, "course_id": 1, "submitted": True, "end_time": "2027-01-04", **payload},
    }
    result = query(tc, mode="details", disabled=frozenset({"list_course_exams"}))
    (task,) = result["tasks"]
    assert task["status"] == "unknown" and task["due_at"] is None
    assert task["sources"] == ["list_course_assignments"]
    assert any(g["reason"] == "activity_mismatch" for g in result["coverage"]["gaps"])


def test_aggregate_read_budget_is_a_hard_cap():
    tc = client()
    tc.list_course_assignments.side_effect = lambda **kw: {
        "homework_activities": [{"id": kw["page"]}],
        "meta": {"pages": 5, "total": 5},
    }
    result = query(tc, course_ids=list(range(1, 21)), max_courses=20, max_pages=5)
    coverage = result["coverage"]
    assert coverage["source_call_count"] == coverage["source_call_budget"] == len(tc.method_calls)
    assert coverage["unchecked_course_ids"] and not coverage["complete"]
    assert "budget_exhausted" in {g["reason"] for g in coverage["gaps"]}


def test_custom_and_personal_timetables_support_deduplicated_start_alarms():
    from cityu_tronclass_mcp.ics_export import CourseMeeting, build_sessions_ics, build_timetable_ics
    from cityu_tronclass_mcp.urp_timetable import TimetableSession

    session = TimetableSession(
        course_name="Reading",
        date="2027-01-04",
        weekday=1,
        start_time="10:00",
        end_time="11:00",
    )
    meeting = CourseMeeting(course_name="Reading", weekday=1, start_time="10:00", end_time="11:00", weeks=[1])
    for builder, args in [
        (build_sessions_ics, ([session],)),
        (build_timetable_ics, ([meeting], "2027-01-04")),
    ]:
        old, _ = builder(*args)
        current, summary = builder(*args, extra_reminders=[15, 60, 60, 1440])
        assert summary["extra_reminders"] == [60, 1440]
        cal = Calendar.from_ical(current)
        assert cal.walk("VEVENT")[0]["uid"] == Calendar.from_ical(old).walk("VEVENT")[0]["uid"]
        alarms = cal.walk("VALARM")
        assert [alarm["trigger"].dt for alarm in alarms] == [timedelta(minutes=-v) for v in (15, 60, 1440)]
        assert all(alarm["trigger"].params.get("RELATED", "START") == "START" for alarm in alarms)
        zero, _ = builder(*args, reminder_minutes=0, extra_reminders=[60])
        assert len(Calendar.from_ical(zero).walk("VALARM")) == 1
        for invalid in ([0], [-1], [10081], [True], [1, 2, 3, 4, 5]):
            with pytest.raises(AppError) as error:
                builder(*args, extra_reminders=invalid)
            assert error.value.code == "invalid_reminder"


def test_session_uid_observations_do_not_imply_calendar_client_updates():
    from cityu_tronclass_mcp.ics_export import build_sessions_ics
    from cityu_tronclass_mcp.urp_timetable import TimetableSession

    row = {
        "date": "2027-01-04",
        "weekday": 1,
        "course_name": "Reading",
        "start_time": "10:00",
        "end_time": "11:00",
    }

    def uid(**changes):
        text, _ = build_sessions_ics([TimetableSession(**{**row, **changes})], include_cancelled=True)
        return str(Calendar.from_ical(text).walk("VEVENT")[0]["uid"])

    assert uid() == uid(location="R2")
    assert uid() != uid(start_time="10:15")
    assert uid() != uid(is_cancelled=True)
    with pytest.raises(AppError) as exc:
        build_sessions_ics([TimetableSession(**row, is_cancelled=True)])
    assert exc.value.code == "empty_calendar_events"


def test_untrusted_title_and_course_text_are_sanitized_before_preview_and_ics():
    fixture = "person@example.invalid /downloads/shouldnotrelay token=testonly F1234567"
    tc = client(
        todos=[
            {
                "id": 8,
                "type": "F1234567",
                "title": fixture,
                "course_id": 1,
                "course_name": fixture,
                "end_time": "2027-01-06",
            }
        ]
    )
    result = query(tc, mode="todos")
    preview = prepare_task_calendar(result, preview=True)
    event = Calendar.from_ical(prepare_task_calendar(result)["ics_content"]).walk("VEVENT")[0]
    for leaked in ("person@example.invalid", "shouldnotrelay", "testonly", "F1234567"):
        assert leaked not in json.dumps(preview)
        assert leaked not in str(event["summary"])
        assert leaked not in str(event["description"])


def test_basic_course_titles_survive_auth_header_redaction():
    tc = client(
        todos=[
            {
                "course_name": "BASIC 2-DIMENSIONAL DESIGN",
                "title": "Basic English Authorization: Basic samplevalue",
                "end_time": "2027-01-02",
            }
        ]
    )
    result = query(tc, mode="todos")
    event = Calendar.from_ical(prepare_task_calendar(result)["ics_content"]).walk("VEVENT")[0]
    text = str(event["summary"])
    assert "BASIC 2-DIMENSIONAL DESIGN" in text
    assert "Basic English" in text
    assert "samplevalue" not in text
