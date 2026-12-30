"""Offline tests for URP seminar room availability and booking workflow."""

from __future__ import annotations

import html
import json
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_rooms import (
    build_room_booking_payload,
    build_venue_string,
    parse_room_booking_config,
    parse_room_workflow_form,
    parse_single_day_room_timetable,
    parse_workflow_room_templates,
    resolve_room_campus,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="ASP.NET_SessionId", value="urp-session", domain="urp.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    return vault


@pytest.fixture(autouse=True)
def _freeze_room_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)


TAIPA_CONFIG_HTML = """
<html><body><script>
var ngapp = angular.module("ngapp", ["ui.bootstrap"]);
$scope.openTimes =  [{"DayOfWeeks":[3,5],"StartTime":{"Hour":"08","Minute":"30"},"EndTime":{"Hour":"22","Minute":"00"}},{"DayOfWeeks":[6],"StartTime":{"Hour":"09","Minute":"00"},"EndTime":{"Hour":"18","Minute":"00"}}]; // 開放時段列表
$scope.reservationDuration = {"Min":30,"Max":180}; // 租借時長
$scope.dateLimitRange = 6; // 日期範圍限制天數
$scope.rentOnceInSameDay = ["HLG101","HLG102","HLG103","HLG105","HLG106","HLG107","HLG108","HLG109"]; // 單日內僅能租一次的空間列表
$scope.startMinDate = new Date(2026,12-1,18); // 租借起始日期
const floors = [{"Id":"TL","Name":"氹仔圖書館研討室","BuildId":"SR"}]; //樓層
</script></body></html>
"""

GD_CONFIG_HTML = """
<html><body><script>
var ngapp = angular.module("ngapp", ["ui.bootstrap"]);
$scope.openTimes =  [{"DayOfWeeks":[5,3],"StartTime":{"Hour":"09","Minute":"00"},"EndTime":{"Hour":"18","Minute":"30"}}]; // 開放時段列表
$scope.reservationDuration = {"Min":30,"Max":180}; // 租借時長
$scope.dateLimitRange = 6; // 日期範圍限制天數
$scope.rentOnceInSameDay = ["GDCF2026","GDCF2027","GDCF2028","GDCF2031","GDCF2032","GDCF2033"]; // 單日內僅能租一次的空間列表
$scope.startMinDate = new Date(2026,12-1,18); // 租借起始日期
const floors = [{"Id":"GD20","Name":"金龍20樓圖書館研討室","BuildId":"SR"}]; //樓層
</script></body></html>
"""

TIMETABLE_GET_HTML = """
<html><body>
<form id="form1" method="post" action="./RoomListForForm.aspx?id=DiscussionRoom">
  <input type="hidden" name="__VIEWSTATE" value="viewstate" />
  <input type="hidden" name="__EVENTVALIDATION" value="eventvalidation" />
  <input name="ctl00$ContentPlaceHolder1$Date$txtDate" id="ContentPlaceHolder1_Date_txtDate" value="18/12/2026" />
  <select name="ctl00$ContentPlaceHolder1$ucBuildSelector$DDLBuliding">
    <option value="SR">研討室Seminar Room</option>
  </select>
  <input type="submit" name="ctl00$ContentPlaceHolder1$btnSubmit" value="查詢" />
</form>
</body></html>
"""


