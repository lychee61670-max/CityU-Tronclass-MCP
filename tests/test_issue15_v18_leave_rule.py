"""Regression tests for Issue #15 V-18: leave_considered_as_absence rule."""

from __future__ import annotations

from typing import Any

import pytest

from cityu_tronclass_mcp.attendance import ATTENDANCE_RULE_FIELDS, build_course_attendance


def _record(
    rollcall_id: int,
    status: str,
    student_status: str,
    *,
    scored: bool = True,
) -> dict[str, Any]:
    return {
        "rollcall_id": rollcall_id,
        "student_rollcall_id": rollcall_id + 1000,
        "title": f"2026.09.{rollcall_id:02d} 10:00",
        "rollcall_time": f"2026-09-{rollcall_id:02d}T02:00:00Z",
        "rollcall_status": "finished",
        "status": status,
        "student_status": student_status,
        "scored": scored,
    }


def test_v18_issue_repro_positive_leave_thresholds_set_flag() -> None:
    records = [
        _record(1, "on_personal_leave", "on_leave"),
        _record(2, "on_sick_leave", "on_leave"),
        _record(3, "on_sick_leave", "on_leave"),
    ]
    setting = {
        "on_personal_leave_as_absence": 1,
        "on_sick_leave_as_absence": 2,
    }
    result = build_course_attendance({"rollcall_count": 10}, setting, records)

    assert result["absent_bonus"] == 2
    assert result["absent_count"] == 0
    assert result["effective_absent_count"] == 2
    assert result["attendance_rate"] == 80.0
    assert result["attendance_rate_display"] == "80.0%"
    assert result["rules"]["leave_considered_as_absence"] is True
    assert set(result["rules"]) == {
        "on_personal_leave_as_absence",
        "on_sick_leave_as_absence",
        "leave_considered_as_absence",
        "denominator_source",
    }


@pytest.mark.parametrize(
    "setting",
    [
        {"on_personal_leave_as_absence": 1},
        {"on_personal_leave_as_absence": 2.0},
        {"on_personal_leave_as_absence": "2"},
        {"on_personal_leave_as_absence": " 1.5 "},
        {"on_sick_leave_as_absence": 1},
        {"on_sick_leave_as_absence": 0.5},
        {"on_sick_leave_as_absence": "3"},
        {"on_personal_leave_as_absence": 0, "on_sick_leave_as_absence": 4},
        {"on_personal_leave_as_absence": True, "on_sick_leave_as_absence": 1},
        {"on_personal_leave_as_absence": 2, "on_sick_leave_as_absence": -1},
    ],
)
def test_v18_valid_positive_threshold_sets_flag_true(setting: dict[str, Any]) -> None:
    result = build_course_attendance({}, setting, [])
    assert result["rules"]["leave_considered_as_absence"] is True


@pytest.mark.parametrize("key", ["on_personal_leave_as_absence", "on_sick_leave_as_absence"])
@pytest.mark.parametrize(
    "value",
    [
        None,
        0,
        0.0,
        -1,
        -0.5,
        True,
        False,
        "",
        "0",
        "-2",
        "abc",
        "nan",
        "inf",
        float("nan"),
        float("inf"),
        float("-inf"),
        [],
        {},
    ],
)
def test_v18_missing_non_numeric_non_positive_or_bool_threshold_stays_false(
    key: str, value: Any
) -> None:
    records = [
        _record(1, "on_personal_leave", "on_leave"),
        _record(2, "on_sick_leave", "on_leave"),
    ]
    result = build_course_attendance(
        {"rollcall_count": 10},
        {key: value},
        records,
    )
    assert result["rules"]["leave_considered_as_absence"] is False
    # The underlying bonus calculation remains unchanged.
    assert result["absent_bonus"] == 0
    assert result["attendance_rate"] == 100.0


@pytest.mark.parametrize("setting", [{}, None, {"score_method": "rate"}])
def test_v18_missing_setting_or_thresholds_stays_false(setting: Any) -> None:
    result = build_course_attendance({}, setting, [])
    assert result["rules"]["leave_considered_as_absence"] is False


def test_v18_other_rules_and_formula_unchanged() -> None:
    records = [
        _record(1, "on_personal_leave", "on_leave"),
        _record(2, "on_personal_leave", "on_leave"),
        _record(3, "on_sick_leave", "on_leave"),
        _record(4, "on_sick_leave", "on_leave"),
        _record(5, "on_sick_leave", "on_leave"),
        _record(6, "absent", "absent"),
        _record(7, "on_call_arrive_late", "on_call"),
        _record(8, "on_call_leave_early", "on_call"),
        _record(9, "on_call_arrive_late_leave_early", "on_call"),
        _record(10, "on_call_fine", "on_call"),
    ]
    setting = {
        "on_personal_leave_as_absence": 2,
        "on_sick_leave_as_absence": 2,
        "arrive_late_as_absence": 2,
        "leave_early_as_absence": 2,
        "late_combine_early_as_absence": 4,
        "score_method": "rate",
        "score_percentage": "20.00",
        "auto_scoring": True,
    }
    result = build_course_attendance(
        {"rollcall_count": 10, "score_percentage": "20.00", "scored": True},
        setting,
        records,
    )

    # personal floor(2/2)=1, sick floor(3/2)=1; no other bonus applies.
    assert result["absent_bonus"] == 2
    assert result["absent_count"] == 1
    assert result["effective_absent_count"] == 3
    assert result["attendance_rate"] == 70.0
    assert result["attendance_rate_display"] == "70.0%"
    assert result["rules"]["leave_considered_as_absence"] is True
    assert set(result["rules"]) == set(setting) | {
        "leave_considered_as_absence",
        "denominator_source",
    }
    assert set(setting).issubset(ATTENDANCE_RULE_FIELDS)
    for field, value in setting.items():
        assert result["rules"][field] == value
    assert result["score_summary"]["score_method"] == "rate"


def test_v18_p2_14_status_case_normalization_preserved() -> None:
    records = [
        _record(1, " ABSENT ", " ABSENT "),
        _record(2, "On_Personal_Leave", " ON_LEAVE "),
        _record(3, "ON_SICK_LEAVE", "on_leave"),
        _record(4, "ON_CALL_FINE", ""),
    ]
    result = build_course_attendance(
        {},
        {"on_personal_leave_as_absence": 1, "on_sick_leave_as_absence": 2},
        records,
    )

    assert result["counts"]["by_student_status"] == {
        "on_call": 1,
        "on_leave": 2,
        "absent": 1,
    }
    assert result["counts"]["by_status"]["absent"] == 1
    assert result["counts"]["by_status"]["on_personal_leave"] == 1
    assert result["counts"]["by_status"]["on_sick_leave"] == 1
    assert result["counts"]["by_status"]["on_call_fine"] == 1
    assert result["absent_count"] == 1
    assert result["absent_bonus"] == 1
    assert result["attendance_rate"] == 50.0
    assert result["rules"]["leave_considered_as_absence"] is True
