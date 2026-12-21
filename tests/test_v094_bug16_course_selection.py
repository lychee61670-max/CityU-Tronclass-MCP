"""Regression tests for Issue #14 P1 BUG-16 course-selection header and total rows."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp.urp_records import parse_course_selection_html


def _table(rows: str) -> str:
    return f"""
    <html><body>
      <table id="tblStepResultList">
        <tr>
          <td>學號：S00000000 姓名：測試同學</td>
          <td>系級：金融學學士學位課程 2 年級</td>
          <td>列印日期：2026年12月17日</td>
        </tr>
        {rows}
      </table>
    </body></html>
    """


def _data_row(
    *,
    name: str = "公司金融",
    code: str = "FIN201-A",
    credits: str = "3.0",
    first_cell: str = "<td>1</td>",
) -> str:
    return (
        f"<tr>{first_cell}<td>{name}</td><td>{code}</td><td>{credits}</td>"
        "<td>3</td><td>王老師</td><td>星期二 12:00-14:45</td><td>GDC-G411</td></tr>"
    )


@pytest.mark.parametrize(
    "header_row",
    [
        (
            "<tr><th>序号</th><th>科目名称</th><th>科目代号</th><th>学分</th>"
            "<th>学时</th><th>任课老师</th><th>上课时段</th><th>教室</th></tr>"
        ),
        (
            "<tr><th>No.</th><th>Course Name</th><th>Course Code</th><th>Credits</th>"
            "<th>Hours</th><th>Instructor</th><th>Schedule</th><th>Classroom</th></tr>"
        ),
        (
            "<tr><td>序号</td><td>科目名称</td><td>科目代号</td><td>学分</td>"
            "<td>学时</td><td>任课老师</td><td>上课时段</td><td>教室</td></tr>"
        ),
        (
            "<tr><td>No.</td><td>Course Name</td><td>Course Code</td><td>Credits</td>"
            "<td>Hours</td><td>Instructor</td><td>Schedule</td><td>Classroom</td></tr>"
        ),
        (
            "<tr><th>任意列一</th><th>任意列二</th><th>任意列三</th><th>任意列四</th>"
            "<th>任意列五</th><th>任意列六</th><th>任意列七</th><th>任意列八</th></tr>"
        ),
    ],
)
def test_bug16_skips_simplified_english_and_pure_th_header_rows(header_row: str) -> None:
    result = parse_course_selection_html(_table(header_row + _data_row()))

    assert result["course_count"] == 1
    assert result["total_credits"] == 3.0
    assert [course["course_name"] for course in result["courses"]] == ["公司金融"]


def test_bug16_skips_tfoot_rows_even_without_total_label() -> None:
    html = _table(
        _data_row(credits="3.0")
        + _data_row(name="投資學", credits="2.0", first_cell="<td>2</td>")
        + (
            "<tfoot><tr><td>99</td><td>表尾不應計入</td><td>FOOT999</td>"
            "<td>99.0</td><td>9</td><td>表尾</td><td>星期五</td><td>G999</td></tr></tfoot>"
        )
    )

    result = parse_course_selection_html(html)

    assert result["course_count"] == 2
    assert result["total_credits"] == 5.0
    assert [course["course_name"] for course in result["courses"]] == ["公司金融", "投資學"]


def test_bug16_skips_thead_rows_even_when_header_cells_use_td() -> None:
    html = _table(
        (
            "<thead><tr><td>任意列一</td><td>任意列二</td><td>任意列三</td>"
            "<td>任意列四</td><td>任意列五</td><td>任意列六</td>"
            "<td>任意列七</td><td>任意列八</td></tr></thead>"
        )
        + _data_row()
    )

    result = parse_course_selection_html(html)

    assert result["course_count"] == 1
    assert result["total_credits"] == 3.0
    assert result["courses"][0]["course_name"] == "公司金融"


@pytest.mark.parametrize(
    "total_row",
    [
        (
            "<tr><td>合計</td><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr>"
        ),
        (
            "<tr><td>總計</td><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr>"
        ),
        (
            "<tr><td>总计</td><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr>"
        ),
        (
            "<tr><td>合计：</td><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr>"
        ),
        (
            "<tr><td>TOTAL</td><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr>"
        ),
        (
            "<tr><th scope=\"row\">Total:</th><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr>"
        ),
    ],
)
def test_bug16_skips_traditional_simplified_and_english_total_rows(total_row: str) -> None:
    result = parse_course_selection_html(_table(_data_row() + total_row))

    assert result["course_count"] == 1
    assert result["total_credits"] == 3.0
    assert result["courses"][0]["course_name"] == "公司金融"


def test_bug16_keeps_real_data_row_with_th_scope_row_and_td_cells() -> None:
    row_with_row_header = _data_row(first_cell='<th scope="row">1</th>')
    result = parse_course_selection_html(_table(row_with_row_header))

    assert result["course_count"] == 1
    assert result["total_credits"] == 3.0
    assert result["courses"] == [
        {
            "no": "1",
            "course_name": "公司金融",
            "course_code": "FIN201-A",
            "credits": 3.0,
            "hours": "3",
            "instructor": "王老師",
            "schedule_text": "星期二 12:00-14:45",
            "classroom": "GDC-G411",
        }
    ]


@pytest.mark.parametrize(
    "course_name",
    [
        "合計學導論",
        "總計方法",
        "总计学",
        "Total Quality Management",
        "Total",
    ],
)
def test_bug16_total_label_substrings_or_course_name_text_do_not_drop_courses(
    course_name: str,
) -> None:
    result = parse_course_selection_html(_table(_data_row(name=course_name)))

    assert result["course_count"] == 1
    assert result["total_credits"] == 3.0
    assert result["courses"][0]["course_name"] == course_name


def test_bug16_end_to_end_meta_and_only_real_courses_are_returned() -> None:
    html = _table(
        (
            "<thead><tr><th>序号</th><th>科目名称</th><th>科目代号</th><th>学分</th>"
            "<th>学时</th><th>任课老师</th><th>上课时段</th><th>教室</th></tr></thead>"
        )
        + "<tbody>"
        + _data_row()
        + (
            "<tr><td>合計</td><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr>"
        )
        + "</tbody>"
        + (
            "<tfoot><tr><td>總計</td><td></td><td></td><td>3.0</td>"
            "<td></td><td></td><td></td><td></td></tr></tfoot>"
        )
    )

    result = parse_course_selection_html(html)

    assert result["program_grade"] == "金融學學士學位課程 2 年級"
    assert result["printed_date"] == "2026年12月17日"
    assert result["course_count"] == 1
    assert result["total_credits"] == 3.0
    assert "S00000000" not in str(result)
    assert "測試同學" not in str(result)
