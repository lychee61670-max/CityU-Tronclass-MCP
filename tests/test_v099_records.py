"""URP evidence boundaries. All fixtures are synthetic and never use a live session."""

from __future__ import annotations

import asyncio
import json
import math
from types import SimpleNamespace

import pytest
from retained.fixtures import AdapterFixture
from test_issue16_urp_parsing import _evaluation_client
from test_v094_bug31_32_records import _course_row, _grades_html, _tuition_html

from cityu_tronclass_mcp.academic_progress import (
    document_guide,
    grade_status,
    payment_evidence,
    thesis_milestones,
    with_course_candidates,
    with_gpa_scenario,
    with_term_checklist,
)
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.urp_academic import parse_student_transcript_html, parse_survey_plans
from cityu_tronclass_mcp.urp_records import (
    parse_academic_records_html,
    parse_study_map_html,
    parse_tuition_bills_html,
)


def _records(rows: str = "", footer: str = "") -> dict:
    html = _grades_html(rows)
    end = html.rindex("</table>")
    return parse_academic_records_html(html[:end] + footer + html[end:])


def _footer(value: str) -> str:
    return f'<tr><td colspan="5"></td><td class="text-right totalgpa"><span>{value}</span></td><td></td></tr>'


def test_three_cell_footer_and_different_credit_meanings() -> None:
    records = _records(
        _course_row("M101", "F", "0.0") + _course_row("M102", "尚無成績", "0.0"),
        _footer("2.37"),
    )
    summary = records["credit_summary"]
    assert records["official_cumulative_gpa"] == 2.37
    assert records["computed_cumulative_gpa"] == 2
    assert records["total_credits"] == summary["listed_credits"] == 9
    assert records["graded_credits"] == summary["gpa_credits"] == 6
    assert summary["passed_credits"] == summary["failed_credits"] == summary["pending_credits"] == 3
    assert summary["graduation_credits"] is None
    assert records["semesters"][0]["courses"][-1]["gpa_included"] is False
    assert records["semesters"][0]["courses"][-2]["gpa_included"] is True


@pytest.mark.parametrize(
    "footer",
    [
        "<tr><td></td><td>3.12</td><td></td></tr>",
        _footer("5.0"),
        _footer("bad"),
        _footer("3.0") + _footer("3.1"),
        '<tr hidden><td class="totalgpa">3.12</td></tr>',
    ],
)
def test_do_not_guess_official_gpa_from_ambiguous_or_hidden_values(footer) -> None:
    assert _records(footer=footer)["official_cumulative_gpa"] is None


def test_explicit_and_zero_gpa_footer_take_precedence() -> None:
    assert _records(footer=_footer("0.00") + "<tr><td>3.1</td></tr>")["official_cumulative_gpa"] == 0


@pytest.mark.parametrize(
    ("grade", "state", "included"),
    [
        ("CT", "transferred", False),
        ("X", "exempt", False),
        ("EX", "exempt", False),
        ("DX", "deferred", False),
        ("S", "inactive", False),
        ("W", "inactive", False),
        ("IP", "in_progress", False),
        ("O", "failed", True),
        ("T", "failed", True),
        ("AF", "failed", True),
        ("待公布", "pending", False),
        ("P", "passed", False),
        ("及格", "passed", False),
        ("NP", "failed", False),
    ],
)
def test_grade_codes_are_not_all_numeric_gpa(grade, state, included) -> None:
    records = _records(_course_row("M100", grade, "0.0"))
    course = records["semesters"][0]["courses"][-1]
    assert course["grade_status"] == state
    assert course["gpa_included"] is included
    assert records["credit_summary"][f"{state}_credits"] == 3 + (3 if state == "passed" else 0)
    assert records["graded_credits"] == (6 if included else 3)


def test_do_not_treat_a_graduate_thesis_c_as_certain_pass() -> None:
    assert grade_status("C", "碩士畢業論文", "必修") == "unknown"
    assert grade_status("c-", "Thesis", "") == "unknown"
    assert grade_status("C", "Statistics", "必修") == "passed"
    assert grade_status("D", "General", "") == "passed"
    assert grade_status("C+", "論文", "") == "passed"
    assert grade_status("未定義", "", "") == "unknown"


