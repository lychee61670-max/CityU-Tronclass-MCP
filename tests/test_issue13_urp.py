"""Regression tests for Issue #13 URP audit fixes (P1-06D, P1-19..P1-26, P2-16..P2-18)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from bs4 import BeautifulSoup
from retained.clients import UrpServicesClient

from cityu_tronclass_mcp import calendar_public, config
from cityu_tronclass_mcp.attendance import build_course_attendance
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import (
    parse_survey_plans,
    parse_thesis_plan_html,
)
from cityu_tronclass_mcp.urp_base import UrpBaseClient, extract_js_json_value
from cityu_tronclass_mcp.urp_records import (
    parse_academic_records_html,
    parse_study_map_html,
    parse_tuition_bills_html,
)
from cityu_tronclass_mcp.urp_rooms import (
    extract_booking_error_message,
    extract_booking_html_error_message,
    parse_single_day_room_timetable,
)
from cityu_tronclass_mcp.urp_timetable import (
    TimetableSession,
    UrpTimetableClient,
    extract_aspnet_form_state,
    merge_adjacent_sessions,
    parse_weekly_schedule_table,
)
from cityu_tronclass_mcp.urp_workflows import parse_workflow_template_fields
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault(cache_dir: Path | None = None) -> SessionVault:
    paths = config.resolve_paths()
    if cache_dir is not None:
        paths = config.AppPaths(data_dir=paths.data_dir, cache_dir=cache_dir)
    vault = SessionVault(paths)
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST)],
            auth_method="browser_sso",
        )
    )
    return vault


class _AppTc:
    def __init__(self, urls: dict[str, str]) -> None:
        self.urls = urls

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.urls:
                return self.urls[keyword]
        return None


def test_p1_06_d_edurp_default_broker_reused_bound_cache_and_closed(
    isolated_env: Path, tmp_path: Path
) -> None:
    cache_dir = tmp_path / "custom-cache"
    vault = _seed_vault(cache_dir=cache_dir)
    tc = _AppTc(
        {
            "畢業文件下載": (
                "https://urp.cityu.edu.mo/Edurp.web/outerLoginForStudent?other=GRAD_TOK"
            )
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(request.content.decode())["other"] == "GRAD_TOK"
            return httpx.Response(200, json={"Role": "Student"})
        if request.url.path.endswith("/GraduationStatus"):
            return httpx.Response(200, json="graduated")
        if request.url.path.endswith("/GetExportFilePara"):
            return httpx.Response(
                200,
                json=[
                    {
                        "Para_PhsiName": "GradCert",
                        "Para_DispName": "畢業證書",
                        "Para_DispNameInEnglish": "Graduation Certificate",
                    }
                ],
            )
        if request.url.path.endswith("/Download/GradCert"):
            return httpx.Response(
                200,
                json="https://urp.cityu.edu.mo/Edurp.Web/download/GradCert",
            )
        return httpx.Response(404)

    client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=tc,  # type: ignore[arg-type]
    )
    first = client.get_graduation_document_download_link("GradCert")
    second = client.get_graduation_document_download_link("GradCert")

    first_parsed = urlparse(first["download_url"])
    second_parsed = urlparse(second["download_url"])
    assert first_parsed.hostname == "127.0.0.1"
    assert first_parsed.port == second_parsed.port
    broker = client._default_download_broker
    assert broker is not None
    assert broker.cache_dir == cache_dir / "agent_downloads"
    server = broker._local_server
    assert server is not None
    client.close()
    assert client._default_download_broker is None
    assert broker._local_server is None


def test_p1_19_redaction_thesis_study_map_and_workflow_links() -> None:
    payload = json.dumps(
        {
            "Message": (
                "申請人 f24test 與 S00000001 衝突；另一位同學 B00000154 "
                "已被預約（測試同學-Li Si）"
            )
        },
        ensure_ascii=False,
    )
    message = extract_booking_error_message(
        payload,
        redact_values=("F24TEST", "Test Student - 測試同學"),
    )
    assert message
    for secret in ("f24test", "F24TEST", "S00000001", "B00000154", "測試同學", "Test Student"):
        assert secret not in message
    assert "<redacted>" in message

    thesis_plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <tr><th>學號</th><th>學生姓名</th><th>題目</th></tr>
            <tr><td>S00000001</td><td>測試同學</td><td>論文 A</td></tr>
          </table>
          <a href="/thesisManagement/PlanDetail/S00000001?token=SECRET#part">查看</a>
        </div>
        """
    )
    dumped = json.dumps(thesis_plan, ensure_ascii=False)
    assert "S00000001" not in dumped
    assert "測試同學" not in dumped
    assert "SECRET" not in dumped
    assert thesis_plan["links"][0]["path"] == "/thesisManagement/PlanDetail/{uid}"

    vertical = parse_thesis_plan_html(
        """
        <div id="content-body"><table>
          <tr><td>姓名</td><td>測試同學</td></tr>
          <tr><td>學號</td><td>F00000000158</td></tr>
        </table></div>
        """
    )
    vertical_dump = json.dumps(vertical, ensure_ascii=False)
    assert "測試同學" not in vertical_dump
    assert "F00000000158" not in vertical_dump

    study_map = parse_study_map_html(
        """
        <div id="content">
          <label>金融學學士</label>
          <table>
            <tr><th>學號</th><th>學生姓名</th><th>科目</th><th>學分</th></tr>
            <tr><td>B00000154</td><td>測試同學</td><td>計量金融</td><td>3</td></tr>
          </table>
        </div>
        """
    )
    study_dump = json.dumps(study_map, ensure_ascii=False)
    assert "B00000154" not in study_dump
    assert "測試同學" not in study_dump
    assert "計量金融" in study_dump

    form_html = """
    <input type="hidden" name="form-json" value='{"fields":[
      {"id":"link1","name":"入口","type":"link",
       "link":"https://urp.cityu.edu.mo/Edurp.web/AttendeeStudent?other=SECRET_SSO_TOK#frag"},
      {"id":"link2","name":"選科","type":"link",
       "link":"https://urp.cityu.edu.mo/ClassSelectWeb/ClassList/StudentClassList/B00000154?x=1"}
    ]}' />
    """
    fields = parse_workflow_template_fields(form_html)
    links = {field["field_id"]: field.get("link", "") for field in fields}
    assert links["link1"] == "https://urp.cityu.edu.mo/Edurp.web/AttendeeStudent"
    assert "B00000154" not in links["link2"]
    assert "{uid}" in links["link2"]
    assert "SECRET" not in json.dumps(fields, ensure_ascii=False)