def _timetable_table_html(date_posted: str) -> str:
    busy_rows = {
        "G2026 研討室": ["1200-1430 b23090107630"],
        "G2031研討室": ["0930-1230 H24092100341"],
        "HLG102 研討室": ["1030-1230 012371"],
        "HLG109 研討室": ["1030-1230 B25092100495", "1400-1630 b23090116583"],
    }
    if date_posted != "18/12/2026":
        busy_rows = {}
    room_rows = [
        ("G2026 研討室", 4),
        ("G2027 研討室", 4),
        ("G2028 研討室", 4),
        ("G2031研討室", 4),
        ("G2032研討室", 4),
        ("G2033 研討室", 4),
        ("HLG101 研討室", 15),
        ("HLG102 研討室", 8),
        ("HLG103 研討室", 8),
        ("HLG105 研討室", 15),
        ("HLG106 研討室", 8),
        ("HLG107 研討室", 8),
        ("HLG108 研討室", 8),
        ("HLG109 研討室", 8),
    ]
    rows: list[str] = [
        "<tr><td>教室名稱</td><td>容量</td><td>8:00</td></tr>",
    ]
    for name, capacity in room_rows:
        cells = [f"<td>{name}</td>", f"<td>{capacity}</td>"]
        bookings = busy_rows.get(name, [])
        if bookings:
            for booking in bookings:
                cells.append(f'<td class="Used">{booking}</td>')
        else:
            cells.append("<td>&nbsp;</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return (
        "<html><body>"
        '<span id="ContentPlaceHolder1_Date_valTxtDate" style="color:Red;display:none;">日期格式錯誤</span>'
        '<table id="ContentPlaceHolder1_uiTable">' + "".join(rows) + "</table>"
        "</body></html>"
    )


WORKFLOW_LIST_HTML = """
<html><body>
<table class="table"><thead><tr><th>名稱</th><th>操作</th><th>描述</th></tr></thead><tbody>
  <tr>
    <td data-title="名稱"><span class="form-template-name">學生活動空間租借</span></td>
    <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></td>
  </tr>
  <td data-title="名稱"><span class="form-template-name">研究生圖書資訊服務中心（金龍校區）研討室借用申請 Graduate Library &amp; Information Services（Golden Dragon Centre Campus）Discussion Room Reservation Form</span></td>
  <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=4089">發起申請</a></td></tr>
  <td data-title="名稱"><span class="form-template-name">圖書館（氹仔校區）研討室借用申請 Library （Taipa Campus）Discussion Room Reservation Form</span></td>
  <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=4145">發起申請</a></td></tr>
</tbody></table>
</body></html>
"""


def _form_fields(category: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "student-field",
            "name": "學號 Student Number",
            "type": "text",
            "defaultValue": "",
            "constraints": [
                {"type": "not_null"},
                {"type": "uneditable"},
                {"parameters": {"value": "RentalUse"}, "type": "code"},
            ],
        },
        {
            "id": "purpose-field",
            "name": "用途 Purpose",
            "type": "select",
            "options": ["自習", "會議", "其他"],
            "defaultValue": "自習",
            "constraints": [
                {"type": "not_null"},
                {"parameters": {"value": ""}, "type": "code"},
            ],
        },
        {
            "id": "attendees-field",
            "name": "同行人員 Participants",
            "type": "linkTextArea",
            "defaultValue": "",
            "link": "https://urp.cityu.edu.mo/edurp.web/AttendeeStudent",
            "constraints": [{"parameters": {"value": "Attendees"}, "type": "code"}],
        },
        {
            "id": "link-field",
            "name": "研討室可用時段查詢",
            "type": "link",
            "link": "https://urp.cityu.edu.mo/RoomManagement/WebPage/RoomListForForm.aspx?id=DiscussionRoom",
            "constraints": [],
        },
        {
            "id": "venue-field",
            "name": "租借空間 Venue",
            "type": "linkTextArea",
            "defaultValue": "",
            "link": f"https://urp.cityu.edu.mo/RoomManagement/Reports/Room/customizedroomrental?category={category}",
            "constraints": [
                {"type": "not_null"},
                {"parameters": {"value": "RoomRental"}, "type": "code"},
            ],
        },
    ]


def _workflow_form_html(template_id: str, category: str) -> str:
    fields = _form_fields(category)
    fields_attr = html.escape(json.dumps({"fields": fields}, ensure_ascii=False))
    return f"""
    <html><body>
      <input id="createForId" type="hidden" value="100361" />
      <input id="create-for-no" type="hidden" value="F24TEST" data-start-code="RoomApplySyncRoomis" />
      <input type="text" name="title" value="Fake Name/F24TEST - 研討室借用申請" readonly />
      <input type="checkbox" id="sendMail" checked />
      <button id="wg-form-submit" data-form-id="{template_id}">提交</button>
      <input type="hidden" name="form-json" value="{fields_attr}" />
    </body></html>
    """