def test_credits_keep_duplicate_rows_and_unknown_values_visible() -> None:
    records = _records(
        _course_row("CS101", "F", "0.0")
        + _course_row("A102", "?", "--", credits="1.5").replace("必修", "通識")
        + _course_row("A103", "B", "3.0", credits="?")
    )
    summary = records["credit_summary"]
    assert summary["repeated_codes"] == ["CS101"]
    assert summary["repeated_code_credits"] == 6
    assert summary["missing_credit_count"] == 1
    assert summary["unknown_credits"] == 1.5
    by_type = {group["course_type"]: group for group in summary["by_course_type"]}
    assert by_type["必修"]["listed_credits"] == 6
    assert by_type["通識"]["unknown_credits"] == 1.5
    assert records["semesters"][0]["courses"][-1]["gpa_included"] is False


def test_scenario_uses_row_weights_and_keeps_original_untouched() -> None:
    records = _records(_course_row("M101", "F", "0.0") + _course_row("M102", "X", "0.0"), _footer("1.95"))
    before = json.dumps(records)
    assumptions = [{"course_code": "M101", "credits": 1.5, "grade_points": 3.3}]
    payload = with_gpa_scenario(records, assumptions)
    scenario = payload["gpa_scenario"]
    assert scenario["projected_gpa"] == round((12 + 1.5 * 3.3) / 7.5, 3)
    assert scenario["graded_credits"] == 7.5
    assert scenario["repeated_codes"] == ["M101"]
    assert scenario["official"] is False
    assert payload["official_cumulative_gpa"] == 1.95
    assert payload["computed_cumulative_gpa"] == 2
    assert [c["course_code"] for c in scenario["base_rows"]] == ["CS101", "M101"]
    assert scenario["assumed_rows"] == assumptions
    assert json.dumps(records) == before
    assert with_gpa_scenario(records, []) is records


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"credits": True, "grade_points": 4},
        {"credits": 0, "grade_points": 3},
        {"credits": 1, "grade_points": False},
        {"credits": 1, "grade_points": 4.1},
        {"credits": math.inf, "grade_points": 4},
        {"credits": 1, "grade_points": math.nan},
        {"credits": 3, "grade_points": 2, "course_code": "invalid\n"},
        {"credits": 1, "grade_points": 3, "replace": "CS101"},
    ],
)
def test_scenario_rejects_missing_or_invalid_inputs(bad) -> None:
    with pytest.raises(AppError) as error:
        with_gpa_scenario(_records(), [bad])
    assert error.value.code == "invalid_gpa_scenario"


def test_payment_states_preserve_receipt_scope() -> None:
    states = ["待繳", "已上傳憑證", "待確認", "已繳清", "已入帳", "未入帳", "繳費截止日： 1/1/2027", ""]
    result = payment_evidence([{"status": item} for item in states], 1)
    assert result["receipt_records_present"] is True
    assert [r["state"] for r in result["rows"]] == [
        "outstanding",
        "receipt_uploaded",
        "awaiting_confirmation",
        "paid",
        "credited",
        "unknown",
        "deadline_only",
        "unknown",
    ]
    parsed = parse_tuition_bills_html(_tuition_html())
    assert parsed["uploaded_receipt_count"] == 1
    assert parsed["payment_evidence"]["rows"] == [{"bill_index": 0, "state": "outstanding"}]
    assert not payment_evidence([], 0)["rows"]


def test_term_evaluation_history_separates_expiry_from_submission() -> None:
    svc = _evaluation_client(
        verify_payload={"access_token": "ACCESS_TOKEN"},
        pending=[{"id": 7, "name": "可填", "endDatetime": "2027-01-04"}],
        expired=[
            {"id": "7", "planStatus": "Completed"},
            {"id": "8", "planStatus": "Closed"},
            {"id": "9", "planStatus": "Submitted"},
            {"id": "A", "isExpired": True},
        ],
    )
    value = svc.get_teaching_evaluations()
    assert value["pending_count"] == 1
    assert value["pending"][0]["end_at"] == "2027-01-04"
    assert value["completed"] == []
    assert [p["plan_id"] for p in value["expired_without_completion_evidence"]] == ["7", "8", "9", "A"]
    assert value["expired_issue"] is None
    assert value["history_issue"] == "not_in_student_view"
    assert value["all_completed"] is None


