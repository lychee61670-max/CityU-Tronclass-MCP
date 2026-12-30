"""Synthetic evidence and failure tests. No student identifiers or live service dependencies."""

from __future__ import annotations

import json

import pytest

from cityu_tronclass_mcp.course_matching import match_courses
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_records import parse_course_selection_html


def _header(cells: str) -> dict:
    return parse_course_selection_html(
        '<table id="tblStepResultList"><tr><td>姓名：PRIVATE_NAME</td>'
        "<td>學號：PRIVATE_NUMBER</td>"
        f"{cells}<td>列印日期：2027年2月1日</td></tr></table>"
    )


def test_term_is_read_from_a_visible_header_label_only():
    result = _header("<td>2026 / 2027 學年度<b>第二學期</b>網絡選課</td>")
    assert result["academic_year"] == "2026"
    assert result["semester_code"] == "10:20"
    assert result["semester_label"] == "第二學期"
    assert "PRIVATE" not in json.dumps(result)
    assert _header("<td>2025／2026学年第一学期</td>")["semester_code"] == "10:10"
    assert _header("<td>2025/2026學年度第四學期</td>")["semester_code"] == ""


@pytest.mark.parametrize(
    "heading",
    [
        "",
        "<td>2025/2027學年度第一學期</td>",
        "<td>2026/2027學年度</td><td>第二學期</td>",
        "<td>2026/2027學年度第一學期</td><td>2026/2027學年度第二學期</td>",
        "<td><table><tr><td>2026/2027學年度第二學期</td></tr></table></td>",
        "<td hidden>2026/2027學年度第二學期</td>",
        "<td><script>2026/2027學年度第二學期</script></td>",
    ],
)
def test_no_term_inferred_from_ambiguous_or_non_visible_cells(heading):
    assert "academic_year" not in _header(heading)


class Sources:
    def __init__(self):
        self.calls = []
        self.tc = {
            "ok": True,
            "complete": True,
            "fetched_at": "2027-01-04T08:00:00Z",
            "courses": [
                {
                    "id": 101,
                    "name": "經濟原理 - Day A",
                    "klass": {"name": "K7", "id": 4},
                    "semester": {"code": "2026-2", "id": 17, "real_name": "第二學期"},
                    "course_code": "DEMO01-A",
                    "instructors": [{"id": 7, "name": "Teacher A"}],
                    "start_date": "2027-01-04",
                    "end_date": "2027-04-30",
                    "study_completeness": "UNREQUESTED",
                },
            ],
        }
        self.selected = {
            "ok": True,
            "academic_year": "2026",
            "semester_code": "10:20",
            "program_grade": "UNREQUESTED",
            "courses": [
                {
                    "no": "1",
                    "course_name": "經濟原理 - Day A",
                    "course_code": "DEMO01-A",
                    "schedule_text": "星期一 01/09:00-10:15 ;星期一 02/10:30-11:45 ;",
                    "instructor": "Teacher A",
                    "classroom": "TC-101",
                }
            ],
        }
        self.table = {
            "ok": True,
            "academic_year": "2026",
            "semester_code": "10:20",
            "selected_week_number": 1,
            "covered_dates": [f"2027-01-{day:02d}" for day in range(4, 11)],
            "sessions": [
                {
                    "course_name": "經濟原理",
                    "instructor": "Teacher A",
                    "date": "2027-01-04",
                    "start_time": "09:00",
                    "end_time": "10:15",
                    "location": "TC-101",
                }
            ],
        }
        self.attendance = {
            "ok": True,
            "course_id": 101,
            "denominator": 2,
            "denominator_source": "rollcall_score.rollcall_count",
            "calculation_note": "details",
            "scored_record_count": 1,
            "records": [
                {
                    "rollcall_time": "2027-01-04T01:00:00Z",
                    "status": "absent",
                    "status_label": "缺勤",
                    "rollcall_id": 1,
                    "counted": True,
                    "student_rollcall_id": "UNREQUESTED",
                },
            ],
        }

    def list_courses(self, *, status):
        assert status == "all"
        self.calls.append("list_courses")
        return self.tc

    def get_course_selection_list(self):
        self.calls.append("get_course_selection_list")
        if isinstance(self.selected, AppError):
            raise self.selected
        return self.selected

    def fetch_semester_timetable(self, *, scope, week_number, merge_gap_minutes, **kwargs):
        assert scope == "week" and merge_gap_minutes == 0
        self.calls.append("get_my_timetable")
        return self.table

    def get_course_attendance(self, course_id, *, include_records):
        assert course_id == 101 and include_records
        self.calls.append("get_course_attendance")
        return self.attendance

    def run(self, **options):
        return match_courses(self, self, self, **options)


