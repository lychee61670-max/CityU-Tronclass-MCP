"""Regression tests for Issue #13 P2-19 and P2-20 room booking edge cases."""

from __future__ import annotations

import importlib.util
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_rooms import (
    _field_category_link,
    build_room_booking_payload,
    extract_booking_error_message,
    resolve_room_campus,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "v093_p2_19_20_room_helper",
        Path(__file__).with_name("test_urp_rooms.py"),
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.RoomMockServer


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp-session",
                    domain=config.URP_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _freeze_clock(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hour: int = 8,
    minute: int = 0,
) -> datetime:
    fixed = datetime(
        2026,
        12,
        18,
        hour,
        minute,
        tzinfo=ZoneInfo("Asia/Macau"),
    )
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)
    return fixed


def _client(mock: Any) -> UrpServicesClient:
    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(mock.handler),
    )


def _book(
    client: UrpServicesClient,
    *,
    date_value: str = "2026-12-19",
    start_time: str = "10:00",
    end_time: str = "11:00",
    room_id: str = "HLG101",
) -> dict[str, Any]:
    return client.book_seminar_room(
        "taipa",
        date_value,
        start_time,
        end_time,
        room_id,
    )


@pytest.mark.parametrize(
    ("payload", "expected_reason"),
    [
        (
            {"status": "ok", "code": 500, "message": "數據庫錯誤"},
            "數據庫錯誤",
        ),
        (
            {"status": "ok", "errorCode": "E_ROOM", "message": "房間不可用"},
            "房間不可用",
        ),
        (
            {"status": "ok", "statusCode": 503, "message": "上游逾時"},
            "上游逾時",
        ),
    ],
)
def test_p2_19_error_code_fields_cannot_be_overridden_by_status_ok(
    payload: dict[str, Any],
    expected_reason: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = payload
    my_calls = 0
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal my_calls
        if request.url.path == "/urp/ican/workflow/my":
            my_calls += 1
        return original(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert expected_reason in rejected.value.message
    assert my_calls == 1
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p2_19_code_200_is_still_a_positive_success_code(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"status": "ok", "code": 200}

    result = _book(_client(mock))

    assert result["status"] == "submitted"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p2_19_ambiguous_numeric_flag_checks_workflow_my_and_reports_failure(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"result": 1, "message": "失敗"}
    my_calls = 0
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal my_calls
        if request.url.path == "/urp/ican/workflow/my":
            my_calls += 1
        return original(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "失敗" in rejected.value.message
    assert my_calls == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p2_19_ambiguous_numeric_flag_without_confirmation_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"status": "ok", "result": "1"}
    my_calls = 0
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal my_calls
        if request.url.path == "/urp/ican/workflow/my":
            my_calls += 1
        return original(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert my_calls == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p2_19_ambiguous_numeric_flag_and_a_list_change_do_not_confirm_booking(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_json = {"result": 1}
    my_calls = 0
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal my_calls
        if request.url.path == "/urp/ican/workflow/my":
            my_calls += 1
        return original(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert my_calls == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p2_19_extract_booking_errors_handles_pascal_case_and_lists() -> None:
    fields = [{"id": "purpose-field", "name": "用途 Purpose"}]

    pascal_dict = extract_booking_error_message(
        json.dumps(
            {"Errors": {"purpose-field": "選項無效"}},
            ensure_ascii=False,
        ),
        fields,
    )
    assert pascal_dict == "用途 Purpose：選項無效"

    string_list = extract_booking_error_message(
        json.dumps(
            {"errors": ["超過借用上限", "時段衝突"]},
            ensure_ascii=False,
        )
    )
    assert "超過借用上限" in string_list
    assert "時段衝突" in string_list

    dict_list = extract_booking_error_message(
        json.dumps(
            {
                "Errors": [
                    {"field": "purpose-field", "message": "選項無效"},
                    {"Message": "系統忙碌"},
                ]
            },
            ensure_ascii=False,
        ),
        fields,
    )
    assert "用途 Purpose：選項無效" in dict_list
    assert "系統忙碌" in dict_list

    uid = "B24090107630"
    redacted = extract_booking_error_message(json.dumps({"Errors": [f"{uid} 已被預約"]}, ensure_ascii=False))
    assert uid not in redacted
    assert "<redacted>" in redacted
    assert extract_booking_error_message('{"errors": 0}') == ""


def test_p2_19_errors_list_surfaces_failure_reason_end_to_end(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"Errors": [{"Message": "超過當日借用上限"}]}

    with pytest.raises(AppError) as rejected:
        _book(_client(mock))

    assert rejected.value.code == "urp_booking_failed"
    assert "超過當日借用上限" in rejected.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p2_20_conflict_suggestions_exclude_elapsed_today_slots(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch, hour=13, minute=0)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()

    with pytest.raises(AppError) as conflict:
        _book(
            _client(mock),
            date_value="2026-12-18",
            start_time="15:00",
            end_time="16:00",
            room_id="HLG109",
        )

    assert conflict.value.code == "room_unavailable"
    message = conflict.value.message
    assert "13:00-14:00" in message
    assert "16:30-22:00" in message
    assert "08:30-10:30" not in message
    assert "12:30-14:00" not in message


def _timetable_get_html() -> str:
    return (
        "<html><body>"
        '<form method="post" action="./RoomListForForm.aspx?id=DiscussionRoom">'
        '<input type="hidden" name="__VIEWSTATE" value="viewstate" />'
        "</form></body></html>"
    )


@pytest.mark.parametrize("status", [401, 403])
def test_p2_20_timetable_post_auth_failure_raises_needs_browser_sso(
    status: int,
    isolated_env: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=_timetable_get_html())
        return httpx.Response(status, text="denied")

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with client._session_client() as raw_client, pytest.raises(AppError) as login:
        client._fetch_room_timetable(raw_client, date(2026, 12, 19))

    assert login.value.code == "needs_browser_sso"


@pytest.mark.parametrize(
    "location",
    [
        "/URP/SignIn",
        "/user/login",
        f"https://{config.IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login",
    ],
)
def test_p2_20_timetable_post_login_redirect_raises_needs_browser_sso(
    location: str,
    isolated_env: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=_timetable_get_html())
        return httpx.Response(302, headers={"Location": location})

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with client._session_client() as raw_client, pytest.raises(AppError) as login:
        client._fetch_room_timetable(raw_client, date(2026, 12, 19))

    assert login.value.code == "needs_browser_sso"


def _available_room_client(
    mock: Any,
    *,
    status: int = 200,
    response: httpx.Response | None = None,
) -> UrpServicesClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/RoomManagement/Reports/Room/GetAvailableRoom":
            if response is not None:
                return response
            return httpx.Response(status, text="denied")
        return mock.handler(request)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize("status", [401, 403])
def test_p2_20_get_available_room_auth_failure_raises_needs_browser_sso(
    status: int,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()

    with pytest.raises(AppError) as login:
        _book(_available_room_client(mock, status=status))

    assert login.value.code == "needs_browser_sso"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 0


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(
            302,
            headers={"Location": "/URP/SignIn"},
        ),
        httpx.Response(
            200,
            text=('<html><body><form><input type="password" name="password" /></form></body></html>'),
            headers={"Content-Type": "text/html; charset=utf-8"},
        ),
        httpx.Response(
            200,
            text="<html><script>window.location.href='/URP/SignIn';</script></html>",
            headers={"Content-Type": "text/html; charset=utf-8"},
        ),
    ],
)
def test_p2_20_get_available_room_login_page_or_redirect_raises_sso(
    response: httpx.Response,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()

    with pytest.raises(AppError) as login:
        _book(_available_room_client(mock, response=response))

    assert login.value.code == "needs_browser_sso"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 0


def test_p2_20_field_category_link_is_case_insensitive() -> None:
    mixed_case = "https://urp.cityu.edu.mo/RoomManagement/Reports/Room/CustomizedRoomRental?Category=05"
    assert _field_category_link({"link": mixed_case}) == "05"
    assert (
        _field_category_link(
            {
                "link": (
                    "https://urp.cityu.edu.mo/RoomManagement/Reports/Room/"
                    "CustomizedRoomRental?foo=1&CATEGORY=01"
                )
            }
        )
        == "01"
    )
    assert _field_category_link({"link": "https://urp.cityu.edu.mo/Other?category=01"}) is None

    def form_info(link: str) -> dict[str, Any]:
        return {
            "metadata_id": "4145",
            "create_for_id": "1",
            "create_for_no": "F24TEST",
            "title": "",
            "send_mail": False,
            "fields": [
                {
                    "id": "student-field",
                    "name": "學號",
                    "type": "text",
                    "constraints": [
                        {
                            "type": "code",
                            "parameters": {"value": "RentalUse"},
                        }
                    ],
                },
                {
                    "id": "purpose-field",
                    "name": "用途 Purpose",
                    "type": "select",
                    "options": ["自習", "會議", "其他"],
                    "constraints": [],
                },
                {
                    "id": "venue-field",
                    "name": "租借空間 Venue",
                    "type": "text",
                    "constraints": [
                        {
                            "type": "code",
                            "parameters": {"value": "RoomRental"},
                        }
                    ],
                },
                {
                    "id": "category-link",
                    "name": "分類連結",
                    "type": "link",
                    "link": link,
                    "constraints": [],
                },
            ],
        }

    payload = build_room_booking_payload(
        form_info(mixed_case.replace("Category=05", "Category=01")),
        campus=resolve_room_campus("taipa"),
        venue="venue",
        purpose="自習",
    )
    assert payload["metadataId"] == "4145"

    with pytest.raises(AppError) as mismatch:
        build_room_booking_payload(
            form_info(mixed_case),
            campus=resolve_room_campus("taipa"),
            venue="venue",
            purpose="自習",
        )
    assert mismatch.value.code == "urp_template_mismatch"