def test_pending_empty_unavailable_history_is_unknown() -> None:
    svc = _evaluation_client(
        verify_payload={"access_token": "ACCESS_TOKEN"},
        pending=[],
        expired={"error": "bad"},
    )
    value = svc.get_teaching_evaluations()
    assert value["pending_count"] == value["completed_count"] == 0
    assert value["history_available"] is False
    assert value["completion_evidence"] == "unknown" and "未知" in value["message"]
    assert value["expired_without_completion_evidence"] is None
    assert value["history_issue"] == "not_in_student_view"
    assert value["expired_issue"] == "urp_parse_error"
    assert value["all_completed"] is None


def test_transcript_flags_do_not_treat_false_string_as_authorization() -> None:
    result = parse_student_transcript_html("""
      <script>
      $scope.studentTranscript = [{"IsScoreExist":true,"CanDownloadTranscript":"false","SdrgNewestStatus":"0"},
                                   {"IsScoreExist":true,"CanDownloadTranscript":"pending"}];
      $scope.surveyScoreLimitedDtoList = [{"IsLimitedCheckScore":"false"}];
      </script>""")
    assert result["downloadable_count"] == 0
    assert result["pending_survey_warning"] is False
    assert result["transcripts"][0]["is_latest"] is False
    assert result["transcripts"][1]["download_status"] == "狀態待核實"


def test_guide_and_thesis_rules_do_not_decide_student_eligibility() -> None:
    assert document_guide()["source_url"].startswith("https://registry.cityu.edu.mo/")
    assert "整體下載資格" in document_guide()["scope"]
    milestones = thesis_milestones({"has_plan": False, "tables": []})
    assert milestones["personal_evidence"] == "no_plan_listed"
    assert milestones["personal_stage"] is milestones["defense_eligibility"] is None
    assert [track["pre_review_days_before_defense"] for track in milestones["tracks"]] == [30, 30, 60]
    assert [track["defense_interval"].split()[1] for track in milestones["tracks"]] == ["6", "3", "12"]
    assert thesis_milestones({"has_plan": True, "tables": []})["personal_evidence"] == "unverified"
    assert (
        thesis_milestones({"has_plan": True, "tables": [{"rows": [["A"]]}]})["personal_evidence"]
        == "rows_present"
    )


def _calendar(**kwargs):
    return {
        "calendar": {"academic_year": "2026-2027", "track": kwargs["track"]},
        "events": [
            {"title": "緩考成績公布", "event_type": "grades", "source_page": 2},
            {"title": "教學評價", "event_type": "evaluation", "source_page": 1},
            {"title": "國慶日", "event_type": "holiday", "source_page": 1},
        ],
        "coverage": {"all_pages_read": True, "issues": []},
    }


def _eval(**kwargs):
    return {"ok": True, "history_available": False, "pending": [], "completed": [], **kwargs}


def test_checklist_respects_disabled_tools_and_keeps_partial_results() -> None:
    def raises():
        raise AppError("urp_parse_error", "do not copy this error message")

    values = with_term_checklist(
        _eval(),
        SimpleNamespace(get_academic_records=raises),
        frozenset({"get_student_status"}),
        academic_year="2026-2027",
        track="evening_4_term",
        calendar_loader=_calendar,
    )["term_checklist"]
    assert values["coverage"]["get_academic_records"] == {"status": "failed", "code": "urp_parse_error"}
    assert values["coverage"]["get_student_status"] == {"status": "disabled"}
    assert "do not copy" not in json.dumps(values)
    assert values["calendar"]["source"]["track"] == "evening_4_term"
    assert [row["deferred_exam"] for row in values["calendar"]["events"]] == [True, False]


def test_unknown_calendar_year_does_not_broaden_private_query() -> None:
    result = with_term_checklist(
        _eval(),
        object(),
        frozenset({"list_academic_calendars"}),
        academic_year="",
        track="regular",
        calendar_loader=lambda **kwargs: pytest.fail("disabled source called"),
    )["term_checklist"]
    assert result["coverage"]["read_academic_calendar"]["status"] == "disabled"
    assert result["coverage"]["get_academic_records"]["status"] == "year_unknown"
    assert result["coverage"]["get_student_status"]["status"] == "year_unknown"