def test_redacted_source_fields_and_exact_code_match_with_inferred_scope():
    src = Sources()
    data = src.run()
    assert data["course_count"] == 1 and not data["partial"]
    assert data["scope"]["academic_year"] == "2026"
    assert data["scope"]["semester_code"] == "10:20"
    assert data["courses"][0]["semester_code"] == "2026-2"
    assert data["sources"]["list_courses"]["fetched_at"] == src.tc["fetched_at"]
    assert data["selection_rows"][0]["status"] == "confirmed"
    assert data["sessions"][0]["status"] == "candidate"
    link = data["sessions"][0]["links"][0]
    assert set(link["evidence"]) == {
        "base_name",
        "term",
        "instructor",
        "classroom",
        "weekday_and_slot",
        "course_dates",
    }
    assert "UNREQUESTED" not in json.dumps(data)
    assert "get_course_attendance" not in src.calls


def test_do_not_join_selection_and_timetable_across_terms_or_infer_failure():
    src = Sources()
    old = {**src.tc["courses"][0], "id": 102, "semester": {"code": "2026-1"}}
    src.tc["courses"].append(old)
    assert src.run()["course_count"] == 1
    src.table["semester_code"] = "10:10"
    data = src.run(academic_year="2026", semester="1")
    assert data["partial"]
    assert data["sources"]["get_course_selection_list"]["status"] == "different_term"
    assert data["selection_rows"] == []
    assert [c["course_id"] for c in data["courses"]] == [102]


@pytest.mark.parametrize(
    "term",
    [
        {"code": "2026-2", "real_name": "科研學期"},
        {"code": "2026-3", "real_name": "第三學期"},
        {"code": "2026-4"},
        {"code": "unmapped"},
        {},
    ],
)
def test_uncertain_terms_do_not_auto_confirm(term):
    src = Sources()
    src.tc["courses"][0]["semester"] = term
    result = src.run()
    assert result["scope"]["unverified_term_course_ids"] == [101]
    assert result["selection_rows"][0]["status"] != "confirmed"


def test_same_code_in_incomplete_or_ambiguous_source_is_not_unique():
    src = Sources()
    src.tc["complete"] = False
    result = src.run()
    assert result["selection_rows"][0]["status"] == "candidate"
    assert result["partial"]
    src.tc["complete"] = True
    src.selected["courses"].append(dict(src.selected["courses"][0]))
    assert src.run()["selection_rows"][0]["status"] == "candidate"
    src.selected["courses"].pop()
    src.tc["courses"].append({**src.tc["courses"][0], "id": 102, "klass": {"name": "K8"}})
    row = src.run(keyword="K7")["selection_rows"][0]
    assert row["status"] == "candidate" and row["other_candidates"] == 1
    assert [link["course_id"] for link in row["links"]] == [101]


@pytest.mark.parametrize(
    "key,value",
    [
        ("course_code", "DEMO01-B"),
        ("instructor", "Teacher B"),
        ("course_name", "Another subject"),
    ],
)
def test_disagreement_remains_visible(key, value):
    src = Sources()
    src.selected["courses"][0][key] = value
    row = src.run()["selection_rows"][0]
    assert row["status"] == "conflict"
    assert key in row["links"][0]["conflicts"]


def test_name_only_no_term_and_teacher_role():
    src = Sources()
    src.selected["courses"][0].pop("course_code")
    assert src.run()["selection_rows"][0]["status"] == "candidate"
    src = Sources()
    src.selected.pop("semester_code")
    assert src.run()["selection_rows"][0]["status"] == "candidate"
    src.tc["courses"][0]["role"] = "teacher"
    assert src.run()["selection_rows"][0]["status"] == "conflict"


def test_teacher_and_schedule_mismatches_preserve_evidence_and_cancellations():
    src = Sources()
    src.tc["courses"].append(
        {**src.tc["courses"][0], "id": 102, "course_code": "DEMO01-B", "instructors": [{"name": "Teacher B"}]}
    )
    src.table["sessions"][0].update(
        location="NEW-222", start_time="08:30", is_cancelled=True, session_tag="停課"
    )
    row = src.run()["sessions"][0]
    assert row["is_cancelled"] is True
    assert [link["status"] for link in row["links"]] == ["candidate", "conflict"]
    assert row["links"][0]["differences"] == ["classroom", "weekday_and_slot"]


