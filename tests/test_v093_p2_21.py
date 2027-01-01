"""Regression tests for Issue #13 P2-21 study map, tutoring, and course-selection envelopes."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, urp_records
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import parse_course_selection_step
from cityu_tronclass_mcp.urp_records import (
    extract_sir_schedule_bootstrap,
    parse_study_map_html,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


class _AppTc:
    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        if "教師輔導時間查詢" in keywords:
            return "https://urp.cityu.edu.mo/SirSchedule/Student/SirScheduleSearch"
        return None


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp",
                    domain=config.URP_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def test_p2_21_study_map_ignores_hidden_and_script_unpublished_markers() -> None:
    result = parse_study_map_html(
        """
        <html><body><div id="content">
          <label hidden>隱藏錯誤標籤</label>
          <label>金融學學士學位課程</label>
          <script>var status = "培養方案尚未發佈";</script>
          <style>.banner::after { content: "尚未發佈"; }</style>
          <div style="display: none">培養方案尚未發佈</div>
          <span hidden>尚未发布</span>
          <span style="visibility:hidden">尚未發佈</span>
          <template>尚未發佈</template>
          <table>
            <tr><th>科目</th><th>學分</th></tr>
            <tr><td>計量金融</td><td>3</td></tr>
          </table>
        </div></body></html>
        """
    )
    assert result["program_name"] == "金融學學士學位課程"
    assert result["published"] is True
    assert result["tables"] == [[["科目", "學分"], ["計量金融", "3"]]]


def test_p2_21_study_map_visible_marker_does_not_hide_real_tables() -> None:
    result = parse_study_map_html(
        """
        <div id="content">
          <label>金融學學士學位課程</label>
          <p>培養方案尚未發佈，請耐心等待。</p>
          <table>
            <tr><th>科目</th><th>學分</th></tr>
            <tr><td>計量金融</td><td>3</td></tr>
          </table>
        </div>
        """
    )
    assert result["published"] is True
    assert result["message"] == "已取得培養方案內容"
    assert result["tables"] == [[["科目", "學分"], ["計量金融", "3"]]]


@pytest.mark.parametrize(
    "html",
    [
        "",
        "<html><body></body></html>",
        '<html><body><div id="content"></div></body></html>',
        '<html><body><div id="content"><p>系統發生錯誤，請稍後再試。</p></div></body></html>',
        '<html><body><div id="content"><script>var error = "尚未發佈";</script></div></body></html>',
    ],
)
def test_p2_21_study_map_blank_or_error_page_is_not_reported_published(html: str) -> None:
    result = parse_study_map_html(html)
    assert result["published"] is False
    assert result["tables"] == []
    assert "已取得" not in result["message"]


def test_p2_21_study_map_label_only_fragment_is_not_claimed_published() -> None:
    result = parse_study_map_html(
        '<html><body><div id="content"><label>金融學學士</label></div></body></html>'
    )
    assert result["program_name"] == "金融學學士"
    assert result["published"] is False
    assert result["tables"] == []


def test_p2_21_study_map_nested_table_rows_not_duplicated_and_still_redacted() -> None:
    result = parse_study_map_html(
        """
        <div id="content">
          <label>金融學學士學位課程</label>
          <table class="layout">
            <tr><td colspan="4">
              <table class="courses">
                <tr><th>學生姓名</th><th>電郵</th><th>科目</th><th>學分</th></tr>
                <tr><td>張三</td><td>fixture47@example.invalid</td><td>財務管理</td><td>3</td></tr>
              </table>
            </td></tr>
          </table>
        </div>
        """
    )
    assert result["published"] is True
    assert result["tables"] == [
        [
            ["學生姓名", "電郵", "科目", "學分"],
            ["<redacted>", "<redacted>", "財務管理", "3"],
        ]
    ]
    dumped = json.dumps(result, ensure_ascii=False)
    assert dumped.count("財務管理") == 1
    assert "張三" not in dumped
    assert "fixture47@example.invalid" not in dumped


def test_p2_21_study_map_nested_table_inside_content_cell_keeps_only_own_text() -> None:
    result = parse_study_map_html(
        """
        <div id="content"><label>金融學學士</label><table>
          <tr><td>必修課程<table>
            <tr><th>科目</th><th>學分</th></tr>
            <tr><td>公司金融</td><td>3</td></tr>
          </table></td></tr>
        </table></div>
        """
    )
    dumped = json.dumps(result["tables"], ensure_ascii=False)
    assert dumped.count("公司金融") == 1
    assert result["tables"][0] == [["必修課程"]]
    assert result["tables"][1] == [["科目", "學分"], ["公司金融", "3"]]


@pytest.mark.parametrize(
    ("week_days_js", "expected"),
    [
        ('"not-a-list"', []),
        ('{"Date": "01/12/2026"}', []),
        (
            '[null, "bad", 42, {"WeekDayName": "星期一", "Date": "01/12/2026"}, {"Date": null}]',
            [{"WeekDayName": "星期一", "Date": "01/12/2026"}, {"Date": None}],
        ),
        ("null", []),
    ],
)
def test_p2_21_sir_bootstrap_normalizes_null_year_and_malformed_week_days(
    week_days_js: str,
    expected: list[dict[str, Any]],
) -> None:
    boot = extract_sir_schedule_bootstrap(
        f"""
        <script>
        function SirScheduleSearchCtrl($scope) {{
          $scope.SemeYear = null;
          $scope.Semester = {{"SemeYear": null, "Semester": "10"}};
          $scope.WeekDays = {week_days_js};
          $scope.AllDepts = [{{"Id": "FOF", "Name": "金融學院"}}];
        }}
        </script>
        """
    )
    assert boot["seme_year"] == ""
    assert boot["week_days"] == expected


def _tutoring_client(
    bootstrap_html: str,
    payload: Any,
    *,
    captured: dict[str, str],
) -> UrpServicesClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/SirSchedule/Student/SirScheduleSearch":
            return httpx.Response(200, text=bootstrap_html)
        if request.url.path in {
            "/SirSchedule/Student/SearchByStudent",
            "/SirSchedule/Student/SearchSirTimetables",
        }:
            captured.update({key: value for key, value in request.url.params.items()})
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_AppTc(),  # type: ignore[arg-type]
    )


def test_p2_21_tutoring_null_scope_year_falls_back_to_semester_year() -> None:
    captured: dict[str, str] = {}
    bootstrap = """
    <script>
    function SirScheduleSearchCtrl($scope) {
      $scope.SemeYear = null;
      $scope.Semester = {"SemeYear": 2025, "Semester": "20", "Name": "第二學期"};
      $scope.WeekDays = [
        null,
        "bad",
        {"WeekDayName": "星期一", "Date": "01/12/2025"},
        {"WeekDayName": "星期五", "Date": null},
        {"WeekDayName": "星期五", "Date": "05/12/2025"}
      ];
      $scope.AllDepts = [{"Id": "FOF", "Name": "金融學院"}];
    }
    </script>
    """
    client = _tutoring_client(
        bootstrap,
        {"Sirs": [], "TimePeriods": []},
        captured=captured,
    )
    result = client.search_teacher_tutoring()
    assert captured["semeYear"] == "2025"
    assert captured["semester"] == "20"
    assert captured["mondayDate"] == "01/12/2025"
    assert captured["fridayDate"] == "05/12/2025"
    assert result["academic_year"] == "2025"
    assert result["teacher_count"] == 0
    assert "None" not in captured.values()


def test_p2_21_tutoring_missing_years_uses_current_year_and_tolerates_non_dict_week_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_datetime = urp_records.datetime

    class _FixedDateTime(real_datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return cls(2031, 7, 1, 12, 0, tzinfo=tz)

    monkeypatch.setattr(urp_records, "datetime", _FixedDateTime)
    captured: dict[str, str] = {}
    client = _tutoring_client(
        """
        <script>
        function SirScheduleSearchCtrl($scope) {
          $scope.SemeYear = null;
          $scope.Semester = {"SemeYear": null, "Semester": "10"};
          $scope.WeekDays = {"not": "a list"};
          $scope.AllDepts = [];
        }
        </script>
        """,
        {"Sirs": [], "TimePeriods": []},
        captured=captured,
    )
    result = client.search_teacher_tutoring()
    assert captured["semeYear"] == "2031"
    assert captured["mondayDate"] == ""
    assert captured["fridayDate"] == ""
    assert result["academic_year"] == "2031"
    assert result["week_days"] == []


@pytest.mark.parametrize(
    ("payload", "expected_code"),
    [
        ({"success": False, "message": "maintenance"}, "urp_parse_error"),
        ({"Success": "0", "Sirs": []}, "urp_parse_error"),
        ({"ok": False, "Sirs": [], "TimePeriods": []}, "urp_parse_error"),
        ({"Errors": ["invalid session"], "Sirs": []}, "urp_parse_error"),
        ({"ErrorMessage": "failed", "Sirs": []}, "urp_parse_error"),
        ({"StatusCode": 500, "Sirs": []}, "urp_parse_error"),
        ({"code": "--5", "Sirs": []}, "urp_parse_error"),
        ({"ProblemDetails": {"title": "Server error", "status": 500}}, "urp_parse_error"),
        (
            {"type": "https://tools.ietf.org/html/rfc7231#section-6.5.1", "title": "Error"},
            "urp_parse_error",
        ),
        ({"Message": "not a valid tutoring payload"}, "urp_parse_error"),
        ({"Sirs": "not-a-list"}, "urp_parse_error"),
        ([], "urp_parse_error"),
        (None, "invalid_json"),
    ],
)
def test_p2_21_tutoring_error_or_malformed_json_is_not_silent_zero(
    payload: Any,
    expected_code: str,
) -> None:
    client = _tutoring_client(
        """
        <script>$scope.SemeYear = 2026;
        $scope.Semester = {"SemeYear": 2026, "Semester": "10"};
        $scope.WeekDays = []; $scope.AllDepts = [];</script>
        """,
        payload,
        captured={},
    )
    with pytest.raises(AppError) as err:
        client.search_teacher_tutoring()
    assert err.value.code == expected_code


def test_p2_21_tutoring_valid_empty_envelope_still_returns_zero() -> None:
    captured: dict[str, str] = {}
    client = _tutoring_client(
        """
        <script>$scope.SemeYear = 2026;
        $scope.Semester = {"SemeYear": 2026, "Semester": "10"};
        $scope.WeekDays = []; $scope.AllDepts = [];</script>
        """,
        {
            "error": False,
            "success": True,
            "StatusCode": 200,
            "Sirs": [],
            "TimePeriods": [],
        },
        captured=captured,
    )
    result = client.search_teacher_tutoring(scope="all_teachers")
    assert result["ok"] is True
    assert result["teacher_count"] == 0
    assert result["teachers"] == []
    assert captured["semeYear"] == "2026"


@pytest.mark.parametrize(
    "payload",
    [
        {"success": False, "message": "not in selection period"},
        {"Success": "0", "ScasStepTargetDtos": []},
        {"ok": False, "success": None, "SemeYear": 2026},
        {"error": "maintenance"},
        {"Errors": ["invalid user"], "SemeYear": 2026},
        {"ErrorMessage": "failed"},
        {"Code": 500, "SemeYear": 2026},
        {"StatusCode": "401", "ScasStepTargetDtos": []},
        {"code": "²", "SemeYear": 2026},
        {"code": "--5", "SemeYear": 2026},
        {"errorCode": "E42", "SemeYear": 2026},
        {"ProblemDetails": {"title": "Server error", "status": 500}},
        {"type": "https://tools.ietf.org/html/rfc7231#section-6.5.1", "title": "Error"},
    ],
)
def test_p2_21_course_selection_error_envelopes_raise_app_error(payload: Any) -> None:
    with pytest.raises(AppError) as err:
        parse_course_selection_step(payload)
    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize("payload", [{}, {"Message": "not a selection payload"}])
def test_p2_21_course_selection_missing_fields_raises_schema_error(payload: dict[str, Any]) -> None:
    with pytest.raises(AppError) as err:
        parse_course_selection_step(payload)
    assert err.value.code == "unexpected_upstream_schema"


@pytest.mark.parametrize("payload", [None, [], "error", 500])
def test_p2_21_course_selection_non_dict_keeps_schema_error(payload: Any) -> None:
    with pytest.raises(AppError) as err:
        parse_course_selection_step(payload)
    assert err.value.code == "unexpected_upstream_schema"


def test_p2_21_course_selection_valid_envelope_still_parses() -> None:
    parsed = parse_course_selection_step(
        {
            "error": False,
            "Success": True,
            "errorCode": "0",
            "StatusCode": 200,
            "SemeYear": 2026,
            "SemeSter": "20",
            "ScasNo": 1126,
            "StepNo": 3,
            "StepEnterType": "VLUN",
            "ScasTitle": "選課",
            "StepTitle": "正式階段",
            "ScasStepTargetDtos": [
                {
                    "TargetName": "金融學院",
                    "SemeGrade": "3",
                    "Status": "進行中",
                    "IsDisplay": True,
                }
            ],
        }
    )
    assert parsed["academic_year"] == 2026
    assert parsed["semester"] == "第二學期"
    assert parsed["enter_type_label"] == "志願加選"
    assert parsed["targets"][0]["target_name"] == "金融學院"
