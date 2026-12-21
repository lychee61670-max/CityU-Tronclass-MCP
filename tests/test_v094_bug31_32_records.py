"""Offline regressions for Issue #14 P2 BUG-31 and BUG-32."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp.urp_records import (
    parse_academic_records_html,
    parse_tuition_bills_html,
)


def _grades_html(rows: str) -> str:
    return f"""
    <html><body>
      <table class="detailtable table-primary">
        <tr><td colspan="7">2026/2027 第一學期</td></tr>
        <tr><td colspan="7">
          <table class="outer inner">
            <tr>
              <td>CS101</td><td>程式設計</td><td>必修</td>
              <td>3.0</td><td>A</td><td>4.0</td><td></td>
            </tr>
            {rows}
          </table>
        </td></tr>
      </table>
    </body></html>
    """


def _course_row(
    code: str,
    grade: str,
    gpa: str,
    *,
    credits: str = "3.0",
) -> str:
    return (
        f"<tr><td>{code}</td><td>測試課程</td><td>必修</td>"
        f"<td>{credits}</td><td>{grade}</td><td>{gpa}</td><td></td></tr>"
    )


def test_bug31_pending_zero_gpa_is_none_and_excluded_from_gpa() -> None:
    result = parse_academic_records_html(
        _grades_html(_course_row("FIN201", "尚無成績", "0.0"))
    )

    semester = result["semesters"][0]
    pending = semester["courses"][1]
    assert result["pending_count"] == 1
    assert result["total_credits"] == 6.0
    assert result["graded_credits"] == 3.0
    assert semester["semester_gpa"] == 4.0
    assert result["computed_cumulative_gpa"] == 4.0
    assert pending["gpa"] is None


@pytest.mark.parametrize(
    "grade",
    ["P", "NP", "EX", "W", "合格", "不合格", "通過", "不通過", "免修"],
)
def test_bug31_non_gpa_grades_do_not_affect_gpa_or_graded_credits(grade: str) -> None:
    result = parse_academic_records_html(
        _grades_html(
            _course_row("PE101", grade, "4.0", credits="1.0")
            + _course_row("W101", "W", "0.0", credits="2.0")
        )
    )

    semester = result["semesters"][0]
    assert result["pending_count"] == 0
    assert result["total_credits"] == 6.0
    assert result["graded_credits"] == 3.0
    assert semester["semester_gpa"] == 4.0
    assert result["computed_cumulative_gpa"] == 4.0


def _tuition_html(
    *,
    bill_rows: str = "",
    bill_total_row: str = "",
    file_rows: str = "",
    file_total_row: str = "",
) -> str:
    return f"""
    <html><body>
      <select id="dt_ddlYear"><option selected value="2026">2026</option></select>
      <select id="dt_ddlSeme"><option selected value="10">第一學期</option></select>
      <table id="dt_gvwBillItemList">
        <thead>
          <tr>
            <th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>學費</td><td>50000</td><td>0</td>
            <td>0</td><td>50000</td><td>待繳</td>
          </tr>
          {bill_rows}
          {bill_total_row}
        </tbody>
      </table>
      <table id="dt_gvwFileList">
        <thead><tr><th>上傳日期</th><th>檔案</th></tr></thead>
        <tbody>
          <tr><td>2026-08-10</td><td>receipt.pdf</td></tr>
          {file_rows}
          {file_total_row}
        </tbody>
      </table>
    </body></html>
    """


@pytest.mark.parametrize(
    "label",
    ["合計", "合计：", "總計", "总计:", "Total", "TOTAL:"],
)
def test_bug32_skips_total_rows_in_bill_and_file_tables(label: str) -> None:
    result = parse_tuition_bills_html(
        _tuition_html(
            bill_total_row=(
                f"<tr><td>{label}</td><td>50000</td><td>0</td>"
                "<td>0</td><td>50000</td><td></td></tr>"
            ),
            file_total_row=f"<tr><td>{label}</td><td>1</td></tr>",
        )
    )

    assert result["bill_count"] == 1
    assert [bill["item_name"] for bill in result["bills"]] == ["學費"]
    assert result["uploaded_receipt_count"] == 1
    assert [item["filename"] for item in result["uploaded_receipts"]] == ["receipt.pdf"]


def test_bug32_skips_tfoot_and_pure_th_rows_in_bill_and_file_tables() -> None:
    html = """
    <html><body>
      <select id="dt_ddlYear"><option selected value="2026">2026</option></select>
      <select id="dt_ddlSeme"><option selected value="10">第一學期</option></select>
      <table id="dt_gvwBillItemList">
        <tr>
          <th>收費項目</th><th>收費金額</th><th>減免金額</th>
          <th>調整金額</th><th>應繳金額</th><th>狀態</th>
        </tr>
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td></tr>
        <tr>
          <th>收費項目</th><th>收費金額</th><th>減免金額</th>
          <th>調整金額</th><th>應繳金額</th><th>狀態</th>
        </tr>
        <tfoot>
          <tr><td>表尾帳單</td><td>1</td><td>0</td><td>0</td><td>1</td><td>待繳</td></tr>
        </tfoot>
      </table>
      <table id="dt_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
        <tr><td>2026-08-10</td><td>receipt.pdf</td></tr>
        <tr><th>上傳日期</th><th>檔案</th></tr>
        <tfoot><tr><td>2026-09-01</td><td>footer.pdf</td></tr></tfoot>
      </table>
    </body></html>
    """

    result = parse_tuition_bills_html(html)

    assert result["bill_count"] == 1
    assert [bill["item_name"] for bill in result["bills"]] == ["學費"]
    assert result["uploaded_receipt_count"] == 1
    assert [item["filename"] for item in result["uploaded_receipts"]] == ["receipt.pdf"]