def test_p1_20_js_redirect_login_detection_room_timetable_and_alert_script() -> None:
    redirect_html = (
        "<html><script>window.location.href = "
        "'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
        "</script></html>"
    )
    js_response = httpx.Response(
        200,
        text=redirect_html,
        request=httpx.Request("POST", "https://urp.cityu.edu.mo/tuition"),
    )
    assert UrpBaseClient._looks_like_login_response(js_response) is True

    benign_script = httpx.Response(
        200,
        text=(
            "<html><script>const a='/login'; const b='name=\"password\"';</script>"
            '<body><span hidden>/login</span><form><input name="x"></form>OK</body></html>'
        ),
        request=httpx.Request("GET", "https://urp.cityu.edu.mo/ok"),
    )
    assert UrpBaseClient._looks_like_login_response(benign_script) is False

    login_form = (
        "<html><body><form method='post'>"
        "<input type='password' name='password' /></form></body></html>"
    )
    with pytest.raises(AppError) as room_login:
        parse_single_day_room_timetable(login_form)
    assert room_login.value.code == "needs_browser_sso"

    # Tuition POST returning a 200 JS login redirect must raise needs_browser_sso.
    vault = _seed_vault()
    tc = _AppTc({"繳費專區": "https://urp.cityu.edu.mo/PaymentUpload.aspx"})

    def tuition_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                text=(
                    "<html><body><form>"
                    '<select id="ContentPlaceHolder1_ddlYear_ddlYears">'
                    '<option value="2026" selected>2026</option></select>'
                    '<select id="ContentPlaceHolder1_ddlSeme">'
                    '<option value="10" selected>第一學期</option></select>'
                    "</form></body></html>"
                ),
            )
        return httpx.Response(200, text=redirect_html)

    client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(tuition_handler),
        tronclass=tc,  # type: ignore[arg-type]
    )
    with pytest.raises(AppError) as tuition_sso:
        client.get_tuition_bills()
    assert tuition_sso.value.code == "needs_browser_sso"

    # _fetch_room_timetable POST login HTML is detected inside the timetable parser.
    room_client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(
            lambda request: (
                httpx.Response(
                    200,
                    text=(
                        '<html><body><form method="post" action="./RoomListForForm.aspx?id=DiscussionRoom">'
                        '<input type="hidden" name="__VIEWSTATE" value="v" />'
                        "</form></body></html>"
                    ),
                )
                if request.method == "GET"
                else httpx.Response(200, text=login_form)
            )
        ),
    )
    with room_client._session_client() as raw_client, pytest.raises(AppError) as fetch_login:
        room_client._fetch_room_timetable(raw_client, date(2026, 12, 19))
    assert fetch_login.value.code == "needs_browser_sso"

    alert_html = "<html><body><script>alert('超過借用次數上限，拒絕申請！');</script></body></html>"
    alert_message = extract_booking_html_error_message(alert_html)
    assert "超過" in alert_message

    assert extract_booking_html_error_message(
        "<html><script>console.error('超過借用次數');</script></html>"
    ) == ""
    assert extract_booking_html_error_message(
        "<html><script>var message = '拒絕申請';</script></html>"
    ) == ""