@pytest.mark.parametrize("search", ["ＤＥＭＯ０１", "经济", "teacher A", "K7"])
def test_search_courses_without_reading_any_urp_data(search):
    src = Sources()
    data = src.run(keyword=search, include_timetable=False, include_selection=False)
    assert data["course_count"] == 1
    assert src.calls == ["list_courses"]


def test_english_initials_are_search_hints_only():
    src = Sources()
    src.tc["courses"][0]["name"] = "Introduction to Economics"
    result = src.run(keyword="ITE")
    assert result["course_count"] == 1
    assert result["selection_rows"][0]["status"] == "conflict"
    assert result["sessions"] == []


def test_disabled_sources_are_never_called_and_never_return_data():
    src = Sources()
    disabled = {"get_course_selection_list", "get_my_timetable", "get_course_attendance"}
    data = src.run(disabled=disabled, attendance_course_id=101)
    assert src.calls == ["list_courses"]
    assert data["partial"] and data["attendance"] is None
    assert data["sessions"] == data["selection_rows"] == []
    assert all(data["sources"][name]["status"] == "disabled" for name in disabled)
    src.calls.clear()
    with pytest.raises(AppError, match="list_courses"):
        src.run(disabled={"list_courses"})
    assert not src.calls


def test_upstream_partial_failure_uses_safe_code_and_does_not_drop_valid_rows():
    src = Sources()
    src.selected = AppError("rate_limited", "REDACT_ME")
    src.table["has_more_sessions"] = True
    result = src.run()
    assert result["sessions"][0]["status"] == "candidate"
    assert result["sources"]["get_course_selection_list"]["error_code"] == "rate_limited"
    assert result["sources"]["get_my_timetable"]["status"] == "partial"
    assert result["partial"] and "REDACT_ME" not in json.dumps(result)


def test_attendance_local_time_boundary_duplicates_unknown_and_no_lost_records():
    src = Sources()
    # Without grid coverage a roll call cannot be classified as outside coverage.
    src.table.pop("covered_dates")
    src.table["week_start_date"] = "2027-01-04"
    src.attendance["records"] += [
        {"rollcall_time": "2027-01-04T02:15:00Z", "counted": False},
        {"rollcall_time": "2027-01-04T01:00:00Z", "counted": False},
        {"rollcall_time": "2027-01-04T09:15:00"},
        {"rollcall_time": "bad"},
        {"rollcall_time": "2027-01-11T01:00:00Z"},
    ]
    att = src.run(attendance_course_id=101)["attendance"]
    assert att["needs_review"] and att["calculation_note"] == "details"
    assert att["records"][0]["local_time"] == "2027-01-04T09:00:00+08:00"
    assert att["records"][0]["session_indexes"] == [0]
    assert att["records"][0]["same_timestamp"] and att["records"][2]["same_timestamp"]
    assert att["records"][1]["counted"] is False
    assert [r["relation"] for r in att["records"]] == [
        "candidate",
        "outside_slot",
        "candidate",
        "unknown_time",
        "unknown_time",
        "unmatched_date",
    ]
    assert "UNREQUESTED" not in json.dumps(att)


def test_only_visible_and_matching_courses_can_return_attendance():
    src = Sources()
    with pytest.raises(AppError) as error:
        src.run(attendance_course_id=999)
    assert error.value.code == "course_out_of_scope"
    assert "get_course_attendance" not in src.calls
    src.attendance["course_id"] = 999
    with pytest.raises(AppError) as error:
        src.run(attendance_course_id=101)
    assert error.value.code == "course_mismatch"


@pytest.mark.parametrize(
    "args",
    [
        {"academic_year": "invalid"},
        {"semester": "unknown"},
        {"week_number": 31},
        {"week_number": 2, "include_timetable": False},
        {"attendance_course_id": -1},
        {"keyword": "A" * 101},
    ],
)
def test_invalid_filter_fails_before_any_read(args):
    src = Sources()
    with pytest.raises(AppError):
        src.run(**args)
    assert not src.calls


def test_unmapped_terms_and_missing_links_are_not_claimed_when_unread():
    src = Sources()
    src.tc["courses"].append({**src.tc["courses"][0], "id": 102, "course_code": "OTH", "name": "Other"})
    data = src.run()
    assert data["without_selection_link"] == [102]
    assert data["without_week_session_link"] == [102]
    assert src.run(include_selection=False)["without_selection_link"] is None
    assert src.run(include_timetable=False)["without_week_session_link"] is None
    src.selected.pop("academic_year")
    result = src.run()
    assert result["without_selection_link"] is None and result["partial"]