class RoomMockServer:
    def __init__(self) -> None:
        self.post_paths: list[str] = []
        self.booking_forms: list[dict[str, list[str]]] = []
        self.workflow_post_status = 200
        # Successful fixtures supply a direct receipt. A new row alone cannot
        # bind a request to the selected room and rental time.
        self.workflow_post_json: dict[str, Any] = {"success": True}
        self.workflow_post_raw_text: str | None = None
        self.workflow_post_content_type = "application/json"
        self.workflow_post_exc: Exception | None = None
        self.available_room_ids: list[str] | None = None
        self.my_applications: list[tuple[str, str]] = []
        self.record_successful_booking = True

    def _available_rooms(self, level_id: str) -> list[dict[str, Any]]:
        rooms = (
            [
                ("HLG101", "HLG101 研討室", 15),
                ("HLG102", "HLG102 研討室", 8),
                ("HLG103", "HLG103 研討室", 8),
                ("HLG105", "HLG105 研討室", 15),
                ("HLG106", "HLG106 研討室", 8),
                ("HLG107", "HLG107 研討室", 8),
                ("HLG108", "HLG108 研討室", 8),
                ("HLG109", "HLG109 研討室", 8),
            ]
            if level_id == "TL"
            else [
                ("GDCF2026", "G2026 研討室", 4),
                ("GDCF2027", "G2027 研討室", 4),
                ("GDCF2028", "G2028 研討室", 4),
                ("GDCF2031", "G2031研討室", 4),
                ("GDCF2032", "G2032研討室", 4),
                ("GDCF2033", "G2033 研討室", 4),
            ]
        )
        output = []
        for room_id, room_name, capacity in rooms:
            if self.available_room_ids is not None and room_id not in self.available_room_ids:
                continue
            output.append(
                {
                    "BuildId": "SR",
                    "RoomId": room_id,
                    "RoomName": room_name,
                    "MaxCapacity": capacity,
                    "LevelId": level_id,
                }
            )
        return output

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/RoomManagement/Reports/Room/customizedroomrental":
            category = request.url.params.get("category")
            return httpx.Response(
                200,
                text=GD_CONFIG_HTML if category == "05" else TAIPA_CONFIG_HTML,
            )
        if path == "/RoomManagement/WebPage/RoomListForForm.aspx":
            if request.method == "GET":
                return httpx.Response(200, text=TIMETABLE_GET_HTML)
            if request.method == "POST":
                self.post_paths.append(path)
                body = request.content.decode("utf-8")
                form = parse_qs(body)
                posted_date = form.get("ctl00$ContentPlaceHolder1$Date$txtDate", [""])[0]
                assert form.get("ctl00$ContentPlaceHolder1$ucBuildSelector$DDLBuliding") == ["SR"]
                assert form.get("ctl00$ContentPlaceHolder1$btnSubmit") == ["查詢"]
                return httpx.Response(200, text=_timetable_table_html(posted_date))
        if path == "/RoomManagement/Reports/Room/GetAvailableRoom":
            level_id = request.url.params.get("LevelId", "")
            return httpx.Response(
                200,
                json=self._available_rooms(level_id),
            )
        if path == "/urp/ican/workflow":
            return httpx.Response(200, text=WORKFLOW_LIST_HTML)
        if path == "/urp/ican/workflow/new":
            if request.method == "GET":
                template_id = request.url.params.get("templateId", "")
                category = "05" if template_id == "4089" else "01"
                return httpx.Response(200, text=_workflow_form_html(template_id, category))
            if request.method == "POST":
                self.post_paths.append(path)
                if self.workflow_post_exc is not None:
                    raise self.workflow_post_exc
                submitted_form = parse_qs(request.content.decode("utf-8"))
                self.booking_forms.append(submitted_form)
                if (
                    self.record_successful_booking
                    and 200 <= self.workflow_post_status < 300
                ):
                    app_no = str(9000 + len(self.my_applications) + 1)
                    template_id = submitted_form.get("metadataId", [""])[0]
                    form_name = (
                        "研究生圖書資訊服務中心（金龍校區）研討室借用申請"
                        if template_id == "4089"
                        else "圖書館（氹仔校區）研討室借用申請"
                    )
                    self.my_applications.append(
                        (app_no, form_name)
                    )
                if self.workflow_post_raw_text is not None:
                    return httpx.Response(
                        self.workflow_post_status,
                        text=self.workflow_post_raw_text,
                        headers={"Content-Type": self.workflow_post_content_type},
                    )
                return httpx.Response(self.workflow_post_status, json=self.workflow_post_json)
        if path == "/urp/ican/workflow/my":
            rows = []
            for app_no, form_name in self.my_applications:
                rows.append(
                    f"<tr><td>{app_no} - Fake Name/F24TEST - {form_name}</td>"
                    f"<td>{form_name}</td><td>Fake Name</td><td>圖書館</td>"
                    f"<td>審批中</td><td>2026-12-19 10:00</td>"
                    f'<td><a href="/urp/ican/workflow/{app_no}/history-task">查看</a></td></tr>'
                )
            return httpx.Response(
                200,
                text=(
                    "<html><body><table><thead><tr>"
                    "<th>標題</th><th>表單名稱</th><th>遞交人</th>"
                    "<th>所屬部門</th><th>狀態</th><th>提交時間</th>"
                    "</tr></thead><tbody>"
                    + "".join(rows)
                    + "</tbody></table></body></html>"
                ),
            )
        return httpx.Response(404)