def _schedule_html(
    *,
    year_value: str | None,
    sem_value: str | None,
    year_selected: bool = True,
    sem_selected: bool = True,
    year_attrs: str = 'value="2026"',
    sem_attrs: str = 'value="10:10"',
) -> str:
    year_opt_attrs = year_attrs if year_selected else 'value="2026"'
    sem_opt_attrs = sem_attrs if sem_selected else 'value="10:10"'
    return f"""
    <html><body><form action="./OuterStudWeeklySchedule.aspx">
      <select id="ContentPlaceHolder1_ddlOpenSemeYear">
        <option {year_opt_attrs} {"selected" if year_selected else ""}>{year_value or "2026"}</option>
        <option value="2027" {"selected" if year_value == "2027" else ""}>2027</option>
      </select>
      <select id="ContentPlaceHolder1_ddlOpenSemeSter">
        <option {sem_opt_attrs} {"selected" if sem_selected else ""}>{sem_value or "第一學期"}</option>
        <option value="10:20" {"selected" if sem_value in {"10:20", "第二學期"} else ""}>第二學期</option>
      </select>
      <table id="ContentPlaceHolder1_gvWeeks">
        <tr><td><a href="javascript:__doPostBack('w1','')">第1周 7/9/2026</a></td></tr>
      </table>
      <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
        <tr><th></th><th>7/9/2026<br/>星期一</th></tr>
        <tr><td>09:00 - 10:15</td><td></td></tr>
      </table>
    </form></body></html>
    """