def test_repeated_titles_with_different_explicit_sections_never_auto_match():
    src = Sources()
    src.selected["courses"][0]["course_name"] = "經濟原理 - Day B"
    row = src.run()["selection_rows"][0]
    assert row["status"] == "conflict"
    assert row["links"][0]["conflicts"] == ["section"]


def test_requested_scope_and_unexpected_timetable_disagreement():
    src = Sources()
    result = src.run(academic_year="2026/2027", semester="1")
    assert result["sessions"] == [] and not result["courses"]
    assert result["sources"]["get_my_timetable"]["status"] == "different_term"
    assert result["sources"]["get_course_selection_list"]["status"] == "different_term"
    assert result["without_week_session_link"] is None and result["without_selection_link"] is None
    assert result["partial"]


def test_long_attendance_result_prioritizes_requested_week_and_reports_truncation():
    src = Sources()
    src.table["covered_dates"] = ["2027-01-04"]
    src.table["sessions"][0]["is_cancelled"] = True
    src.attendance["records"][:0] = [
        {"rollcall_time": "2027-01-11T01:00:00Z", "counted": True, "status": "on_call_fine"}
        for _ in range(100)
    ]
    data = src.run(attendance_course_id=101)
    assert data["sources"]["get_course_attendance"]["status"] == "partial"
    att = data["attendance"]
    assert data["partial"] and att["omitted_records"] == 1
    assert att["records"][0]["cancelled_session"] and att["records"][0]["review"]
    assert att["records"][-1]["relation"] == "outside_coverage"


def test_nonconsecutive_year_range_rejected_before_loading_sources():
    src = Sources()
    with pytest.raises(AppError, match="學年"):
        src.run(academic_year="2025-2027")
    assert not src.calls


def test_mcp_minimal_excludes_selection_and_attendance_without_silently_confirming():
    import asyncio

    from cityu_tronclass_mcp.server import build_server

    src = Sources()
    server = build_server(tronclass=src, urp_client=src, urp_services=src, profile="minimal")
    result = asyncio.run(server.call_tool("match_courses", {"attendance_course_id": 101}))
    assert not result.is_error
    data = json.loads(result.content[0].text)
    assert src.calls == ["list_courses", "get_my_timetable"]
    assert data["sources"]["get_course_attendance"]["status"] == "disabled"
    assert data["sources"]["get_course_selection_list"]["status"] == "disabled"
    assert data["sessions"][0]["status"] == "candidate" and data["partial"]


def test_mcp_discards_mixed_accounts(monkeypatch):
    import asyncio

    from cityu_tronclass_mcp.server import build_server
    from cityu_tronclass_mcp.vault import SessionRecord, SessionVault

    src = Sources()
    vault = SessionVault()
    server = build_server(tronclass=src, urp_client=src, urp_services=src, vault=vault)
    records = iter(
        SessionRecord(auth_method="browser_sso", login_lineage_id=value) for value in ["one", "two"]
    )
    second = SessionRecord(auth_method="browser_sso", login_lineage_id="two")
    monkeypatch.setattr(vault, "load", lambda: next(records, second))
    result = asyncio.run(server.call_tool("match_courses", {}))
    data = json.loads(result.content[0].text)
    assert result.is_error and data["error"]["code"] == "session_changed"
    assert "courses" not in data


def test_selection_skips_hidden_rows_and_marks_a_broken_row_incomplete():
    data = parse_course_selection_html("""
    <table id="tblStepResultList">
    <tr><td>2026/2027學年度第二學期</td></tr>
    <tr style="display: none"><td>0</td><td>Hidden</td><td>Secret</td><td>3</td>
    <td>3</td><td>Hidden</td><td>Hidden</td></tr>
    <tr><td>1</td><td>Visible<table><tr><td>Nested</td></tr></table></td>
    <td>COURSE</td><td>3</td><td>3</td><td>Teacher</td><td>Week</td></tr>
    <tr><td>2</td><td>Broken</td><td>COURSE</td></tr>
    </table>""")
    assert data["skipped_rows"] == 1 and data["complete"] is False
    assert len(data["courses"]) == 1 and data["courses"][0]["course_name"] == "Visible"
    src = Sources()
    src.selected.update(complete=False, skipped_rows=1)
    result = src.run()
    assert result["partial"] and result["sources"]["get_course_selection_list"]["skipped_rows"] == 1
    assert result["selection_rows"][0]["status"] == "candidate"