def test_parse_room_config_timetable_and_templates() -> None:
    taipa = parse_room_booking_config(TAIPA_CONFIG_HTML, resolve_room_campus("taipa"))
    assert taipa.floor_name == "氹仔圖書館研討室"
    assert taipa.open_windows_for(date(2026, 12, 18)) == [(510, 1320)]
    assert taipa.open_windows_for(date(2026, 12, 19)) == [(540, 1080)]
    assert taipa.open_windows_for(date(2026, 12, 20)) == []
    assert taipa.booking_start == date(2026, 12, 18)
    assert taipa.booking_end == date(2026, 12, 24)
    assert taipa.min_duration_minutes == 30
    assert taipa.max_duration_minutes == 180

    gd = parse_room_booking_config(GD_CONFIG_HTML, resolve_room_campus("golden_dragon"))
    assert gd.floor_name == "金龍20樓圖書館研討室"
    assert gd.open_windows_for(date(2026, 12, 18)) == [(540, 1110)]
    assert "GDCF2031" in gd.rent_once_room_ids

    rooms = parse_single_day_room_timetable(_timetable_table_html("18/12/2026"))
    by_id = {room["room_id"]: room for room in rooms}
    assert len(rooms) == 14
    assert by_id["GDCF2026"]["busy_intervals"] == [(720, 870)]
    assert by_id["GDCF2031"]["room_name"] == "G2031 研討室"
    assert by_id["GDCF2031"]["busy_intervals"] == [(570, 750)]
    assert by_id["HLG109"]["busy_intervals"] == [(630, 750), (840, 990)]

    assert parse_workflow_room_templates(WORKFLOW_LIST_HTML) == {
        "golden_dragon": "4089",
        "taipa": "4145",
    }


