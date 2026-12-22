"""Regression tests for Issue #12 P1-8 room slot grid and current-time rounding.

All HTTP interactions use offline ``httpx.MockTransport`` handlers; no real
URP or CityU endpoint is ever contacted.
"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_rooms import (
    RoomBookingConfig,
    build_room_availability,
    resolve_room_campus,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

MACAU_TZ = ZoneInfo("Asia/Macau")

CUSTOM_TIMETABLE_HTML = """
<html><body>
<table id="ContentPlaceHolder1_uiTable">
  <tr><td>教室名稱</td><td>容量</td><td>8:00</td></tr>
  <tr><td>HLG101 研討室</td><td>15</td><td class="Used">1005-1025</td></tr>
</table>
</body></html>
"""


@pytest.fixture(autouse=True)
def _freeze_room_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_clock(monkeypatch, datetime(2026, 12, 18, 8, 0, tzinfo=MACAU_TZ))


def _set_clock(monkeypatch: pytest.MonkeyPatch, moment: datetime) -> None:
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: moment)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: moment)


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "issue12_room_residuals_helper",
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


def _client(mock: Any, *, handler: Any = None) -> UrpServicesClient:
    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler or mock.handler),
    )


def test_issue12_free_slots_align_inward_to_ten_minute_grid() -> None:
    campus = resolve_room_campus("taipa")
    booking_config = RoomBookingConfig(
        campus=campus,
        floor_name="氹仔圖書館研討室",
        open_windows_by_weekday={5: ((515, 1317),)},  # 08:35-21:57
        booking_start=date(2026, 12, 18),
        date_limit_days=6,
        min_duration_minutes=30,
        max_duration_minutes=180,
        rent_once_room_ids=(),
    )
    rooms = [
        {
            "room_id": "HLG101",
            "room_name": "HLG101 研討室",
            "capacity": 15,
            "busy_intervals": [(605, 625)],  # 10:05-10:25
        }
    ]

    result = build_room_availability(booking_config, date(2026, 12, 18), rooms)

    assert result["rooms"][0]["free_slots"] == [
        {"start": "08:40", "end": "10:00"},
        {"start": "10:30", "end": "21:50"},
    ]


def test_issue12_availability_and_booking_share_aligned_free_slots(
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/RoomManagement/WebPage/RoomListForForm.aspx"
            and request.method == "POST"
        ):
            return httpx.Response(200, text=CUSTOM_TIMETABLE_HTML)
        return original(request)

    client = _client(mock, handler=handler)

    availability = client.get_seminar_room_availability(
        "taipa",
        "2026-12-18",
        "10:10",
        "10:40",
    )
    hlg101 = next(room for room in availability["rooms"] if room["room_id"] == "HLG101")
    assert hlg101["free_slots"] == [
        {"start": "08:30", "end": "10:00"},
        {"start": "10:30", "end": "22:00"},
    ]
    assert availability["requested_slot"]["bookable_within_rules"] is True
    assert availability["available_rooms"] == []
    assert "暫無可用研討室" in availability["message"]

    available_slot = client.get_seminar_room_availability(
        "taipa",
        "2026-12-18",
        "10:30",
        "11:00",
    )
    assert "HLG101" in {room["room_id"] for room in available_slot["available_rooms"]}

    with pytest.raises(AppError) as unavailable:
        client.book_seminar_room(
            "taipa",
            "2026-12-18",
            "10:10",
            "10:40",
            "HLG101",
        )
    assert unavailable.value.code == "room_unavailable"
    assert "08:30-10:00" in unavailable.value.message
    assert "10:30-22:00" in unavailable.value.message
    assert "10:05" not in unavailable.value.message
    assert "10:25" not in unavailable.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 0

    booked = client.book_seminar_room(
        "taipa",
        "2026-12-18",
        "10:30",
        "11:00",
        "HLG101",
    )
    assert booked["status"] == "submitted"
    assert booked["submitted"] is True
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize(
    ("moment", "expected_first_slot", "ten_oclock_bookable"),
    [
        (datetime(2026, 12, 18, 9, 59, 59, 0, tzinfo=MACAU_TZ), "10:00", True),
        (datetime(2026, 12, 18, 10, 0, 0, 0, tzinfo=MACAU_TZ), "10:00", True),
        (datetime(2026, 12, 18, 10, 0, 45, 0, tzinfo=MACAU_TZ), "10:10", False),
        (datetime(2026, 12, 18, 10, 0, 0, 1, tzinfo=MACAU_TZ), "10:10", False),
    ],
)
def test_issue12_current_time_rounds_up_seconds_and_microseconds(
    moment: datetime,
    expected_first_slot: str,
    ten_oclock_bookable: bool,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_clock(monkeypatch, moment)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    client = _client(mock)

    availability = client.get_seminar_room_availability(
        "taipa",
        "2026-12-18",
        "10:00",
        "10:30",
    )
    hlg101 = next(room for room in availability["rooms"] if room["room_id"] == "HLG101")
    assert hlg101["free_slots"][0]["start"] == expected_first_slot
    assert availability["requested_slot"]["bookable_within_rules"] is ten_oclock_bookable
    if ten_oclock_bookable:
        assert "HLG101" in {room["room_id"] for room in availability["available_rooms"]}
    else:
        assert availability["available_rooms"] == []
        assert "已過去" in availability["message"]

    next_start = "10:00" if ten_oclock_bookable else "10:10"
    next_end = "10:30" if ten_oclock_bookable else "10:40"
    next_availability = client.get_seminar_room_availability(
        "taipa",
        "2026-12-18",
        next_start,
        next_end,
    )
    assert next_availability["requested_slot"]["bookable_within_rules"] is True
    assert "HLG101" in {
        room["room_id"] for room in next_availability["available_rooms"]
    }

    if ten_oclock_bookable:
        booked = client.book_seminar_room(
            "taipa",
            "2026-12-18",
            "10:00",
            "10:30",
            "HLG101",
        )
        assert booked["submitted"] is True
        assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    else:
        with pytest.raises(AppError) as past:
            client.book_seminar_room(
                "taipa",
                "2026-12-18",
                "10:00",
                "10:30",
                "HLG101",
            )
        assert past.value.code == "past_time_slot"
        assert mock.post_paths.count("/urp/ican/workflow/new") == 0

        booked = client.book_seminar_room(
            "taipa",
            "2026-12-18",
            "10:10",
            "10:40",
            "HLG101",
        )
        assert booked["submitted"] is True
        assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_issue12_booking_uses_urp_services_clock_entry(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Keep urp_rooms at the fixture's 08:00 clock while moving the public
    # urp_services entry to 10:05; booking must honor the public entry.
    monkeypatch.setattr(
        "cityu_tronclass_mcp.urp_services.macau_now",
        lambda: datetime(2026, 12, 18, 10, 5, tzinfo=MACAU_TZ),
    )
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    client = _client(mock)

    availability = client.get_seminar_room_availability(
        "taipa",
        "2026-12-18",
        "10:00",
        "10:30",
    )

    assert availability["requested_slot"]["bookable_within_rules"] is False
    assert "已過去" in availability["message"]
    with pytest.raises(AppError) as past:
        client.book_seminar_room(
            "taipa",
            "2026-12-18",
            "10:00",
            "10:30",
            "HLG101",
        )
    assert past.value.code == "past_time_slot"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 0
