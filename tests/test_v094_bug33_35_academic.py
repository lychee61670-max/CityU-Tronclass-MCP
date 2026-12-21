"""Regression tests for v0.9.4 BUG-33/34/35 URP academic edge cases."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import (
    parse_student_transcript_html,
    parse_thesis_search_result_html,
    sanitize_student_text,
)


def _transcript_html(*, warning_markup: str = "", limited: str = "[]") -> str:
    return f"""
    <html><body>
      {warning_markup}
      <script>
        $scope.studentTranscript = [];
        $scope.surveyScoreLimitedDtoList = {limited};
      </script>
    </body></html>
    """


def test_bug33_hidden_survey_warning_with_empty_limited_list_is_ignored() -> None:
    html = _transcript_html(
        warning_markup=(
            '<div style="display: none">尚有未完成的問卷</div>'
            '<span hidden>尚有未完成的問卷</span>'
        )
    )
    transcript = parse_student_transcript_html(html)
    assert transcript["pending_survey_warning"] is False
    assert transcript["score_view_limited_semesters"] == []


def test_bug33_visible_survey_warning_is_used_as_fallback() -> None:
    html = _transcript_html(
        warning_markup="<span>尚有未完成的問卷，請盡快完成。</span>"
    )
    transcript = parse_student_transcript_html(html)
    assert transcript["pending_survey_warning"] is True


def test_bug33_limited_semesters_take_priority_over_missing_text() -> None:
    html = _transcript_html(
        limited='[{"SemeYear": 2025, "Semester": "10", "IsLimitedCheckScore": true}]'
    )
    transcript = parse_student_transcript_html(html)
    assert transcript["pending_survey_warning"] is True
    assert transcript["score_view_limited_semesters"] == [
        {"academic_year": 2025, "semester": "第一學期"}
    ]


def test_bug34_row_header_th_does_not_shift_columns() -> None:
    html = """
    <table id="tblList">
      <tr>
        <th>序號</th><th>論文題目</th><th>作者</th><th>指導教授</th>
        <th>年度</th><th>學位</th><th>電子全文</th>
      </tr>
      <tr>
        <th scope="row">1</th>
        <td><a href="/thesisManagement/ThesBase/TopicDetail/18113">論文 A</a></td>
        <td>作者甲</td><td>指導乙</td><td>2023</td><td>碩士</td><td>下載</td>
      </tr>
    </table>
    """
    result = parse_thesis_search_result_html(html)
    assert result == {
        "total_results": 1,
        "results": [
            {
                "thesis_id": 18113,
                "title": "論文 A",
                "author": "作者甲",
                "advisor": "指導乙",
                "year": "2023",
                "degree": "碩士",
                "fulltext_status": "下載",
            }
        ],
    }


def test_bug34_all_th_rows_are_skipped_as_headers() -> None:
    html = """
    <table id="tblList">
      <tr>
        <th>序號</th><th>論文題目</th><th>作者</th><th>指導教授</th>
        <th>年度</th><th>學位</th><th>電子全文</th>
      </tr>
      <tr>
        <th>序號</th><th>論文題目</th><th>作者</th><th>指導教授</th>
        <th>年度</th><th>學位</th><th>電子全文</th>
      </tr>
      <tr>
        <td>1</td>
        <td><a href="/TopicDetail/20242">Thesis B</a></td>
        <td>Author B</td><td>Supervisor B</td><td>2024</td><td>Master</td><td>Download</td>
      </tr>
    </table>
    """
    result = parse_thesis_search_result_html(html)
    assert result["total_results"] == 1
    assert result["results"][0]["thesis_id"] == 20242
    assert result["results"][0]["title"] == "Thesis B"


def test_bug34_nonempty_table_without_title_column_raises_parse_error() -> None:
    html = """
    <table id="tblList">
      <tr><th>序號</th><th>作者</th><th>年度</th><th>學位</th></tr>
      <tr><td>1</td><td>作者甲</td><td>2023</td><td>碩士</td></tr>
    </table>
    """
    with pytest.raises(AppError) as err:
        parse_thesis_search_result_html(html)
    assert err.value.code == "urp_parse_error"


def test_bug34_empty_table_still_raises_parse_error() -> None:
    with pytest.raises(AppError) as err:
        parse_thesis_search_result_html("<table id='tblList'></table>")
    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "text",
    [
        "Program Name: Bachelor of Finance",
        "Course Name: Macroeconomics",
        "Advisor Name: Prof. Li",
        "Adviser Name: Prof. Wong",
        "File Name: report.pdf",
        "Department Name: Finance",
        "Degree Name: Master of Science",
    ],
)
def test_bug35_non_person_english_name_labels_are_not_redacted(text: str) -> None:
    assert sanitize_student_text(text) == text


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Name: Chan Tai Man", "Chan Tai Man"),
        ("Student Name: Alice Wong", "Alice Wong"),
        ("Student ID: S00000001", "S00000001"),
        ("姓名：陳大文", "陳大文"),
    ],
)
def test_bug35_person_name_labels_are_still_redacted(text: str, secret: str) -> None:
    sanitized = sanitize_student_text(text)
    assert secret not in sanitized
    assert "<redacted>" in sanitized


def test_bug35_mixed_text_redacts_real_name_without_touching_program_name() -> None:
    text = "Program Name: Bachelor of Finance, Name: Chan Tai Man"
    sanitized = sanitize_student_text(text)
    assert "Program Name: Bachelor of Finance" in sanitized
    assert "Chan Tai Man" not in sanitized
    assert "Name：<redacted>" in sanitized