def test_venue_string_and_payload_match_native_format() -> None:
    config = parse_room_booking_config(TAIPA_CONFIG_HTML, resolve_room_campus("taipa"))
    venue = build_venue_string(
        config,
        date(2026, 12, 19),
        10 * 60,
        11 * 60,
        "HLG101",
        "HLG101 研討室",
    )
    assert venue == (
        "date：19/12/2026-19/12/2026 | week：6 | time：1000-1100 | "
        "氹仔圖書館研討室 | room：(HLG101)HLG101 研討室"
    )
    form_info = parse_room_workflow_form(_workflow_form_html("4145", "01"))
    payload = build_room_booking_payload(
        form_info,
        campus=resolve_room_campus("taipa"),
        venue=venue,
        purpose="會議",
    )
    values = json.loads(payload["json"])
    assert payload["metadataId"] == "4145"
    assert payload["createForId"] == "100361"
    assert payload["createForNo"] == "F24TEST"
    assert values["student-field"] == "F24TEST"
    assert values["purpose-field"] == "會議"
    assert values["attendees-field"] is None
    assert values["link-field"] is None
    assert values["venue-field"] == venue
    assert payload["sendMail"] == "true"

    # A Taipa campus cannot be submitted through the Golden Dragon template.
    gd_form = parse_room_workflow_form(_workflow_form_html("4089", "05"))
    with pytest.raises(AppError) as mismatch:
        build_room_booking_payload(
            gd_form,
            campus=resolve_room_campus("taipa"),
            venue=venue,
            purpose="自習",
        )
    assert mismatch.value.code == "urp_template_mismatch"


def test_seminar_room_availability_filters_by_campus_slots_and_window(isolated_env: Path) -> None:
    mock = RoomMockServer()
    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(mock.handler),
    )

    taipa = client.get_seminar_room_availability("taipa", "2026-12-18", "10:00", "11:00")
    assert taipa["campus"] == "taipa"
    assert taipa["campus_label"] == "氹仔校區圖書館研討室"
    assert taipa["open"] is True
    assert taipa["open_windows"] == [{"start": "08:30", "end": "22:00"}]
    assert taipa["booking_window"] == {"start_date": "2026-12-18", "end_date": "2026-12-24"}
    assert len(taipa["rooms"]) == 8
    available_ids = {room["room_id"] for room in taipa["available_rooms"]}
    assert "HLG101" in available_ids
    assert "HLG102" not in available_ids
    assert "HLG109" not in available_ids
    hlg109 = next(room for room in taipa["rooms"] if room["room_id"] == "HLG109")
    assert hlg109["free_slots"] == [
        {"start": "08:30", "end": "10:30"},
        {"start": "12:30", "end": "14:00"},
        {"start": "16:30", "end": "22:00"},
    ]
    assert hlg109["available_for_requested_slot"] is False

    gd = client.get_seminar_room_availability("golden_dragon", "2026-12-18", "10:00", "11:00")
    assert gd["campus_label"] == "金龍校區圖書館研討室"
    assert gd["open_windows"] == [{"start": "09:00", "end": "18:30"}]
    assert len(gd["rooms"]) == 6
    gd_available = {room["room_id"] for room in gd["available_rooms"]}
    assert "GDCF2031" not in gd_available
    assert {"GDCF2026", "GDCF2027", "GDCF2028", "GDCF2032", "GDCF2033"} == gd_available
    g2026 = next(room for room in gd["rooms"] if room["room_id"] == "GDCF2026")
    assert g2026["free_slots"] == [
        {"start": "09:00", "end": "12:00"},
        {"start": "14:30", "end": "18:30"},
    ]

    # Outside open hours: return no available rooms with an explanation.
    outside_hours = client.get_seminar_room_availability(
        "golden_dragon", "2026-12-18", "08:30", "09:30"
    )
    assert outside_hours["available_rooms"] == []
    assert outside_hours["requested_slot"]["bookable_within_rules"] is False
    assert "開放預約時段" in outside_hours["message"]

    # Invalid duration (>180 minutes) is rejected as non-bookable but still returns free slots.
    too_long = client.get_seminar_room_availability("taipa", "2026-12-18", "10:00", "14:00")
    assert too_long["requested_slot"]["bookable_within_rules"] is False
    assert too_long["available_rooms"] == []
    assert "180" in too_long["message"]
    assert too_long["rooms"]

    # Sunday is not in openTimes.
    closed = client.get_seminar_room_availability("taipa", "2026-12-20")
    assert closed["in_booking_window"] is True
    assert closed["open"] is False
    assert closed["rooms"] == []
    assert "不開放" in closed["message"]

    # Date outside the 7-day booking window.
    out_of_window = client.get_seminar_room_availability("taipa", "2026-12-25")
    assert out_of_window["in_booking_window"] is False
    assert out_of_window["rooms"] == []

    # Saturday open window differs (09:00-18:00) and no bookings.
    saturday = client.get_seminar_room_availability("taipa", "2026-12-19", "10:00", "11:00")
    assert saturday["open_windows"] == [{"start": "09:00", "end": "18:00"}]
    assert len(saturday["available_rooms"]) == 8