def test_p1_21_option_fallback_target_validation_and_postback_confirmation() -> None:
    tuition = parse_tuition_bills_html(
        """
        <html><body>
          <select id="ContentPlaceHolder1_ddlYear_ddlYears">
            <option selected>2026</option>
          </select>
          <select id="ContentPlaceHolder1_ddlSeme">
            <option selected>第一學期</option>
          </select>
        </body></html>
        """
    )
    assert tuition["academic_year"] == "2026"
    assert tuition["semester_code"] == "第一學期"

    vault = _seed_vault()
    tc = _AppTc({"課表": "https://urp.cityu.edu.mo/schedule"})
    postback_targets: list[str] = []
    switch_ok = True

    def schedule_handler(request: httpx.Request) -> httpx.Response:
        nonlocal switch_ok
        if request.method == "POST":
            form = parse_qs(request.content.decode())
            event = form.get("__EVENTTARGET", [""])[0]
            postback_targets.append(event)
            if event.endswith("ddlOpenSemeYear"):
                return httpx.Response(
                    200,
                    text=_schedule_html(
                        year_value="2027" if switch_ok else "2026",
                        sem_value="10:10",
                            year_attrs='value="2027"' if switch_ok else "",
                        sem_attrs='value="10:10"',
                    ),
                )
            if event.endswith("ddlOpenSemeSter"):
                return httpx.Response(
                    200,
                    text=_schedule_html(
                        year_value="2027",
                        sem_value="10:20",
                        year_attrs='value="2027"',
                        sem_attrs='value="10:20"',
                    ),
                )
        return httpx.Response(
            200,
            text=_schedule_html(
                year_value="2026",
                sem_value="第一學期",
                year_attrs="",
                sem_attrs="",
            ),
        )

    timetable_client = UrpTimetableClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(schedule_handler),
        tronclass=tc,  # type: ignore[arg-type]
    )
    result = timetable_client.fetch_semester_timetable(
        academic_year="2027", semester="2", scope="semester"
    )
    assert result["academic_year"] == "2027"
    assert result["semester_code"] == "10:20"
    assert result["semester_label"] == "第二學期"
    assert any(target.endswith("ddlOpenSemeYear") for target in postback_targets)
    assert any(target.endswith("ddlOpenSemeSter") for target in postback_targets)

    # Missing target option is rejected before posting.
    postback_targets.clear()
    with pytest.raises(AppError) as unavailable:
        timetable_client.fetch_semester_timetable(academic_year="2029")
    assert unavailable.value.code == "semester_not_available"
    assert postback_targets == []

    # Postback that silently keeps the old selection must not be relabeled as target.
    switch_ok = False
    with pytest.raises(AppError) as stale:
        timetable_client.fetch_semester_timetable(academic_year="2027")
    assert stale.value.code == "semester_not_available"

    # Tuition validation + response confirmation.
    tuition_tc = _AppTc({"繳費專區": "https://urp.cityu.edu.mo/PaymentUpload.aspx"})
    tuition_posted: list[dict[str, list[str]]] = []
    tuition_switch = True

    def tuition_handler(request: httpx.Request) -> httpx.Response:
        nonlocal tuition_switch
        if request.method == "GET":
            return httpx.Response(
                200,
                text=(
                    "<html><body><form>"
                    '<select id="ContentPlaceHolder1_ddlYear_ddlYears" name="ctl00$ContentPlaceHolder1$ddlYear$ddlYears">'
                    '<option value="2026" selected>2026</option><option value="2027">2027</option></select>'
                    '<select id="ContentPlaceHolder1_ddlSeme" name="ctl00$ContentPlaceHolder1$ddlSeme">'
                    '<option value="10" selected>第一學期</option><option value="20">第二學期</option></select>'
                    "</form></body></html>"
                ),
            )
        form = parse_qs(request.content.decode())
        tuition_posted.append(form)
        if tuition_switch:
            return httpx.Response(
                200,
                text=(
                    "<html><body>"
                    '<select id="ContentPlaceHolder1_ddlYear_ddlYears">'
                    '<option value="2027" selected>2027</option></select>'
                    '<select id="ContentPlaceHolder1_ddlSeme">'
                    '<option value="20" selected>第二學期</option></select>'
                    "</body></html>"
                ),
            )
        return httpx.Response(
            200,
            text=(
                "<html><body>"
                '<select id="ContentPlaceHolder1_ddlYear_ddlYears">'
                '<option selected>2026</option></select>'
                '<select id="ContentPlaceHolder1_ddlSeme">'
                '<option selected>第一學期</option></select>'
                "</body></html>"
            ),
        )

    tuition_client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(tuition_handler),
        tronclass=tuition_tc,  # type: ignore[arg-type]
    )
    bills = tuition_client.get_tuition_bills(academic_year="2027", semester="2")
    assert bills["academic_year"] == "2027"
    assert bills["semester_label"] == "第二學期"
    assert tuition_posted[0]["ctl00$ContentPlaceHolder1$ddlYear$ddlYears"] == ["2027"]
    assert tuition_posted[0]["ctl00$ContentPlaceHolder1$ddlSeme"] == ["20"]

    with pytest.raises(AppError) as tuition_unavailable:
        tuition_client.get_tuition_bills(academic_year="2029")
    assert tuition_unavailable.value.code == "semester_not_available"

    tuition_switch = False
    with pytest.raises(AppError) as tuition_stale:
        tuition_client.get_tuition_bills(academic_year="2027", semester="2")
    assert tuition_stale.value.code == "semester_not_available"


