"""Privacy boundaries in the first row of URP's course selection table."""

import json

import pytest

from cityu_tronclass_mcp.urp_records import parse_course_selection_html


@pytest.mark.parametrize(
    "cells",
    [
        ["學號：ID_MARK", "系級：ABC", "姓名：NAME_MARK", "列印日期：2026年12月17日"],
        ["姓名：NAME_MARK", "系級：ABC", "學號：ID_MARK", "列印日期：2026年12月17日"],
        ["系級：ABC", "列印日期：2026年12月17日", "姓名：NAME_MARK", "學號：ID_MARK"],
        ["系級：ABC 姓名：NAME_MARK 列印日期：2026年12月17日 學號：ID_MARK"],
        ["学号:ID_MARK列印日期:2026年12月17日系級:ABC姓名:NAME_MARK"],
    ],
)
def test_metadata_respects_cells_and_inline_labels(cells: list[str]) -> None:
    metadata = "".join(f"<td>{cell}</td>" for cell in cells)
    result = parse_course_selection_html(
        f'<table id="tblStepResultList"><tr>{metadata}</tr>'
        "<tr><td>1</td><td>公司金融</td><td>FIN201</td><td>3</td>"
        "<td>3</td><td>Teacher</td><td>星期二</td></tr></table>"
    )

    serialized = json.dumps(result, ensure_ascii=False)
    assert "NAME_MARK" not in serialized
    assert "ID_MARK" not in serialized
    assert result["program_grade"] == "ABC"
    assert result["printed_date"] == "2026年12月17日"
    assert result["total_credits"] == 3
    assert [course["course_code"] for course in result["courses"]] == ["FIN201"]


def test_ambiguous_metadata_is_omitted_without_borrowing_an_adjacent_cell() -> None:
    result = parse_course_selection_html(
        '<table id="tblStepResultList"><tr>'
        "<td>系級：</td><td>NAME_MARK</td><td>列印日期：2026年12月17日 其他：ID_MARK</td>"
        "</tr></table>"
    )
    assert result["program_grade"] == result["printed_date"] == ""
    assert "_MARK" not in json.dumps(result)


def test_header_layout_table_and_unlabelled_lines_never_become_course_data():
    html = """
    <table id="tblStepResultList"><tbody>
      <tr>
        <td><table><tr>
          <td>學號</td><td>ID_MARK</td><td>姓名</td><td>NAME_MARK</td>
          <td>系級</td><td>ABC</td><td>列印日期</td><td>2026年12月17日</td>
        </tr></table></td>
        <td><b>系級：</b>ABC<br/>NAME_MARK</td>
        <td>列印日期：2026年12月17日<div>NAME_MARK</div></td>
      </tr>
      <tr><td>1</td><td>金融</td><td>FIN201</td><td>3</td><td>3</td><td>Teacher</td><td>五</td></tr>
    </tbody></table>
    """
    result = parse_course_selection_html(html)
    assert "_MARK" not in json.dumps(result)
    assert result["course_count"] == 1 and result["courses"][0]["course_code"] == "FIN201"
    assert result["program_grade"] == "ABC"
    assert result["printed_date"] == "2026年12月17日"


def test_spaced_identity_labels_and_unknown_date_suffix():
    result = parse_course_selection_html(
        '<table id="tblStepResultList"><tr><td>系級：ABC 姓 名 NAME_MARK</td>'
        "<td>列印日期：2026年12月17日 NAME_MARK</td></tr></table>"
    )
    assert "_MARK" not in json.dumps(result)
    assert result["program_grade"] == "ABC"
