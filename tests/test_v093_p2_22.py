"""Regression tests for Issue #13 P2-22 survey envelopes and thesis headers."""

from __future__ import annotations

from typing import Any

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import (
    parse_survey_plans,
    parse_thesis_search_result_html,
)


def _assert_survey_parse_error(payload: Any) -> None:
    with pytest.raises(AppError) as err:
        parse_survey_plans(payload)
    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "payload",
    [
        {"success": 0, "data": []},
        {"success": 0, "data": [{"id": "p1"}]},
        {"success": "0", "data": []},
        {"success": False, "data": []},
        {"Success": False},
        {"Success": False, "Data": []},
        {"success": None, "ok": False},
        {"success": None, "ok": False, "data": []},
        {"ok": "false", "success": None},
    ],
)
def test_p2_22_survey_false_success_flags_are_rejected(payload: Any) -> None:
    _assert_survey_parse_error(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"ProblemDetails": {"title": "Server error", "status": 500}},
        {"problem_details": {"title": "Server error"}},
        {
            "type": "https://tools.ietf.org/html/rfc7231#section-6.5.1",
            "title": "An error occurred",
            "detail": "Survey service unavailable",
        },
        {"type": "about:blank", "title": "Bad Request"},
        {"Error": "boom"},
        {"Errors": ["invalid user"]},
        {"ErrorMessage": "failed"},
        {"Code": 500, "Data": None},
    ],
)
def test_p2_22_survey_problem_details_and_error_keys_are_rejected(
    payload: Any,
) -> None:
    _assert_survey_parse_error(payload)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        "",
        "not a survey envelope",
        0,
        1.5,
        True,
        False,
    ],
)
def test_p2_22_survey_non_container_json_is_rejected(payload: Any) -> None:
    _assert_survey_parse_error(payload)


@pytest.mark.parametrize("code_value", ["--5", "²", "-5", "500", "error"])
def test_p2_22_survey_malformed_code_string_is_wrapped(code_value: str) -> None:
    with pytest.raises(AppError) as err:
        parse_survey_plans({"code": code_value, "data": []})
    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ([], []),
        ({"code": 200, "data": []}, []),
        ({"code": "200", "data": []}, []),
        ({"code": "0", "items": []}, []),
        ({"status": "ok", "plans": []}, []),
        ({"success": True, "ok": 1, "data": [{"id": "p1", "name": "課程評價"}]}, None),
        ({"Success": True, "Data": [{"id": "p2", "name": "Teaching evaluation"}]}, None),
        ({"error": False, "data": []}, []),
        ({"ProblemDetails": None, "data": []}, []),
    ],
)
def test_p2_22_survey_valid_envelopes_still_parse(
    payload: Any, expected: list[dict[str, Any]] | None
) -> None:
    plans = parse_survey_plans(payload)
    if expected is not None:
        assert plans == expected
    else:
        assert len(plans) == 1
        assert plans[0]["plan_id"] in {"p1", "p2"}


def test_p2_22_survey_bare_list_is_still_supported() -> None:
    plans = parse_survey_plans([{"id": "p1", "name": "課程評價"}])
    assert plans == [{"plan_id": "p1", "name": "課程評價"}]


def _thesis_result_html(headers: list[str], row: list[str]) -> str:
    header_cells = "".join(f"<th>{header}</th>" for header in headers)
    data_cells = "".join(f"<td>{cell}</td>" for cell in row)
    return f"""
    <table id="tblList">
      <tr>{header_cells}</tr>
      <tr>{data_cells}</tr>
    </table>
    """


def test_p2_22_thesis_search_accepts_simplified_chinese_headers() -> None:
    html = _thesis_result_html(
        ["序号", "论文题目", "作者", "指导教授", "年度", "学位", "电子全文"],
        [
            "1",
            '<a href="/thesisManagement/ThesBase/TopicDetail/18113">论文 A</a>',
            "作者甲",
            "指导乙",
            "2023",
            "硕士",
            "下载",
        ],
    )
    result = parse_thesis_search_result_html(html)
    assert result == {
        "total_results": 1,
        "results": [
            {
                "thesis_id": 18113,
                "title": "论文 A",
                "author": "作者甲",
                "advisor": "指导乙",
                "year": "2023",
                "degree": "硕士",
                "fulltext_status": "下载",
            }
        ],
    }


def test_p2_22_thesis_search_accepts_english_headers() -> None:
    html = _thesis_result_html(
        ["No.", "Thesis Title", "Author", "Supervisor", "Year", "Degree", "Full Text"],
        [
            "1",
            '<a href="/thesisManagement/ThesBase/TopicDetail/20242">Thesis B</a>',
            "Author B",
            "Supervisor B",
            "2024",
            "Master",
            "Download",
        ],
    )
    result = parse_thesis_search_result_html(html)
    assert result["total_results"] == 1
    assert result["results"][0]["thesis_id"] == 20242
    assert result["results"][0]["title"] == "Thesis B"
    assert result["results"][0]["author"] == "Author B"
    assert result["results"][0]["advisor"] == "Supervisor B"
    assert result["results"][0]["year"] == "2024"
    assert result["results"][0]["degree"] == "Master"
    assert result["results"][0]["fulltext_status"] == "Download"


@pytest.mark.parametrize(
    ("headers", "row"),
    [
        (
            ["序號", "論文名稱", "作者", "指導老師", "年份", "學位類別", "全文"],
            [
                "1",
                '<a href="/TopicDetail/303">論文 C</a>',
                "作者丙",
                "老師丙",
                "2025",
                "博士",
                "下載",
            ],
        ),
        (
            ["序號", "论文名称", "作者", "指导教师", "毕业年度", "学位类别", "全文下载"],
            [
                "1",
                '<a href="/TopicDetail/303">论文 C</a>',
                "作者丙",
                "老师丙",
                "2025",
                "博士",
                "下载",
            ],
        ),
        (
            ["No.", "Title", "Author", "Advisor", "Graduation Year", "Degree Type", "Full Text"],
            [
                "1",
                '<a href="/TopicDetail/303">Thesis C</a>',
                "Author C",
                "Advisor C",
                "2025",
                "PhD",
                "Download",
            ],
        ),
    ],
)
def test_p2_22_thesis_search_accepts_header_aliases_and_annotations(
    headers: list[str], row: list[str]
) -> None:
    result = parse_thesis_search_result_html(_thesis_result_html(headers, row))
    assert result["total_results"] == 1
    parsed = result["results"][0]
    assert parsed["thesis_id"] == 303
    assert parsed["author"] == row[2]
    assert parsed["advisor"] == row[3]
    assert parsed["year"] == row[4]
    assert parsed["degree"] == row[5]
    assert parsed["fulltext_status"] == row[6]


def test_p2_22_thesis_search_handles_bilingual_headers_and_reordered_columns() -> None:
    html = _thesis_result_html(
        ["Degree / 學位", "Thesis Title / 論文題目", "Author / 作者", "Year / 年度"],
        [
            "Master",
            '<a href="/TopicDetail/404">Bilingual Thesis</a>',
            "Author D",
            "2026",
        ],
    )
    result = parse_thesis_search_result_html(html)
    assert result["total_results"] == 1
    parsed = result["results"][0]
    assert parsed["thesis_id"] == 404
    assert parsed["title"] == "Bilingual Thesis"
    assert parsed["author"] == "Author D"
    assert parsed["degree"] == "Master"
    assert parsed["year"] == "2026"
    assert parsed["advisor"] == ""
    assert parsed["fulltext_status"] == ""