def test_p1_22_academic_records_tbody_th_and_pending_rules() -> None:
    html = """
    <html><body>
    <table class="detailtable table-primary">
      <tbody>
        <tr><td colspan="7">2026/2027 第一學期</td></tr>
        <tr><td colspan="7">
          <table class="inner"><tbody>
            <tr><th>Course Code</th><th>Course Name</th><th>Type</th><th>Credits</th><th>Grade</th><th>GPA</th><th>Remark</th></tr>
            <tr><td>CS101</td><td>程式設計</td><td>必修</td><td>3.0</td><td>A</td><td>4.0</td><td></td></tr>
            <tr><td>PE101</td><td>體育</td><td>必修</td><td>1.0</td><td>P</td><td>--</td><td></td></tr>
            <tr><td>EX101</td><td>免修</td><td>選修</td><td>2.0</td><td>EX</td><td>--</td><td></td></tr>
            <tr><td>W101</td><td>退選</td><td>選修</td><td>2.0</td><td>W</td><td>--</td><td></td></tr>
            <tr><td>MA101</td><td>微積分</td><td>必修</td><td>3.0</td><td></td><td>--</td><td></td></tr>
            <tr><td>MA102</td><td>線代</td><td>必修</td><td>3.0</td><td>--</td><td>--</td><td></td></tr>
            <tr><td>MA103</td><td>統計</td><td>必修</td><td>3.0</td><td>尚無成績</td><td>--</td><td></td></tr>
            <tr><td>MA104</td><td>機率</td><td>必修</td><td>3.0</td><td>Pending</td><td>--</td><td></td></tr>
          </tbody></table>
        </td></tr>
        <tr><td colspan="7">3.50</td></tr>
      </tbody>
      <tfoot><tr><td colspan="7">總計</td></tr></tfoot>
    </table>
    </body></html>
    """
    parsed = parse_academic_records_html(html)
    assert parsed["semester_count"] == 1
    assert parsed["course_count"] == 8
    assert parsed["pending_count"] == 4
    codes = [course["course_code"] for course in parsed["semesters"][0]["courses"]]
    assert "CS101" in codes and "Course Code" not in codes
    assert parsed["official_cumulative_gpa"] == 3.5


def test_p1_23_collision_subblock_times_and_interleaved_merge() -> None:
    html = """
    <html><body>
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr><th></th><th>5/11/2026<br/>星期四</th></tr>
      <tr>
        <td>15:00 - 16:15</td>
        <td class="Collision" rowspan="2">
          <div><span>15:00 - 16:15</span><br/>
            <div><span>課程 A<br/>甲老師<br/>G101</span></div>
          </div>
          <div><span>16:30 - 17:45</span><br/>
            <div><span>課程 B<br/>乙老師<br/>G202</span></div>
          </div>
        </td>
      </tr>
      <tr><td>16:30 - 17:45</td></tr>
    </table>
    </body></html>
    """
    sessions, _ = parse_weekly_schedule_table(BeautifulSoup(html, "html.parser"))
    by_name = {session.course_name: session for session in sessions}
    assert (by_name["課程 A"].start_time, by_name["課程 A"].end_time) == ("15:00", "16:15")
    assert (by_name["課程 B"].start_time, by_name["課程 B"].end_time) == ("16:30", "17:45")

    interleaved = [
        TimetableSession(
            date="2026-11-05",
            weekday=4,
            start_time="15:00",
            end_time="16:15",
            course_name="課程 A",
            instructor="甲老師",
            location="G101",
        ),
        TimetableSession(
            date="2026-11-05",
            weekday=4,
            start_time="15:00",
            end_time="16:15",
            course_name="課程 B",
            instructor="乙老師",
            location="G202",
        ),
        TimetableSession(
            date="2026-11-05",
            weekday=4,
            start_time="16:30",
            end_time="17:45",
            course_name="課程 A",
            instructor="甲老師",
            location="G101",
        ),
        TimetableSession(
            date="2026-11-05",
            weekday=4,
            start_time="16:30",
            end_time="17:45",
            course_name="課程 B",
            instructor="乙老師",
            location="G202",
        ),
    ]
    merged = merge_adjacent_sessions(interleaved, max_gap_minutes=15)
    assert len(merged) == 2
    assert all((s.start_time, s.end_time) == ("15:00", "17:45") for s in merged)

    numeric = merge_adjacent_sessions(
        [
            TimetableSession(
                date="2026-09-07",
                weekday=1,
                start_time="10:00",
                end_time="11:00",
                course_name="Math",
            ),
            TimetableSession(
                date="2026-09-07",
                weekday=1,
                start_time="9:00",
                end_time="10:00",
                course_name="Math",
            ),
        ],
        max_gap_minutes=0,
    )
    assert [s.start_time for s in numeric] == ["9:00", "10:00"]


