"""Regression tests for Issue #14 P0 BUG-01 room booking HTTP 200 JSON classification."""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_room_booking import _booking_response_flag
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "v094_bug01_room_helper",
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


def _freeze_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)


def _client_with_counter(mock: Any) -> tuple[UrpServicesClient, dict[str, int]]:
    counts = {"my": 0}
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/my":
            counts["my"] += 1
        return original(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    return client, counts


def _client(mock: Any) -> UrpServicesClient:
    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(mock.handler),
    )


def _book(client: UrpServicesClient) -> dict[str, Any]:
    return client.book_seminar_room(
        "taipa",
        "2026-12-19",
        "10:00",
        "11:00",
        "HLG101",
    )


def test_bug01_unknown_status_result_strings_are_marked_ambiguous() -> None:
    for key in ("status", "Status", "result", "Result"):
        flag, ambiguous = _booking_response_flag(key, "conflict")
        assert flag is None
        assert ambiguous is True
        flag, ambiguous = _booking_response_flag(key, "   ")
        assert flag is None
        assert ambiguous is False
        flag, ambiguous = _booking_response_flag(key, None)
        assert flag is None
        assert ambiguous is False


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 200, "status": "conflict"},
        {"code": 200, "result": "conflict"},
        {"status": "unknown-status", "ok": True},
        {"result": "未知", "success": "true"},
    ],
)
def test_bug01_unknown_status_cannot_be_overridden_by_success_fields(
    payload: dict[str, Any],
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = payload
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert counts["my"] == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_bug01_unknown_status_cannot_be_confirmed_by_new_number(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_json = {"code": 200, "status": "conflict"}
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert counts["my"] == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_bug01_unknown_status_with_error_message_fails_after_workflow_my(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {
        "code": 200,
        "status": "conflict",
        "message": "時段衝突",
    }
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "時段衝突" in rejected.value.message
    assert counts["my"] == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"ok": True, "errcode": 40001},
        {"ok": True, "errCode": "E_ROOM"},
        {"code": 200, "ErrCode": 500},
        {"success": True, "err_code": "E01"},
    ],
)
def test_bug01_errcode_variants_are_explicit_failures(
    payload: dict[str, Any],
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = payload
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert counts["my"] == 1
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_bug01_zero_errcode_is_neutral_for_success(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"ok": True, "errcode": 0, "errCode": ""}

    result = _book(_client(mock))

    assert result["submitted"] is True


@pytest.mark.parametrize(
    ("payload", "expected_text"),
    [
        ({"ok": True, "error_message": "時段衝突"}, "時段衝突"),
        ({"ok": True, "errmsg": "房間不可用"}, "房間不可用"),
        ({"ok": True, "errMsg": "超過上限"}, "超過上限"),
    ],
)
def test_bug01_error_message_variants_are_explicit_failures(
    payload: dict[str, Any],
    expected_text: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = payload
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert expected_text in rejected.value.message
    assert counts["my"] == 1
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_bug01_empty_errmsg_is_not_an_error(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"ok": True, "error_message": "", "errmsg": None}

    result = _book(_client(mock))

    assert result["submitted"] is True


def test_bug01_errmsg_is_redacted(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"ok": True, "errmsg": "申請人 F24TEST 不符合資格"}

    with pytest.raises(AppError) as rejected:
        _book(_client(mock))

    assert rejected.value.code == "urp_booking_failed"
    assert "F24TEST" not in rejected.value.message
    assert "<redacted>" in rejected.value.message


@pytest.mark.parametrize("raw_text", ["1", "1.0", '"1"'])
def test_bug01_bare_json_one_requires_workflow_my_confirmation(
    raw_text: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = raw_text
    mock.workflow_post_content_type = "application/json"
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert counts["my"] == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize("raw_text", ["1", "1.0", '"1"'])
def test_bug01_bare_json_one_stays_unknown_when_new_number_appears(
    raw_text: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_raw_text = raw_text
    mock.workflow_post_content_type = "application/json"
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert counts["my"] == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize("raw_text", ["0", "0.0", '"0"'])
def test_bug01_bare_json_zero_is_not_an_immediate_failure(
    raw_text: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = raw_text
    mock.workflow_post_content_type = "application/json"
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert counts["my"] == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize("raw_text", ["0", "0.0", '"0"'])
def test_bug01_bare_json_zero_stays_unknown_when_new_number_appears(
    raw_text: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_raw_text = raw_text
    mock.workflow_post_content_type = "application/json"
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert counts["my"] == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert any(app_no == "9001" for app_no, _ in mock.my_applications)


def test_bug01_recognized_explicit_success_still_skips_recheck(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"status": "ok", "code": 200}
    client, counts = _client_with_counter(mock)

    result = _book(client)

    assert result["submitted"] is True
    assert counts["my"] == 1
