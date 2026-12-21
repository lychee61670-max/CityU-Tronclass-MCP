"""Independent regression checks for residual Issue #13 P2-A edge cases."""

from __future__ import annotations

from cityu_tronclass_mcp import diagnostics
from cityu_tronclass_mcp.attendance import build_course_attendance
from cityu_tronclass_mcp.tronclass import _extract_global_user_id


def test_p2_16_regex_literals_with_quotes_and_escaped_slashes_do_not_swallow_assignment() -> None:
    cases = [
        r"""<script>const re = /["']/; globalData = { user: { id: 123 } };</script>""",
        r"<script>const re = /https?:\/\//; globalData = { user: { id: 123 } };</script>",
        r"<script>function f() { return /[\"']/; } globalData = { user: { id: 123 } };</script>",
    ]
    for html in cases:
        assert _extract_global_user_id(html) == (True, "123")


def test_p2_16_fake_assignment_inside_regex_literal_is_ignored() -> None:
    html = (
        "<script>const re = /globalData = { user: { id: 999 } }/;"
        "globalData = { user: { id: 123 } };</script>"
    )
    assert _extract_global_user_id(html) == (True, "123")


def test_p2_16_regex_braces_and_quotes_inside_global_data_do_not_break_nesting() -> None:
    html = (
        "<script>globalData = { pattern: /[\"}]/, url: /https?:\\/\\//,"
        " user: { id: 123 } };</script>"
    )
    assert _extract_global_user_id(html) == (True, "123")


def test_p2_16_division_slashes_are_not_mistaken_for_regex_literals() -> None:
    html = (
        "<script>const ratio = total / count; const post = index++ / 2;"
        " globalData = { user: { id: 123 } };</script>"
    )
    assert _extract_global_user_id(html) == (True, "123")


def test_p2_18_arbitrary_prerelease_identifiers_sort_lexically_against_labels() -> None:
    assert diagnostics._semver_sort_key("1.0.0-aaa") < diagnostics._semver_sort_key("1.0.0-rc.1")
    assert diagnostics._semver_sort_key("1.0.0-1a") < diagnostics._semver_sort_key("1.0.0-alpha")
    assert diagnostics._semver_sort_key("1.0.0-aaa") < diagnostics._semver_sort_key("1.0.0-bbb")
    assert diagnostics._semver_sort_key("1.0.0-dev.1") < diagnostics._semver_sort_key("1.0.0-alpha.1")
    assert diagnostics._semver_sort_key("1.0.0-alpha.1.2") < diagnostics._semver_sort_key(
        "1.0.0-rc.1"
    )


def test_p2_14_known_status_labels_are_case_insensitive_per_record() -> None:
    records = [
        {
            "rollcall_id": 1,
            "rollcall_time": "2026-09-01T02:00:00Z",
            "status": "ABSENT",
            "student_status": " ABSENT ",
            "scored": True,
        },
        {
            "rollcall_id": 2,
            "rollcall_time": "2026-09-02T02:00:00Z",
            "status": "ON_CALL_FINE",
            "student_status": "",
            "scored": True,
        },
    ]
    result = build_course_attendance({}, {}, records)

    assert result["absent_count"] == 1
    assert result["attendance_rate"] == 50.0
    assert result["counts"]["by_student_status"] == {
        "on_call": 1,
        "on_leave": 0,
        "absent": 1,
    }
    assert result["counts"]["by_status"]["absent"] == 1
    assert result["counts"]["by_status"]["on_call_fine"] == 1
    assert result["records"][0]["status_label"] == "缺勤"
    assert result["records"][0]["student_status_label"] == "缺勤"