def test_p1_24_survey_error_envelope_and_data_null() -> None:
    with pytest.raises(AppError) as err:
        parse_survey_plans(
            {"code": 500, "message": "Internal Server Error", "data": None}
        )
    assert err.value.code == "urp_parse_error"
    with pytest.raises(AppError):
        parse_survey_plans({"data": None})
    with pytest.raises(AppError):
        parse_survey_plans({"error": "boom"})
    assert parse_survey_plans({"code": 200, "data": []}) == []
    plans = parse_survey_plans(
        {"code": 200, "data": [{"id": "p1", "name": "課程評價"}]}
    )
    assert plans[0]["plan_id"] == "p1"


def test_p1_25_attendance_missing_student_status_and_infinite_counts() -> None:
    records: list[dict[str, Any]] = []
    for idx in range(1, 10):
        records.append(
            {
                "rollcall_id": idx,
                "rollcall_time": f"2026-09-{idx:02d}T02:00:00Z",
                "status": "on_call_fine",
                "scored": True,
            }
        )
    records.append(
        {
            "rollcall_id": 10,
            "rollcall_time": "2026-09-10T02:00:00Z",
            "status": "absent",
            "scored": True,
        }
    )
    result = build_course_attendance({"rollcall_count": 0}, {}, records)
    assert result["denominator"] == 10
    assert result["denominator_source"] == "scored_records"
    assert result["attendance_rate"] == 90.0
    assert result["counts"]["by_student_status"]["on_call"] == 9
    assert result["counts"]["by_student_status"]["absent"] == 1
    assert result["absent_count"] == 1

    inf_result = build_course_attendance({"rollcall_count": "inf"}, {}, [])
    assert inf_result["score_summary"]["rollcall_count"] == 0
    assert inf_result["denominator"] == 0
    assert inf_result["attendance_rate"] == 0.0