def test_book_seminar_room_submits_native_payload_without_leaking_pii(isolated_env: Path) -> None:
    mock = RoomMockServer()
    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(mock.handler),
    )

    result = client.book_seminar_room(
        campus="taipa",
        date="2026-12-19",
        start_time="10:00",
        end_time="11:00",
        room_id="HLG101",
        purpose="會議",
    )
    assert result["ok"] is True
    assert result["status"] == "submitted"
    assert result["approval_required"] is True
    assert result["room_id"] == "HLG101"
    assert result["room_name"] == "HLG101 研討室"
    assert result["purpose"] == "會議"
    assert result["venue_description"] == (
        "date：19/12/2026-19/12/2026 | week：6 | time：1000-1100 | "
        "氹仔圖書館研討室 | room：(HLG101)HLG101 研討室"
    )
    assert len(mock.booking_forms) == 1
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    form = mock.booking_forms[0]
    assert form["metadataId"] == ["4145"]
    assert form["createForId"] == ["100361"]
    assert form["createForNo"] == ["F24TEST"]
    assert form["sendMail"] == ["true"]
    values = json.loads(form["json"][0])
    assert values["student-field"] == "F24TEST"
    assert values["purpose-field"] == "會議"
    assert values["attendees-field"] is None
    assert values["link-field"] is None
    assert values["venue-field"] == result["venue_description"]
    dumped = json.dumps(result, ensure_ascii=False)
    for secret in ("F24TEST", "100361", "Fake Name"):
        assert secret not in dumped

    # Golden Dragon booking uses template 4089 and its own floor/room names.
    gd_result = client.book_seminar_room(
        campus="golden_dragon",
        date="2026-12-18",
        start_time="10:00",
        end_time="11:00",
        room_id="G2026",
        purpose="study",
    )
    assert gd_result["room_id"] == "GDCF2026"
    assert gd_result["room_name"] == "G2026 研討室"
    assert gd_result["purpose"] == "自習"
    assert gd_result["venue_description"] == (
        "date：18/12/2026-18/12/2026 | week：5 | time：1000-1100 | "
        "金龍20樓圖書館研討室 | room：(GDCF2026)G2026 研討室"
    )
    assert mock.booking_forms[-1]["metadataId"] == ["4089"]