@pytest.mark.parametrize("value", ["--", "N/A", "未知", "<redacted>"])
def test_placeholders_do_not_count_as_a_shared_code(value):
    src = Sources()
    src.tc["courses"][0]["course_code"] = value
    src.selected["courses"][0]["course_code"] = value
    result = src.run()
    assert result["selection_rows"][0]["status"] == "candidate"
    assert "course_code" not in result["selection_rows"][0]["links"][0]["evidence"]


@pytest.mark.parametrize(
    "change",
    [
        {"role": "instructor"},
        {"academic_year": {"code": "2025"}},
        {"semester": {"code": "2026-2", "real_name": "第二學期", "name": "2025第二學期"}},
    ],
)
def test_conflicting_role_or_term_never_confirms_or_loads_attendance(change):
    src = Sources()
    src.tc["courses"][0].update(change)
    assert src.run()["selection_rows"][0]["status"] != "confirmed"
    with pytest.raises(AppError) as error:
        src.run(attendance_course_id=101)
    assert error.value.code == "course_out_of_scope"
    assert "get_course_attendance" not in src.calls


def test_missing_timetable_term_does_not_pair_attendance_by_same_title_and_time():
    src = Sources()
    src.table.pop("semester_code")
    data = src.run(attendance_course_id=101)
    assert data["partial"] and not data["attendance"]["records"][0]["session_indexes"]
    src.tc["complete"] = False
    assert src.run()["without_selection_link"] is None


def test_user_review_is_explicit_and_not_a_new_official_match():
    src = Sources()
    key = b"isolated-example"
    reference = src.run(review_key=key)["sessions"][0]["links"][0]["review_ref"]
    reviewed = src.run(review_key=key, review_choices={reference: "accept"})["sessions"][0]
    assert reviewed["user_accepted"] == [101]
    assert reviewed["status"] == "candidate" and reviewed["links"][0]["status"] == "candidate"
    assert "user_review" not in src.run(review_key=key)["sessions"][0]["links"][0]
    assert src.run(attendance_course_id=101)["attendance"]["records"][0]["session_indexes"] == [0]
    reviewed = src.run(review_key=key, review_choices={reference: "reject"}, attendance_course_id=101)
    assert reviewed["sessions"][0]["user_rejected"] == [101]
    assert reviewed["without_week_session_link"] == [101]
    assert reviewed["attendance"]["records"][0]["session_indexes"] == []


@pytest.mark.parametrize("change", ["login", "location", "course", "excluded", "disabled"])
def test_review_reference_is_bound_to_login_and_visible_evidence(change):
    src = Sources()
    params = {"review_key": b"one"}
    ref = src.run(**params)["sessions"][0]["links"][0]["review_ref"]
    if change == "login":
        params["review_key"] = b"two"
    if change == "location":
        src.table["sessions"][0]["location"] = "TC-102"
    if change == "course":
        src.tc["courses"][0]["id"] += 1
    if change == "excluded":
        params["keyword"] = "absent"
    if change == "disabled":
        params["disabled"] = ["get_my_timetable"]
    with pytest.raises(AppError) as err:
        src.run(**params, review_choices={ref: "accept"}, attendance_course_id=101 if change == "login" else 0)
    assert err.value.code == "course_review_changed"
    assert "get_course_attendance" not in src.calls


def test_ignored_selection_does_not_corroborate_a_schedule_row():
    src = Sources()
    key = b"one"
    original = src.run(review_key=key)
    ref = original["selection_rows"][0]["links"][0]["review_ref"]
    data = src.run(review_key=key, review_choices={ref: "reject"})
    assert data["without_selection_link"] == [101]
    assert data["selection_rows"][0]["links"][0]["user_review"] == "reject"
    assert len(data["sessions"][0]["links"][0]["evidence"]) < len(original["sessions"][0]["links"][0]["evidence"])


def test_manual_accept_cannot_override_a_cross_source_conflict():
    src = Sources()
    key = b"one"
    src.table["sessions"][0]["instructor"] = "Another"
    ref = src.run(review_key=key)["sessions"][0]["links"][0]["review_ref"]
    with pytest.raises(AppError) as err:
        src.run(review_key=key, review_choices={ref: "accept"})
    assert err.value.code == "course_review_conflict"
    with pytest.raises(AppError) as err:
        src.run(review_key=key, review_choices={"unknown": "other"})
    assert err.value.code == "invalid_course_review"
