"""MCP contracts with isolated local storage and synthetic source payloads."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import Mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from cityu_tronclass_mcp.changes import ChangeStore
from cityu_tronclass_mcp.config import TRONCLASS_HOST, URP_HOST
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


@pytest.fixture
def profile():
    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="test",
            login_lineage_id="fixture",
            cookies=[
                StoredCookie(name="session", domain=h, value="fixture") for h in (TRONCLASS_HOST, URP_HOST)
            ],
        )
    )
    return vault, Mock(), Mock()


def _server(dependencies, **kwargs):
    vault, tc, urp = dependencies
    return build_server(vault=vault, tronclass=tc, urp_services=urp, urp_client=urp, **kwargs)


def _call(app, source, action="check", **kwargs) -> dict[str, Any]:
    result = asyncio.run(app.call_tool("get_changes", {"source": source, "action": action, **kwargs}))
    return json.loads(result.content[0].text)


def _decrypted(vault):
    with vault.change_session() as session:
        return session.cipher.decrypt(vault.changes_file.read_bytes()).decode()


@pytest.mark.parametrize(
    ("source", "params", "tool"),
    [
        ("tasks", {"course_ids": [7]}, "get_learning_tasks"),
        ("timetable", {}, "get_my_timetable"),
        ("materials", {"course_ids": [7]}, "list_course_files"),
        ("materials", {"course_ids": [7]}, "get_course_modules"),
        ("announcements", {"course_ids": [0]}, "list_announcements"),
        ("announcements", {"course_ids": [7]}, "search_course_content"),
        ("attendance", {"course_ids": [7]}, "get_course_attendance"),
        ("grades", {}, "get_academic_records"),
        ("selection_list", {}, "get_course_selection_list"),
        ("selection", {}, "get_course_selection_announcement"),
        ("applications", {}, "list_my_service_applications"),
        ("evaluations", {}, "get_teaching_evaluations"),
    ],
)
def test_explicit_disable_never_calls_underlying_tools(profile, source, params, tool):
    vault, tc, urp = profile
    app = _server(profile, disabled_tools=[tool])
    if source == "evaluations":
        # This source no longer exists in the public argument model, even
        # when upgrading with the old explicit deny list.
        with pytest.raises(ToolError, match="literal_error"):
            _call(app, source, **params)
    else:
        response = _call(app, source, **params)
        assert not response["ok"] and response["error"]["code"] == "tool_disabled"
    assert not tc.method_calls and not urp.method_calls
    assert not vault.changes_file.exists()


def test_minimal_prevents_comparison_against_full_grade_history(profile):
    vault, tc, urp = profile
    app = _server(profile)
    urp.get_academic_records.return_value = _grades("A", "passed")
    assert _call(app, "grades")["state"] == "baseline_created"
    before = vault.changes_file.read_bytes()
    limited = _server(profile, profile="minimal")
    for source in ("grades", "selection_list", "applications", "attendance"):
        params = {"course_ids": [7]} if source == "attendance" else {}
        response = _call(limited, source, **params)
        assert response["error"]["code"] == "tool_disabled"
        assert "ART9" not in str(response)
    assert vault.changes_file.read_bytes() == before
    assert _call(limited, "grades", "clear")["state"] == "cleared"
    assert "ART9" not in _decrypted(vault)
    assert len(urp.method_calls) == 1 and not tc.method_calls


@pytest.mark.parametrize(
    ("source", "action", "params"),
    [
        ("tasks", "check", {}),
        ("applications", "check", {"course_ids": [1]}),
        ("applications", "check", {"start_date": "2027-01-01"}),
        ("grades", "check", {"semester": "2"}),
        ("selection", "clear", {"week_number": 2}),
        ("materials", "clear", {"course_ids": [1]}),
        ("timetable", "check", {"start_date": "2027-01-01", "week_number": 2}),
        ("attendance", "check", {"course_ids": [1, 2]}),
        ("attendance", "check", {"course_ids": [0]}),
        ("tasks", "check", {"course_ids": list(range(1, 10))}),
    ],
)
def test_invalid_scope_does_not_fetch_or_write(profile, source, action, params):
    vault, tc, urp = profile
    assert _call(_server(profile), source, action, **params)["error"]["code"] == "invalid_scope"
    assert not vault.changes_file.exists() and not tc.method_calls and not urp.method_calls


def _grades(grade, state):
    row = {
        "course_code": "ART9",
        "grade": grade,
        "grade_status": state,
        "gpa": 3.271,
        "remark": "excluded text",
        "course_name": "hidden course title",
    }
    return {
        "ok": True,
        "coverage": {"complete": True, "skipped_rows": 0, "empty_semesters": 0},
        "semester_count": 1,
        "course_count": 1,
        "semesters": [{"semester": "2026/S2", "course_count": 1, "courses": [row]}],
    }


def test_grade_revisions_are_detected_without_caching_marks_or_gpa(profile):
    vault, _, urp = profile
    app = _server(profile)
    urp.get_academic_records.return_value = _grades("--", "pending")
    assert _call(app, "grades")["observed_count"] == 1
    urp.get_academic_records.return_value = _grades("A-", "passed")
    (new,) = _call(app, "grades")["changes"]
    assert new["old"]["visibility"] == "pending" and new["new"]["visibility"] == "grade_visible"
    urp.get_academic_records.return_value = _grades("B+", "passed")
    (revised,) = _call(app, "grades")["changes"]
    assert revised["fields"] == ["grade_text"]
    assert _call(app, "grades")["change_count"] == 0
    for raw in ("3.271", "B+", "A-", "excluded text", "hidden course title", "passed", "gpa"):
        assert raw not in _decrypted(vault) and raw not in str(new) and raw not in str(revised)
    assert "_grade_text" not in str(revised)
    before = vault.changes_file.read_bytes()
    duplicate = _grades("P", "passed")
    duplicate["course_count"] = duplicate["semesters"][0]["course_count"] = 2
    duplicate["semesters"][0]["courses"] *= 2
    urp.get_academic_records.return_value = duplicate
    assert _call(app, "grades")["reason"] == "ambiguous_id"
    assert vault.changes_file.read_bytes() == before


def test_selection_phase_and_selection_list_are_distinct_term_scopes(profile):
    vault, _, urp = profile
    app = _server(profile)
    phase = {
        "ok": True,
        "selection_id": 2,
        "academic_year": 2026,
        "semester_code": "20",
        "step_no": 1,
        "step_title": "Preview",
        "step_status": "ongoing",
        "targets": [{"target_name": "Visible cohort"}],
        "step_announcement": "private contents",
    }
    urp.get_course_selection_announcement.return_value = phase
    assert _call(app, "selection")["state"] == "baseline_created"
    phase["step_no"] = 2
    phase["targets"] = []
    (diff,) = _call(app, "selection")["changes"]
    assert diff["fields"] == ["step_no", "targets"] and diff["new"]["step_no"] == 2
    phase["semester_code"] = "30"
    assert _call(app, "selection")["state"] == "baseline_created"
    current = {
        "ok": True,
        "complete": True,
        "skipped_rows": 0,
        "academic_year": "2026",
        "semester_code": "10:20",
        "course_count": 1,
        "courses": [
            {
                "course_code": "A1",
                "course_name": "Design",
                "classroom": "B101",
                "instructor": "excluded person",
                "schedule_text": "private schedule",
            }
        ],
    }
    urp.get_course_selection_list.return_value = current
    assert _call(app, "selection_list")["state"] == "baseline_created"
    current["courses"][0]["classroom"] = "B102"
    (diff,) = _call(app, "selection_list")["changes"]
    assert diff["fields"] == ["classroom"] and diff["old"]["classroom"] == "B101"
    for raw in ("private contents", "excluded person", "private schedule", "Visible cohort"):
        assert raw not in _decrypted(vault)
    current.pop("academic_year")
    assert _call(app, "selection_list")["state"] == "incomplete"
    assert _call(app, "selection", action="clear")["cleared_scopes"] == 2
    assert "A1" in _decrypted(vault)


@pytest.mark.parametrize(
    ("source", "partial"),
    [
        ("grades", {"coverage": {"complete": False}}),
        ("grades", {"coverage": {"complete": True, "skipped_rows": 1}}),
        ("grades", {"coverage": {"complete": True, "empty_semesters": 1}}),
        (
            "grades",
            {"course_count": 0, "semesters": [{"semester": "2026/S2", "course_count": 0, "courses": []}]},
        ),
        ("selection_list", {"complete": False}),
        ("selection_list", {"skipped_rows": 1}),
        ("selection_list", {"course_count": 0, "courses": []}),
    ],
)
def test_partial_academic_table_never_replaces_a_complete_observation(profile, source, partial):
    vault, _, urp = profile
    app = _server(profile)
    if source == "grades":
        reader = urp.get_academic_records
        valid = _grades("A", "passed")
    else:
        reader = urp.get_course_selection_list
        valid = {
            "ok": True,
            "complete": True,
            "academic_year": "2026",
            "semester_code": "10:20",
            "course_count": 1,
            "courses": [{"course_code": "A1"}],
        }
    reader.side_effect = [valid, valid | partial, valid]
    assert _call(app, source)["state"] == "baseline_created"
    baseline = vault.changes_file.read_bytes()
    missing = _call(app, source)
    assert missing["state"] == "incomplete" and missing["change_count"] is None
    assert not missing["baseline_updated"] and vault.changes_file.read_bytes() == baseline
    assert _call(app, source)["state"] == "compared"


def test_archived_evaluations_compare_counts_without_inventing_completion(profile, monkeypatch):
    from cityu_tronclass_mcp.changes import _SOURCES

    # Preserve the old local projection regression using only fixture data.
    assert "evaluations" not in _SOURCES
    monkeypatch.setitem(_SOURCES, "evaluations", ("fixture_only", URP_HOST))
    vault, _, urp = profile
    store = ChangeStore(vault)
    urp.get_teaching_evaluations.return_value = {
        "ok": True,
        "pending": [{"name": "Not retained"}],
        "pending_count": 1,
        "history_available": False,
        "completed_count": 0,
    }
    assert store.observe("evaluations", scope={}, fetch=urp.get_teaching_evaluations)["observed_count"] == 1
    urp.get_teaching_evaluations.return_value.update(pending=[], pending_count=0)
    diff = store.observe("evaluations", scope={}, fetch=urp.get_teaching_evaluations)
    assert diff["observed_count"] == 0
    assert diff["changes"][0]["new"] == {"pending_count": 0}
    assert "不能證明已完成" in diff["note"]
    assert "Not retained" not in _decrypted(vault) and "completed" not in _decrypted(vault)


def test_attendance_omits_medical_details_and_rejects_partial_results(profile):
    vault, tc, _ = profile
    app = _server(profile)
    row = {
        "rollcall_id": 900,
        "rollcall_time": "2027-01-09T10:00:00Z",
        "counted": True,
        "status": "on_sick_leave",
        "student_status": "on_leave",
        "student_status_detail": "private detail",
    }
    report = {
        "ok": True,
        "course_id": 7,
        "total_record_count": 1,
        "records": [row],
        "coverage": {"complete": True, "gaps": []},
    }
    tc.get_course_attendance.return_value = report
    assert _call(app, "attendance", course_ids=[7])["state"] == "baseline_created"
    assert "sick" not in _decrypted(vault) and "private detail" not in _decrypted(vault)
    raw = vault.changes_file.read_bytes()
    report["coverage"]["complete"] = False
    assert _call(app, "attendance", course_ids=[7])["state"] == "incomplete"
    assert vault.changes_file.read_bytes() == raw
    report["coverage"]["complete"] = True
    row.update(status="on_call_fine", student_status="on_call")
    (diff,) = _call(app, "attendance", course_ids=[7])["changes"]
    assert diff["old"]["status"] == "on_leave" and diff["new"]["status"] == "on_call_fine"
    assert "sick" not in str(diff)


@pytest.mark.parametrize(
    ("pages", "score", "missing"),
    [
        ([{}], {}, ["unknown_pagination"]),
        ([{}], {"rollcall_times": 1}, []),
        ([{}], {"rollcall_times": 2}, ["rollcall_times_mismatch"]),
        ([{"total": 1}], {"rollcall_count": 0}, ["score_count_mismatch"]),
        ([{"total": 1}], {"rollcall_count": 2}, ["score_count_mismatch"]),
        ([{"pages": 1, "page": 2}], {}, ["wrong_page"]),
        ([{"pages": 1, "has_more": True}], {}, ["unread_pages"]),
        ([{"pages": 1, "pagination": {"nextPage": 2}}], {}, ["unread_pages"]),
        ([{"pages": 1, "meta": {"total": 2}}], {}, ["inconsistent_total"]),
        ([{"pages": 1, "meta": {"totalPages": 2}}], {}, ["inconsistent_pages"]),
        ([{"meta": {"total": 1, "truncated": True}}], {}, ["truncated"]),
        ([{"pagination": {"totalCount": "1", "hasMore": False}}], {}, []),
        ([{"pages": 1, "total": 3}], {}, ["inconsistent_total"]),
        ([{"pages": 2}, {"pages": 2, "rollcalls": []}], {}, ["early_empty_page"]),
        ([{"pages": 2}, {"pages": 2}], {}, ["repeated_page"]),
        ([{"pages": 4, "total": 1}], {}, ["unread_pages"]),
        ([{"pages": 1, "rollcalls": [{"scored": True}]}], {}, ["missing_id"]),
    ],
)
def test_attendance_coverage_is_explicit_and_preserves_legacy_calculations(pages, score, missing):
    http = Mock()
    http.get_json.side_effect = [
        (score, ""),
        ({}, ""),
        *(({"rollcalls": [{"rollcall_id": 1, "scored": True}], **page}, "") for page in pages),
    ]
    tc = TronClassClient(http)
    tc._get_internal_user_id = Mock(return_value="placeholder")
    result = tc.get_course_attendance(7)
    assert result["coverage"]["complete"] == (not missing)
    assert result["coverage"]["gaps"] == missing
    assert result["total_record_count"] == 1
    assert result["attendance_rate_display"] == "100.0%"


def test_attendance_follows_intermediate_page_before_accepting_coverage():
    http = Mock()
    http.get_json.side_effect = [
        ({"rollcall_count": 2, "rollcall_times": 2}, ""),
        ({}, ""),
        *(
            (
                {
                    "rollcalls": [{"rollcall_id": i, "scored": True}],
                    "pages": 2,
                    "meta": {"has_more": i < 2, "page": i, "total": 2},
                },
                "",
            )
            for i in (1, 2)
        ),
    ]
    tc = TronClassClient(http)
    tc._get_internal_user_id = Mock(return_value="placeholder")
    result = tc.get_course_attendance(7)
    assert result["coverage"]["complete"] and not result["coverage"]["gaps"]
    assert result["total_record_count"] == 2 and result["denominator"] == 2


def test_minimal_tasks_are_scoped_to_assignments_with_no_exam_or_survey_leak(profile):
    vault, tc, _ = profile
    app = _server(profile, profile="minimal")
    tc.list_todos.return_value = {
        "ok": True,
        "todos": [
            {"type": "exam", "course_id": 7, "id": 3, "title": "Hidden quiz"},
            {"type": "urp_pending_survey", "course_id": 7, "id": 4, "title": "Hidden survey"},
        ],
    }
    assignment = {"type": "homework", "course_id": 7, "id": 5, "title": "Visible task"}
    tc.list_course_assignments.return_value = {
        "ok": True,
        "homework_activities": [assignment],
        "meta": {"total": 1},
    }
    created = _call(app, "tasks", course_ids=[7])
    assert created["state"] == "baseline_created"
    assert created["observed_count"] == 1 and created["scope"]["task_type"] == "assignment"
    assert "僅比較作業" in created["scope_note"]
    assert "Hidden" not in _decrypted(vault)
    assignment["title"] = "Revised task"
    tc.list_todos.return_value["todos"][0]["title"] = "Hidden revision"
    compared = _call(app, "tasks", course_ids=[7], task_type="assignment")
    assert compared["changes"][0]["new"]["title"] == "Revised task"
    assert compared["change_count"] == 1 and "Hidden" not in str(compared)
    denied = _call(app, "tasks", course_ids=[7], task_type="exam")
    assert denied["error"]["code"] == "tool_disabled"
    tc.list_course_exams.assert_not_called()
    assert _call(app, "tasks", action="clear", task_type="assignment")["error"]["code"] == "invalid_scope"
    assert _call(app, "attendance", course_ids=[7], task_type="exam")["error"]["code"] == "invalid_scope"


def test_task_type_filters_and_sources_have_independent_baselines(profile):
    vault, tc, _ = profile
    app = _server(profile)
    tc.list_todos.return_value = {"ok": True, "todos": []}
    tc.list_course_assignments.return_value = {"ok": True, "homework_activities": []}
    tc.list_course_exams.return_value = {
        "ok": True,
        "exams": [{"type": "exam", "course_id": 7, "id": 9, "title": "Timed quiz"}],
    }
    for kind in ("all", "exam", "assignment"):
        result = _call(app, "tasks", course_ids=[7], task_type=kind)
        assert result["state"] == "baseline_created" and result["scope"]["task_type"] == kind
    assert tc.list_course_assignments.call_count == tc.list_course_exams.call_count == 2
    assert _call(app, "tasks", "clear")["cleared_scopes"] == 3
    limited = _server(profile, disabled_tools=["list_course_assignments"])
    result = _call(limited, "tasks", course_ids=[7])
    assert result["scope"]["task_type"] == "exam" and result["observed_count"] == 1
    assert tc.list_course_assignments.call_count == 2
    assert "僅比較測驗" in result["scope_note"]
    assert _call(limited, "tasks", course_ids=[7], task_type="assignment")["error"]["code"] == "tool_disabled"


def test_secondary_survey_marker_cannot_replace_an_existing_task_baseline(profile):
    vault, tc, _ = profile
    app = _server(profile)
    assignment = {"type": "homework", "course_id": 7, "id": 5, "title": "Visible task"}
    tc.list_todos.return_value = {"ok": True, "todos": []}
    tc.list_course_assignments.return_value = {"ok": True, "homework_activities": [assignment]}
    tc.list_course_exams.return_value = {"ok": True, "exams": []}
    assert _call(app, "tasks", course_ids=[7])["state"] == "baseline_created"
    original = vault.changes_file.read_bytes()
    row = {"type": "resource", "activity_type": "survey", "course_id": 7, "id": 9, "title": "Hidden item"}
    tc.list_todos.return_value["todos"] = [row]
    assignment["title"] = "Revised task"
    partial = _call(app, "tasks", course_ids=[7])
    assert partial["state"] == "incomplete" and partial["baseline_updated"] is False
    assert vault.changes_file.read_bytes() == original and "Hidden item" not in str(partial)
    row["course_id"] = 8
    compared = _call(app, "tasks", course_ids=[7])
    assert compared["change_count"] == 1
    assert compared["changes"][0]["new"]["title"] == "Revised task"
    assert "Hidden item" not in _decrypted(vault)