def test_server_scenario_and_filtered_pending_checklist() -> None:
    records = _records(_course_row("CS102", "pending", "0"))
    records["semesters"].append(
        {
            "semester": "2025/2026 第一學期",
            "courses": [
                {"course_code": "OLD", "course_name": "OLD", "grade_status": "pending", "gpa_included": False}
            ],
        }
    )
    svc = SimpleNamespace(get_teaching_evaluations=_eval, get_academic_records=lambda: records)
    app = build_server(urp_services=svc, disabled_tools={"get_student_status", "read_academic_calendar"})

    retained = AdapterFixture(urp_services=svc, disabled_tools={"get_student_status", "read_academic_calendar"})

    def call(name, args):
        invoke = retained.invoke if name == "get_teaching_evaluations" else app.call_tool
        return json.loads(asyncio.run(invoke(name, args)).content[0].text)

    assert call("get_teaching_evaluations", {}) == _eval()
    result = call("get_teaching_evaluations", {"include_term_checklist": True, "academic_year": "2026"})
    check = result["term_checklist"]
    assert [row["course_code"] for row in check["grades"]["awaiting_results"]] == ["CS102"]
    assert "OLD" not in json.dumps(check)
    assert "gpa" not in json.dumps(check).lower()
    scenario = call("get_academic_records", {"gpa_scenarios": [{"credits": 3, "grade_points": 0}]})
    assert scenario["gpa_scenario"]["projected_gpa"] == 2


def test_legacy_study_map_false_preserves_why() -> None:
    unpublished = parse_study_map_html("<body><p>培養方案尚未發佈</p></body>")
    malformed = parse_study_map_html("<body><p>暫停服務</p></body>")
    assert unpublished["published"] is malformed["published"] is False
    assert unpublished["publication_state"] == "unpublished"
    assert malformed["publication_state"] == "unknown"


def test_unknown_survey_entries_are_not_an_empty_pending_result() -> None:
    with pytest.raises(AppError, match="缺少可辨識欄位"):
        parse_survey_plans({"data": [{"unexpected": {"status": "ok"}}]})


@pytest.mark.parametrize("year", ["2026-2028", "2026-2026", "invalid", "20266"])
def test_invalid_year_does_not_fetch_other_sources(year) -> None:
    with pytest.raises(AppError) as ex:
        with_term_checklist(
            _eval(),
            object(),
            frozenset(),
            academic_year=year,
            track="regular",
            calendar_loader=lambda **kwargs: pytest.fail("invalid year used"),
        )
    assert ex.value.code == "invalid_academic_year"


def test_gpa_and_status_do_not_use_hidden_or_misleading_text() -> None:
    assert payment_evidence([{"status": "繳清"}], 0)["rows"][0]["state"] == "paid"
    assert payment_evidence([{"status": "未繳清"}], 1)["rows"][0]["state"] == "unknown"
    result = _records(
        _course_row("ABC123", "F", "0").replace("<tr>", "<tr hidden>")
        + _course_row("ABC124", "F", "0").replace("測試課程", "統計<span hidden>hidden</span>")
    )
    assert result["course_count"] == 2
    assert result["semesters"][0]["courses"][-1]["course_name"] == "統計"


def _tc_course(cid=11, *, sem="2026-1", title="测试课程 - A", code="ABC123", role="student"):
    return {
        "id": cid,
        "course_code": "TEACHING-" + code + "-XX",
        "name": title,
        "role": role,
        "semester": {"code": sem},
        "study_completeness": "not requested",
    }