def test_p1_26_calendar_track_year_formats_and_bad_cache(
    isolated_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    index_html = """
    <html><body>
      <a href="https://www.cityu.edu.mo/cal/2026-27.pdf">2026／27 校曆</a>
      <a href="https://www.cityu.edu.mo/cal/2025-26.pdf">2025/26 校曆</a>
    </body></html>
    """
    entries = calendar_public.parse_calendar_index_html(index_html)
    assert entries[0].academic_year == "2026-2027"
    assert entries[1].academic_year == "2025-2026"
    with pytest.raises(AppError) as missing_track:
        calendar_public._select_calendar(
            entries, academic_year="2026/27", track="evening_4_term"
        )
    assert missing_track.value.code == "calendar_not_found"
    assert (
        calendar_public._select_calendar(
            entries, academic_year="2026／2027", track="regular"
        ).academic_year
        == "2026-2027"
    )

    cache_dir = tmp_path / "cal-cache"
    cache_dir.mkdir()
    state = {"pdf_response": "html"}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("calendar"):
            return httpx.Response(200, text=index_html)
        if state["pdf_response"] == "html":
            return httpx.Response(200, text="<html>portal login page</html>")
        return httpx.Response(200, content=b"%PDF-1.4 fake calendar")

    class FakePage:
        def extract_text(self) -> str:
            return "Academic calendar text " * 5

    class FakeReader:
        def __init__(self, _path: str) -> None:
            self.pages = [FakePage()]

    monkeypatch.setattr(calendar_public, "PdfReader", FakeReader)
    with pytest.raises(AppError) as bad_pdf:
        calendar_public.read_calendar_pdf(
            academic_year="2026/27",
            track="regular",
            cache_dir=cache_dir,
            index_url="https://www.cityu.edu.mo/calendar",
            transport=httpx.MockTransport(handler),
        )
    assert bad_pdf.value.code in {"calendar_pdf_parse_failed", "calendar_pdf_fetch_failed"}
    assert list(cache_dir.glob("*.pdf")) == []

    # A pre-existing corrupt cache entry must be dropped and refetched, not kept fresh.
    digest = calendar_public.hashlib.sha256(
        entries[0].pdf_url.encode("utf-8")
    ).hexdigest()[:16]
    bad_cache = cache_dir / f"{digest}.pdf"
    bad_cache.write_bytes(b"<html>stale poison</html>")
    state["pdf_response"] = "pdf"
    good = calendar_public.read_calendar_pdf(
        academic_year="2026/27",
        track="regular",
        cache_dir=cache_dir,
        index_url="https://www.cityu.edu.mo/calendar",
        transport=httpx.MockTransport(handler),
    )
    assert good["from_cache"] is False
    assert good["calendar"]["academic_year"] == "2026-2027"
    assert bad_cache.read_bytes().startswith(b"%PDF-")
    again = calendar_public.read_calendar_pdf(
        academic_year="2026/27",
        track="regular",
        cache_dir=cache_dir,
        index_url="https://www.cityu.edu.mo/calendar",
        transport=httpx.MockTransport(handler),
    )
    assert again["from_cache"] is True


def test_p2_16_aspnet_form_state_filters_and_textarea() -> None:
    soup = BeautifulSoup(
        """
        <form>
          <input type="hidden" name="__VIEWSTATE" value="vs" />
          <input type="TEXT" name="disabled_one" value="x" disabled />
          <input type="Submit" name="btn" value="Go" />
          <input type="FILE" name="upload" value="f" />
          <input type="button" name="b" value="B" />
          <input type="image" name="img" value="I" />
          <input type="reset" name="r" value="R" />
          <input type="checkbox" name="cb_no" value="no" />
          <input type="checkbox" name="cb_yes" value="yes" checked />
          <input type="checkbox" name="cb_default" checked />
          <input type="radio" name="rad" value="a" />
          <input type="radio" name="rad" value="b" CHECKED />
          <select name="sel">
            <option selected>2026</option>
          </select>
          <textarea name="notes">hello</textarea>
          <textarea name="disabled_notes" disabled>ignored</textarea>
        </form>
        """,
        "html.parser",
    )
    data = extract_aspnet_form_state(soup)
    assert data["__VIEWSTATE"] == "vs"
    assert "disabled_one" not in data
    assert "btn" not in data
    assert "upload" not in data
    assert "b" not in data
    assert "img" not in data
    assert "r" not in data
    assert "cb_no" not in data
    assert data["cb_yes"] == "yes"
    assert data["cb_default"] == "on"
    assert data["rad"] == "b"
    assert data["sel"] == "2026"
    assert data["notes"] == "hello"
    assert "disabled_notes" not in data


def test_p2_17_edurp_bootstrap_candidates_failure_tolerance_and_sso_intercepts(
    isolated_env: Path,
) -> None:
    vm = _seed_vault()

    class CandidateTc:
        def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
            if "畢業文件下載" in keywords:
                return "https://urp.cityu.edu.mo/broken?other=BAD_TOK"
            if "教學評價" in keywords:
                return "https://urp.cityu.edu.mo/ClassSelectWeb/List?other=WRONG_APP"
            if "選課" in keywords:
                return (
                    "https://urp.cityu.edu.mo/Edurp.web/outerLoginForStudent?other=REAL_TOK"
                )
            return None

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/broken":
            return httpx.Response(500, text="error")
        if request.url.path == "/ClassSelectWeb/List":
            return httpx.Response(200, text="<html>not edurp</html>")
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(request.content.decode())["other"] == "REAL_TOK"
            return httpx.Response(200, json={"Role": "Student"})
        if request.url.path.endswith("/GraduationStatus"):
            return httpx.Response(200, json="notGraduated")
        if request.url.path.endswith("/GetExportFilePara"):
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    client = UrpServicesClient(
        vm,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=CandidateTc(),  # type: ignore[arg-type]
    )
    result = client.get_graduation_documents()
    assert result["ok"] is True
    assert result["eligible"] is False

    # 302 CAS redirects on JSON / POST endpoints map to needs_browser_sso, not invalid_json.
    sso_client = UrpServicesClient(
        vm,
        rpm=6000,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://tcidentity.cityu.edu.mo/auth/realms/cityu/"
                        "protocol/cas/login?service=urp"
                    )
                },
            )
        ),
    )
    with sso_client._session_client() as raw_client, pytest.raises(AppError) as edurp_json_sso:
        sso_client._edurp_get_json(raw_client, f"https://{config.URP_HOST}/api/test")
    assert edurp_json_sso.value.code == "needs_browser_sso"

    sso_tc = _AppTc(
        {
            "畢業文件下載": (
                "https://urp.cityu.edu.mo/Edurp.web/outerLoginForStudent?other=SSO_TOK"
            )
        }
    )

    def sso_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        "https://tcidentity.cityu.edu.mo/auth/realms/cityu/"
                        "protocol/cas/login?service=urp"
                    )
                },
            )
        return httpx.Response(404)

    sso_bootstrap_client = UrpServicesClient(
        vm,
        rpm=6000,
        transport=httpx.MockTransport(sso_handler),
        tronclass=sso_tc,  # type: ignore[arg-type]
    )
    with sso_bootstrap_client._session_client() as raw_client, pytest.raises(AppError) as bootstrap_sso:
        sso_bootstrap_client._bootstrap_edurp(raw_client)
    assert bootstrap_sso.value.code == "needs_browser_sso"


