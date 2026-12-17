"""Offline tests for URP student portal parsers (ensuring zero PII leakage)."""

from __future__ import annotations

import json

from cityu_tronclass_mcp.urp_services import (
    extract_sir_schedule_bootstrap,
    parse_academic_records_html,
    parse_course_selection_html,
    parse_study_map_html,
    parse_tuition_bills_html,
)

SAMPLE_GRADES_HTML = """
<html><body>
<span id="ContentPlaceHolder1_lblMessage">註: 歷年成績GPA計算之方法是計算你的所有科目。</span>
<table class="detailtable table-primary">
  <tr><th>科目代碼</th><th>科目名稱</th><th>必選修別</th><th>學分數</th><th>總成績</th><th>GPA</th><th>備註</th></tr>
  <tr><td colspan="7">2025/2026 第一學期</td></tr>
  <tr><td colspan="7">
    <table class="detailtable inner">
      <tr><td>CS101</td><td>程式設計</td><td>課程必修</td><td>3.0</td><td>A</td><td>4.0</td><td></td></tr>
      <tr><td>MA101</td><td>線性代數</td><td>課程必修</td><td>3.0</td><td>B</td><td>3.0</td><td></td></tr>
    </table>
  </td></tr>
  <tr><td colspan="7">2026/2027 第一學期</td></tr>
  <tr><td colspan="7">
    <table class="detailtable inner">
      <tr><td>FIN201</td><td>公司金融</td><td>課程必修</td><td>3.0</td><td>尚無成績</td><td>--</td><td></td></tr>
    </table>
  </td></tr>
  <tr><td colspan="7">3.50</td></tr>
</table>
</body></html>
"""

SAMPLE_COURSE_LIST_HTML = """
<html><body>
<table id="tblStepResultList">
  <tr>
    <td>學號：S00000000 姓名：測試同學</td>
    <td>系級：金融學學士學位課程 2 年級</td>
    <td>列印日期：2026年12月17日</td>
  </tr>
  <tr>
    <th>No.</th><th>科目名稱</th><th>科目代號</th><th>學分</th><th>學時</th><th>任課老師</th><th>上課時段</th><th>教室</th>
  </tr>
  <tr>
    <td>1</td><td>公司金融</td><td>FIN201-A</td><td>3.0</td><td>3</td><td>王老師</td><td>星期二 12:00-14:45</td><td>GDC-G411</td>
  </tr>
</table>
</body></html>
"""

SAMPLE_STUDY_MAP_HTML = """
<html><head><title>測試同學個人學習地圖</title></head>
<body>
<div id="content">
  <label>金融學學士學位課程</label><br/>
  <span>培養方案尚未發佈，請耐心等待！</span>
</div>
</body></html>
"""

SAMPLE_TUITION_HTML = """
<html><body>
<select id="ContentPlaceHolder1_ddlYear_ddlYears">
  <option value="2026" selected="selected">2026</option>
</select>
<select id="ContentPlaceHolder1_ddlSeme">
  <option value="10" selected="selected">第一學期</option>
</select>
<table id="ContentPlaceHolder1_gvwBillItemList">
  <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th><th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
  <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>已繳清</td></tr>
</table>
<table id="ContentPlaceHolder1_gvwFileList">
  <tr><th>上傳日期</th><th>檔案</th></tr>
  <tr><td>2026-08-10</td><td>receipt.pdf</td></tr>
</table>
</body></html>
"""

SAMPLE_SIR_HTML = """
<html><body><script>
function SirScheduleSearchCtrl($scope) {
  $scope.SemeYear = 2026;
  $scope.Semester = {"SemeYear":2026,"Semester":"10","Name":"第一學期"};
  $scope.WeekDays = [{"WeekDayName":"星期一","Date":"14/12/2026"},{"WeekDayName":"星期五","Date":"18/12/2026"}];
  $scope.AllDepts = [{"Id":"FOF","Name":"金融學院"}];
}
</script></body></html>
"""


def test_parse_academic_records_html() -> None:
    res = parse_academic_records_html(SAMPLE_GRADES_HTML)
    assert res["semester_count"] == 2
    assert res["course_count"] == 3
    assert res["pending_count"] == 1
    assert res["total_credits"] == 9.0
    assert res["graded_credits"] == 6.0
    assert res["official_cumulative_gpa"] == 3.5
    assert res["computed_cumulative_gpa"] == 3.5


def test_parse_course_selection_strips_pii() -> None:
    res = parse_course_selection_html(SAMPLE_COURSE_LIST_HTML)
    dumped = json.dumps(res, ensure_ascii=False)
    assert "S00000000" not in dumped
    assert "測試同學" not in dumped
    assert res["program_grade"] == "金融學學士學位課程 2 年級"
    assert res["total_credits"] == 3.0
    assert res["courses"][0]["course_name"] == "公司金融"


def test_parse_study_map_tuition_and_sir_bootstrap() -> None:
    sm = parse_study_map_html(SAMPLE_STUDY_MAP_HTML)
    assert "測試同學" not in json.dumps(sm, ensure_ascii=False)
    assert sm["published"] is False
    assert sm["program_name"] == "金融學學士學位課程"

    tui = parse_tuition_bills_html(SAMPLE_TUITION_HTML)
    assert tui["academic_year"] == "2026"
    assert tui["bills"][0]["status"] == "已繳清"
    assert tui["uploaded_receipts"][0]["filename"] == "receipt.pdf"

    boot = extract_sir_schedule_bootstrap(SAMPLE_SIR_HTML)
    assert boot["seme_year"] == "2026"
    assert boot["week_days"][0]["Date"] == "14/12/2026"
    assert boot["departments"][0]["Id"] == "FOF"
