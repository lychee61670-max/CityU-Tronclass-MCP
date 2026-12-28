"""Pending grades with placeholder GPAs and actual failing grades."""

import pytest
from test_v094_bug31_32_records import _course_row, _grades_html

from cityu_tronclass_mcp.urp_records import parse_academic_records_html


@pytest.mark.parametrize("grade", ["尚無成績", "尚无成绩", "暫無成績", "暂无成绩"])
def test_pending_grade_excludes_placeholder_zero(grade: str) -> None:
    result = parse_academic_records_html(_grades_html(_course_row("FIN201", grade, "0.0")))
    semester = result["semesters"][0]
    assert result["pending_count"] == 1
    assert result["total_credits"] == 6
    assert result["graded_credits"] == 3
    assert semester["courses"][1]["gpa"] is None
    assert semester["semester_gpa"] == result["computed_cumulative_gpa"] == 4.0


def test_failing_grade_retains_real_zero() -> None:
    result = parse_academic_records_html(_grades_html(_course_row("FIN201", "F", "0.0")))
    semester = result["semesters"][0]
    assert result["pending_count"] == 0
    assert result["total_credits"] == result["graded_credits"] == 6
    assert semester["courses"][1]["gpa"] == 0.0
    assert semester["semester_gpa"] == result["computed_cumulative_gpa"] == 2.0
