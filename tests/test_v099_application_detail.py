"""Synthetic ICAN workflow shape checks. The guide records separate live results."""

import html
import json

import httpx
import pytest
from test_v093_p1_15 import _seed_vault

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.schedule_planning import annotate_room_applications
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.urp_workflows import WORKFLOW_MY_URL

PATH = "/urp/ican/workflow/00000000-0000-0000-0000-000000000001/history-task"
HEADERS = """<tr><th>標題</th><th>表單名稱</th><th>遞交人</th>
<th>所屬部門</th><th>狀態</th><th>提交時間</th></tr>"""
VENUE = (
    "date：7/9/2026-7/9/2026 | week：1 | time：0910-1010 | 氹仔校區圖書館研討室 | room：(HLG999)HLG999 樣例"
)
ROOM_FIELD = {"id": "position", "constraints": [{"type": "code", "parameters": {"value": "RoomRental"}}]}


def _row(number="42", name="氹仔校區研討室", state="完成", href=PATH):
    return f"""
    <tr>
      <td><a href="{href}">{number} - PRIVATE-APPLICANT - {name}</a></td>
      <td>{name}</td><td>PRIVATE-APPLICANT</td><td>Office</td>
      <td>{state}</td><td>2026-09-04 11:00</td>
    </tr>
    """


def _listing(*rows):
    return f"<table>{HEADERS}{''.join(rows)}</table>"


def _detail(number="42", venue=VENUE, state="完成", fields=None):
    definition = {"fields": fields if fields is not None else [ROOM_FIELD]}
    form = {"position": venue, "attendees": ["PRIVATE-GROUP-MEMBER"], "remarks": "PRIVATE-REMARK"}
    return f"""
    <input type="hidden" id="wg-form-formId" value="{number}">
    <input type="hidden" id="create-for-no" value="PRIVATE-APPLICANT">
    <input type="hidden" name="form-json" value="{html.escape(json.dumps(definition))}">
    <input type="hidden" name="form-data-json" value="{html.escape(json.dumps(form))}">
    <table><tr><th>#</th><th>任務</th><th>人員姓名</th><th>狀態</th><th>日期</th><th>審批備註</th></tr>
      <tr><td>1</td><td>填寫表單</td><td>PRIVATE-APPLICANT</td><td>完成</td>
        <td>2026-09-04 11:00</td><td>PRIVATE-REMARK</td></tr>
      <tr><td>2</td><td>審批節點 PRIVATE-ROLE</td><td>PRIVATE-STAFF</td><td>{state}</td>
        <td>2026-09-04 12:05</td><td>已批准 待補件 PRIVATE-REMARK</td></tr>
    </table>
    """


def _client(listing, detail=None, *, redirect=False):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        calls.append(request.url.path)
        if str(request.url) == WORKFLOW_MY_URL:
            return httpx.Response(200, text=listing)
        assert request.url.path == PATH and not request.url.query and request.url.host == "urp.cityu.edu.mo"
        if redirect:
            return httpx.Response(302, headers={"Location": "/urp/ican/workflow/other/history-task"})
        assert detail
        return httpx.Response(200, text=detail)

    return UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler)), calls


def test_own_link_field_mapping_and_no_comments_or_staff_data():
    listing = _listing(_row(), _row("41", name="另一申請", href=PATH.replace("001/", "002/")))
    client, calls = _client(listing, _detail())
    plain = client.list_my_service_applications()
    assert plain["count"] == 2 and "detail" not in plain and len(calls) == 1
    result = annotate_room_applications(client.list_my_service_applications(application_no="42"))
    assert result["count"] == 1 and result["applications"][0]["booking_state"] == "unknown"
    assert len(calls) == 3 and calls[-1] == PATH
    detail = result["detail"]
    assert detail["application_no"] == "42" and detail["history_available"]
    assert detail["stages"] == [
        {"step": 1, "kind": "submission", "status": "完成", "date": "2026-09-04T11:00"},
        {"step": 2, "kind": "review", "status": "完成", "date": "2026-09-04T12:05"},
    ]
    assert detail["room_request"] == {
        "date": "2026-09-07",
        "start_time": "09:10",
        "end_time": "10:10",
        "campus": "taipa",
        "room_id": "HLG999",
        "timezone": "Asia/Macau",
    }
    assert detail["returned"] is None and detail["supplement_required"] is None
    rendered = json.dumps(result, ensure_ascii=False)
    for forbidden in ("PRIVATE-", "另一申請", "position", "attendees", "樣例", "ics_content"):
        assert forbidden not in rendered