def test_course_candidate_exact_term_and_title_required() -> None:
    records = _records(_course_row("ABC123", "B", "3"))
    tc = SimpleNamespace(
        list_courses=lambda **kwargs: {
            "courses": [
                _tc_course(),
                _tc_course(12, sem="2025-1"),
                _tc_course(13, role="teacher"),
                _tc_course(14, title="Different name"),
                _tc_course(15, code="ABC999"),
            ],
            "complete": True,
            "fetched_at": "2026-12-20T12:00:00Z",
        }
    )
    result = with_course_candidates(records, tc, frozenset())
    assert result["course_reconciliation"]["status"] == "partial"
    assert result["course_reconciliation"]["skipped_course_count"] == 1
    first, second = result["semesters"][0]["courses"]
    assert first["course_match"] == "insufficient_evidence" and not first["course_candidates"]
    assert second["course_match"] == "candidate"
    assert [r["course_id"] for r in second["course_candidates"]] == [11]
    assert "not requested" not in json.dumps(result)
    assert "course_candidates" not in records["semesters"][0]["courses"][1]
    assert result["computed_cumulative_gpa"] == records["computed_cumulative_gpa"]


def test_multiple_sections_remain_ambiguous_unknown_term_not_mapped() -> None:
    records = _records(_course_row("ABC123", "B", "3"))
    tc = SimpleNamespace(
        list_courses=lambda **kwargs: {
            "courses": [_tc_course(), _tc_course(12, title="测试课程 - B")],
            "complete": True,
        }
    )
    result = with_course_candidates(records, tc, frozenset())
    assert result["course_reconciliation"]["status"] == "read"
    row = result["semesters"][0]["courses"][-1]
    assert row["course_match"] == "ambiguous"
    assert [r["course_id"] for r in row["course_candidates"]] == [11, 12]
    records["semesters"][0]["semester"] = "2026/2027 第三學期"
    result = with_course_candidates(records, tc, frozenset())
    assert result["course_reconciliation"]["row_counts"] == {"term_unverified": 2}


def test_mcp_candidate_source_is_opt_in_and_honors_disabled_list() -> None:
    records = _records(_course_row("ABC123", "B", "3"))
    service = SimpleNamespace(get_academic_records=lambda: records)
    tc = SimpleNamespace(list_courses=lambda **kwargs: pytest.fail("denied source called"))
    app = build_server(urp_services=service, tronclass=tc, disabled_tools={"list_courses"})

    async def call(**kwargs):
        return json.loads((await app.call_tool("get_academic_records", kwargs)).content[0].text)

    assert asyncio.run(call()) == records
    result = asyncio.run(call(include_course_candidates=True))
    assert result["course_reconciliation"]["status"] == "disabled"
    assert result["semesters"] == records["semesters"]


def test_course_list_failure_preserves_grade_evidence_only() -> None:
    def failed(**kwargs):
        raise AppError("network_error", "private details")

    records = _records()
    result = with_course_candidates(records, SimpleNamespace(list_courses=failed), frozenset())
    assert result["course_reconciliation"]["status"] == "failed"
    assert result["course_reconciliation"]["code"] == "network_error"
    assert "private details" not in json.dumps(result)
    assert result["semesters"] == records["semesters"]


def test_incomplete_grade_table_cannot_be_a_complete_checklist_or_snapshot() -> None:
    records = _records("<tr><td>ABC123</td><td>未完整顯示</td></tr>")
    assert records["truncated"] is True
    assert records["coverage"]["complete"] is False
    assert records["coverage"]["skipped_rows"] == 1
    assert records["course_count"] == 1
    scenario = with_gpa_scenario(records, [{"credits": 3, "grade_points": 2}])
    assert scenario["gpa_scenario"]["base_coverage"]["complete"] is False
    tc = SimpleNamespace(list_courses=lambda **kwargs: {"complete": True, "courses": []})
    assert with_course_candidates(records, tc, frozenset())["course_reconciliation"]["status"] == "partial"
    term = with_term_checklist(
        _eval(),
        SimpleNamespace(get_academic_records=lambda: records),
        frozenset({"get_student_status"}),
        academic_year="2026",
        track="regular",
        calendar_loader=_calendar,
    )["term_checklist"]
    assert term["coverage"]["get_academic_records"]["status"] == "partial"
    assert "gpa" not in json.dumps(term)


def test_coverage_distinguishes_no_table_data_from_valid_visible_rows() -> None:
    empty = parse_academic_records_html('<table class="detailtable table-primary"></table>')
    assert empty["coverage"]["complete"] is False and empty["course_count"] == 0
    intact = _records("<tr><td>課程代碼</td></tr><tr><td></td></tr>")
    assert intact["coverage"]["complete"] is True and intact["truncated"] is False
