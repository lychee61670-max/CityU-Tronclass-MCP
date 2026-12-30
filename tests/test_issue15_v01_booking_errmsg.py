"""Regression tests for Issue #15 V-01 room booking neutral errmsg handling.

All URP interactions here use the offline ``RoomMockServer`` behind
``httpx.MockTransport``; no real endpoint is ever contacted.
"""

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
from cityu_tronclass_mcp.urp_room_booking import (
    _booking_code_result,
    _booking_error_field_present,
    _extract_booking_error_text,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "issue15_v01_room_helper",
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
    counts = {"my": 0, "post": 0}
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/my":
            counts["my"] += 1
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            counts["post"] += 1
        return original(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    return client, counts


def _book(client: UrpServicesClient) -> dict[str, Any]:
    return client.book_seminar_room(
        "taipa",
        "2026-12-19",
        "10:00",
        "11:00",
        "HLG101",
    )


@pytest.mark.parametrize(
    "text",
    [
        "ok",
        "OK",
        "  Ok  ",
        "success",
        "SUCCESS",
        "\tsuccess\n",
        "okay",
        "Okay",
        "no error",
        "No  Error",
        "NO ERROR",
        "succeeded",
        "Succeeded",
        "  SUCCEEDED  ",
        "succeed",
        "successful",
        "ok.",
        "",
        "   ",
        "0",
        "false",
        "none",
        "null",
    ],
)
def test_v01_neutral_and_success_text_is_not_an_error(text: str) -> None:
    assert _booking_error_field_present(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "error",
        "failed",
        "rejected",
        "not ok",
        "not success",
        "success but conflict",
        "時段衝突",
        "房間不可用",
    ],
)
def test_v01_real_error_text_is_still_an_error(text: str) -> None:
    assert _booking_error_field_present(text) is True


def test_v01_non_string_error_fields_keep_existing_semantics() -> None:
    assert _booking_error_field_present(None) is False
    assert _booking_error_field_present(False) is False
    assert _booking_error_field_present(0) is False
    assert _booking_error_field_present(True) is True
    assert _booking_error_field_present(1) is True
    assert _booking_error_field_present([]) is False
    assert _booking_error_field_present(["時段衝突"]) is True
    assert _booking_error_field_present(["ok"]) is True
    assert _booking_error_field_present({}) is False
    assert _booking_error_field_present({"message": "conflict"}) is True


def test_v01_neutral_error_code_strings_stay_neutral() -> None:
    for value in ("ok", "OK", "success", "okay", "no error", "succeeded", "0", "0000"):
        assert _booking_code_result("error_code", value) == (None, False)


def test_v01_error_codes_still_fail() -> None:
    for kind, value in (
        ("error_code", 40001),
        ("error_code", -1),
        ("error_code", "E_ROOM"),
        ("code", 500),
        ("code", "E_ROOM"),
        ("status_code", 503),
    ):
        result, _ambiguous = _booking_code_result(kind, value)
        assert result is False


@pytest.mark.parametrize("value", ["okay", "Okay", "no error", "No  Error"])
def test_v01_neutral_generic_code_strings_are_not_failures(value: str) -> None:
    flag, _ambiguous = _booking_code_result("code", value)
    assert flag is not False


def test_v01_extract_error_text_ignores_neutral_words() -> None:
    assert _extract_booking_error_text('{"errmsg": "ok"}', None) == ""
    assert _extract_booking_error_text('{"errMsg": "Success"}', None) == ""
    assert _extract_booking_error_text('{"error_message": " No Error "}', None) == ""
    assert _extract_booking_error_text('{"message": "OK"}', None) == ""
    assert "時段衝突" in _extract_booking_error_text('{"errmsg": "時段衝突"}', None)


@pytest.mark.parametrize(
    ("payload", "expected_my_calls"),
    [
        ({"errcode": 0, "errmsg": "ok"}, 2),
        ({"code": 200, "errMsg": "success"}, 1),
        ({"success": True, "error_message": "OK"}, 1),
    ],
)
def test_v01_success_envelopes_do_not_raise_booking_failed(
    payload: dict[str, Any],
    expected_my_calls: int,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_json = payload
    client, counts = _client_with_counter(mock)

    if expected_my_calls == 2:  # Neutral error fields alone carry no success signal.
        with pytest.raises(AppError) as unknown:
            _book(client)
        assert unknown.value.code == "booking_result_unknown"
        assert "較高申請編號" in unknown.value.message
    else:
        result = _book(client)
        assert result["status"] == "submitted"
        assert result["submitted"] is True
    assert counts["my"] == expected_my_calls
    assert counts["post"] == 1
    assert "9001" in {app_no for app_no, _ in mock.my_applications}


@pytest.mark.parametrize(
    "payload",
    [
        {"errmsg": "ok"},
        {"errMsg": "SUCCESS"},
        {"error_message": "  Okay  "},
        {"errmsg": "No   Error"},
        {"errorMessage": "succeeded"},
    ],
)
def test_v01_neutral_only_envelopes_recheck_workflow_my(
    payload: dict[str, Any],
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_json = payload
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert counts["my"] == 2
    assert counts["post"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"errcode": 0, "errmsg": "ok"},
        {"errmsg": "ok"},
        {"errMsg": "success"},
        {"error_message": "OK"},
        {"error_message": "no error"},
    ],
)
def test_v01_neutral_envelopes_without_new_application_are_unknown(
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
    assert "切勿自動重試" in unknown.value.hint
    assert counts["my"] == 2
    assert counts["post"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"code": 200, "errMsg": "success"},
        {"success": True, "error_message": "OK"},
    ],
)
def test_v01_explicit_success_envelopes_still_trust_success_signal(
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

    result = _book(client)

    assert result["submitted"] is True
    assert counts["my"] == 1
    assert counts["post"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"errcode": 40001, "errmsg": "ok"},
        {"errorCode": "E_ROOM", "errMsg": "success"},
        {"code": 500, "error_message": "OK"},
        {"ok": True, "errcode": 500, "errmsg": "no error"},
    ],
)
def test_v01_explicit_error_codes_still_fail_with_neutral_text(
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
    assert counts["post"] == 1


@pytest.mark.parametrize(
    ("payload", "expected_text"),
    [
        ({"ok": True, "errmsg": "時段衝突"}, "時段衝突"),
        ({"success": True, "error_message": "房間不可用"}, "房間不可用"),
        ({"errcode": 0, "errmsg": "超過上限"}, "超過上限"),
        ({"code": 200, "errMsg": "申請人 F24TEST 不符合資格"}, "不符合資格"),
    ],
)
def test_v01_real_error_messages_still_fail(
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
    assert "F24TEST" not in rejected.value.message
    assert counts["my"] == 1
    assert counts["post"] == 1


def test_v01_ambiguous_status_with_neutral_errmsg_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"status": "conflict", "errmsg": "ok"}
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert counts["my"] == 2
    assert counts["post"] == 1


def test_v01_ambiguous_status_with_real_errmsg_still_fails(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"status": "conflict", "errmsg": "時段衝突"}
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "時段衝突" in rejected.value.message
    assert counts["my"] == 1
    assert counts["post"] == 1


def test_v01_http_error_status_with_neutral_errmsg_still_fails(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_status = 400
    mock.workflow_post_json = {"errcode": 0, "errmsg": "ok"}
    client, counts = _client_with_counter(mock)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert counts["my"] == 1
    assert counts["post"] == 1