@pytest.mark.parametrize(
    ("state", "returned", "supplement"),
    [("退件", True, None), ("待補件", None, True), ("PRIVATE-UNKNOWN", None, None)],
)
def test_return_does_not_imply_missing_materials(state, returned, supplement):
    client, _ = _client(_listing(_row(name="測試服務", state=state)), _detail(state=state))
    detail = client.list_my_service_applications(application_no="42")["detail"]
    assert detail["returned"] is returned and detail["supplement_required"] is supplement
    assert "room_request" not in detail
    assert "PRIVATE-" not in json.dumps(detail)


@pytest.mark.parametrize("value", [" ", "４２", "-42", "42/extra", "9" * 21])
def test_invalid_number_never_requests_list(value):
    client, calls = _client(_listing(_row()))
    with pytest.raises(AppError) as err:
        client.list_my_service_applications(application_no=value)
    assert err.value.code == "invalid_application_no" and not calls


@pytest.mark.parametrize(
    "page",
    [
        _listing(_row("41")),
        _listing(_row(), _row()),
        _listing(_row().replace("<tr>", "<tr hidden>")),
        _listing(_row(href="https://example.test" + PATH)),
        _listing(_row(href=PATH + "?query")),
        _listing(_row(href=PATH.replace("001/", "001%2F/"))),
        _listing(_row().replace("</a>", '</a><a href="/extra">extra</a>')),
        _listing(_row()).replace("表單名稱", "異常"),
    ],
)
def test_only_unambiguous_visible_owner_links_are_read(page):
    client, calls = _client(page)
    with pytest.raises(AppError) as err:
        client.list_my_service_applications(application_no="42")
    assert err.value.code in {"application_not_found", "application_link_unverified"}
    assert len(calls) == 1


def test_detail_rejects_redirect_and_mismatched_application():
    for detail, redirect, reason in [
        (_detail("41"), False, "application_mismatch"),
        (None, True, "needs_browser_sso"),
    ]:
        client, calls = _client(_listing(_row()), detail, redirect=redirect)
        with pytest.raises(AppError) as err:
            client.list_my_service_applications(application_no="42")
        assert len(calls) == 2 and err.value.code == reason


@pytest.mark.parametrize(
    "detail",
    [
        _detail(venue=VENUE.replace("week：1", "week：2")),
        _detail(venue=VENUE.replace("0910", "1030")),
        _detail(venue=VENUE.replace("0910", "0909").replace("1010", "2460")),
        _detail(venue=VENUE.replace("氹仔", "金龍")),
        _detail(venue=VENUE.replace(")HLG999", ")HLG998")),
        _detail(venue=VENUE.replace("-7/9/", "-8/9/")),
        _detail(fields=[ROOM_FIELD, {"id": "position"}]),
        _detail(fields=[]),
        _detail().replace('name="form-data-json"', 'name="unexpected"'),
    ],
)
def test_missing_or_conflicting_room_data_is_not_a_booking(detail):
    client, _ = _client(_listing(_row()), detail)
    result = client.list_my_service_applications(application_no="42")["detail"]
    assert result["room_request"] is None and result["history_available"]


def test_unknown_stage_layout_does_not_read_personnel_column():
    client, _ = _client(_listing(_row()), _detail().replace("<th>狀態</th>", "<th>電話</th>"))
    result = client.list_my_service_applications(application_no="42")["detail"]
    assert not result["history_available"] and not result["stages"]