def test_p2_18_thesis_category_exact_match_and_js_json_hardening() -> None:
    assert extract_js_json_value("var x = nullables;", r"var x\s*=\s*", "fallback") == "fallback"
    assert extract_js_json_value("var x = InfinityLoop;", r"var x\s*=\s*", "fallback") == "fallback"
    assert extract_js_json_value("var x = NaN;", r"var x\s*=\s*", "fallback") == "fallback"
    assert extract_js_json_value("var x = -Infinity;", r"var x\s*=\s*", "fallback") == "fallback"
    assert extract_js_json_value("var x = null;", r"var x\s*=\s*", "fallback") == "fallback"
    assert extract_js_json_value("var x = 123abc;", r"var x\s*=\s*", "fallback") == "fallback"
    assert extract_js_json_value("var x = {\"a\": 1};", r"var x\s*=\s*", None) == {"a": 1}

    vm = _seed_vault()
    categories_html = """
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=EMPTY&searchKey=&searchType=Sdept"> </a>
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=SUB&searchKey=商學&searchType=Sdept">商學 [10]</a>
    <a href="/thesisManagement/ThesBase/SearchResult?searchId=EXACT&searchKey=國際商學&searchType=Sdept">國際商學 [5]</a>
    """
    seen_search_id: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/thesisManagement/ThesBase":
            return httpx.Response(200, text="<html>base</html>")
        if request.url.path == "/thesisManagement/ThesBase/EasySearch":
            return httpx.Response(200, text=categories_html)
        if request.url.path == "/thesisManagement/ThesBase/SearchResult":
            seen_search_id.append(request.url.params.get("searchId", ""))
            return httpx.Response(
                200,
                text=(
                    '<table id="tblList"><tr><th>序號</th><th>論文題目</th><th>作者</th>'
                    "<th>指導教授</th><th>年度</th><th>學位</th><th>電子全文</th></tr>"
                    '<tr><td></td><td><a href="/TopicDetail/1">T</a></td>'
                    "<td>A</td><td>B</td><td>2026</td><td>碩士</td><td>下載</td></tr></table>"
                ),
            )
        return httpx.Response(404)

    tc = _AppTc(
        {"論文庫": "https://urp.cityu.edu.mo/thesisManagement/ThesBase?x2z=THESIS_TOK"}
    )
    client = UrpServicesClient(
        vm,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=tc,  # type: ignore[arg-type]
    )
    result = client.search_thesis_base(subject="國際商學", limit=5)
    assert result["subject"] == "國際商學"
    assert seen_search_id == ["EXACT"]

    with pytest.raises(AppError) as not_found:
        client.search_thesis_base(faculty="任意亂輸學院")
    assert not_found.value.code == "thesis_category_not_found"
