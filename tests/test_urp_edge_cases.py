"""Edge-case tests for URP timetable and portal HTML parsers."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.ics_export import build_sessions_ics
from cityu_tronclass_mcp.urp_services import (
    parse_academic_records_html,
    parse_course_selection_html,
    parse_study_map_html,
    parse_tuition_bills_html,
)
from cityu_tronclass_mcp.urp_timetable import (
    TimetableSession,
    merge_adjacent_sessions,
    normalize_academic_year,
    normalize_semester_code,
    parse_weekly_schedule_table,
)


def test_urp_timetable_edge_cases() -> None:
    # Holiday-only week with empty cells
    empty_html = """
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr><th></th><th>1/10/2026<br/>星期四 國慶日</th><th>2/10/2026<br/>星期五</th></tr>
      <tr><td>09:00 - 10:15</td><td></td><td></td></tr>
    </table>
    """
    sessions, holidays = parse_weekly_schedule_table(BeautifulSoup(empty_html, "html.parser"), week_label="第7周")
    assert sessions == []
    assert holidays == [{"date": "2026-10-01", "label": "國慶日"}]

    # Normalization variants
    assert normalize_academic_year("2026/2027") == "2026"
    assert normalize_semester_code("10:20") == "10:20"
    assert normalize_semester_code("first") == "10:10"
    assert normalize_semester_code("sem2") == "10:20"
    with pytest.raises(AppError) as bad_sem:
        normalize_semester_code("invalid")
    assert bad_sem.value.code == "invalid_semester"

    # Non-adjacent or differently tagged sessions must NOT merge
    s1 = TimetableSession(
        date="2026-10-05",
        weekday=1,
        start_time="09:00",
        end_time="10:15",
        course_name="投資學",
        session_tag="",
    )
    s2 = TimetableSession(
        date="2026-10-05",
        weekday=1,
        start_time="10:30",
        end_time="11:45",
        course_name="投資學",
        session_tag="補課",
    )
    assert len(merge_adjacent_sessions([s1, s2], max_gap_minutes=15)) == 2

    # Invalid start >= end time skipped gracefully in build_sessions_ics
    bad = TimetableSession(
        date="2026-10-05",
        weekday=1,
        start_time="12:00",
        end_time="11:00",
        course_name="Invalid",
    )
    _, summary = build_sessions_ics([s1, bad], reminder_minutes=0)
    assert summary["events_created"] == 1
    assert summary["skipped_invalid_time_count"] == 1


def test_urp_services_edge_cases_and_malformed_html() -> None:
    # All-pending grades -> None GPAs instead of ZeroDivisionError
    pending_html = """
    <table class="detailtable table-primary">
      <tr><td colspan="7">2026/2027 第一學期</td></tr>
      <tr><td colspan="7">
        <table class="inner">
          <tr><td>CS101</td><td>導論</td><td>必修</td><td>3.0</td><td>尚無成績</td><td></td><td></td></tr>
        </table>
      </td></tr>
    </table>
    """
    rec = parse_academic_records_html(pending_html)
    assert rec["pending_count"] == 1
    assert rec["computed_cumulative_gpa"] is None
    assert rec["official_cumulative_gpa"] is None

    # Published study map with tables & empty tuition tables
    study_html = """
    <div id="content">
      <label>金融學碩士學位課程</label>
      <table><tr><th>科目</th><th>學分</th></tr><tr><td>計量金融</td><td>3</td></tr></table>
    </div>
    """
    sm = parse_study_map_html(study_html)
    assert sm["published"] is True
    assert sm["tables"][0][1] == ["計量金融", "3"]

    tuition = parse_tuition_bills_html("<html><body></body></html>")
    assert tuition["bill_count"] == 0
    assert tuition["uploaded_receipt_count"] == 0

    with pytest.raises(AppError) as bad_rec:
        parse_academic_records_html("<html><body>no table</body></html>")
    assert bad_rec.value.code == "urp_parse_error"

    with pytest.raises(AppError) as bad_list:
        parse_course_selection_html("<html><body>no table</body></html>")
    assert bad_list.value.code == "urp_parse_error"