def test_book_seminar_room_validates_and_never_retries_non_idempotent_post(
    isolated_env: Path,
) -> None:
    mock = RoomMockServer()
    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(mock.handler),
    )

    with pytest.raises(AppError) as booked:
        client.book_seminar_room("taipa", "2026-12-18", "10:00", "11:00", "HLG102")
    assert booked.value.code == "room_unavailable"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 0

    with pytest.raises(AppError) as bad_duration:
        client.book_seminar_room("taipa", "2026-12-19", "10:00", "10:15", "HLG101")
    assert bad_duration.value.code == "invalid_time_range"

    with pytest.raises(AppError) as out_of_window:
        client.book_seminar_room("taipa", "2026-12-25", "10:00", "11:00", "HLG101")
    assert out_of_window.value.code == "date_not_bookable"

    with pytest.raises(AppError) as wrong_room:
        client.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "GDCF2026")
    assert wrong_room.value.code == "room_not_found"

    with pytest.raises(AppError) as bad_purpose:
        client.book_seminar_room(
            "taipa", "2026-12-19", "10:00", "11:00", "HLG101", purpose="party"
        )
    assert bad_purpose.value.code == "invalid_purpose"

    # If GetAvailableRoom no longer lists the room, stop before form submission.
    mock.available_room_ids = ["HLG102"]
    with pytest.raises(AppError) as race:
        client.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "HLG101")
    assert race.value.code == "room_unavailable"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 0

    # Even two empty snapshots cannot rule out a delayed write after a 503.
    mock.available_room_ids = None
    mock.workflow_post_status = 503
    with pytest.raises(AppError) as unavailable:
        client.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "HLG101")
    assert unavailable.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unavailable.value.hint
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1

    # Validation errors from URP are redacted before being returned to the Agent.
    mock.workflow_post_status = 400
    mock.workflow_post_json = {"Message": "申請人 F24TEST 不符合資格"}
    with pytest.raises(AppError) as rejected:
        client.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "HLG101")
    assert rejected.value.code == "urp_booking_failed"
    assert "F24TEST" not in rejected.value.message
    assert "<redacted>" in rejected.value.message

    # A timeout after sending cannot tell whether URP accepted the submission.
    mock.workflow_post_status = 200
    mock.workflow_post_json = {}
    mock.workflow_post_exc = httpx.ReadTimeout("timeout")
    with pytest.raises(AppError) as unknown:
        client.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "HLG101")
    assert unknown.value.code == "booking_result_unknown"
    assert "我發起的申請" in unknown.value.hint
    # 503, 400, and timeout each produced exactly one POST (never retried).
    assert mock.post_paths.count("/urp/ican/workflow/new") == 3


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (500, "recorded"),
        (502, "recorded"),
        (503, "recorded"),
        (504, "recorded"),
        (599, "recorded"),
        (500, "unchanged"),
        (503, "other_campus"),
        (500, "missing_before"),
        (503, "missing_after"),
        (503, "session_changed"),
    ],
)
def test_booking_server_error_checks_for_a_new_application_once(status: int, outcome: str) -> None:
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    mock.record_successful_booking = outcome not in {"unchanged", "other_campus"}
    vault = _seed_vault()
    events = []

    def respond(request: httpx.Request) -> httpx.Response:
        normal = mock.handler(request)
        if request.url.path == "/urp/ican/workflow/my":
            phase = "after" if mock.booking_forms else "before"
            events.append(phase)
            if outcome == f"missing_{phase}":
                return httpx.Response(200, text="<html>Maintenance</html>")
        if request.method == "POST" and request.url.path == "/urp/ican/workflow/new":
            events.append("post")
            if outcome == "other_campus":
                mock.my_applications.append(("9001", "金龍校區研討室借用申請"))
            if outcome == "session_changed":
                record = vault.load()
                assert record is not None
                vault.save(record.model_copy(update={"login_lineage_id": "another-login"}))
            # The workflow may already have been saved before the server failed.
            return httpx.Response(status, json={"error": "F24TEST"})
        return normal

    client = UrpServicesClient(vault, rpm=6000, transport=httpx.MockTransport(respond))
    args = ("taipa", "2026-12-19", "10:00", "11:00", "HLG101")
    with pytest.raises(AppError) as caught:
        client.book_seminar_room(*args)
    assert caught.value.code == "booking_result_unknown"
    assert "切勿自動重試" in caught.value.hint
    assert str(status) in caught.value.message
    assert "F24TEST" not in caught.value.message
    assert ("較高申請編號" in caught.value.message) is (outcome == "recorded")
    # Never query a different account to establish whether the first booked.
    expected = ["before", "post"] if outcome == "session_changed" else ["before", "post", "after"]
    assert events == expected
