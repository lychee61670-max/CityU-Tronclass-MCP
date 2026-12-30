"""Regression tests for Issue #13 P1-13: booking HTTP 200 HTML outcome handling.

All URP interactions here use offline ``httpx.MockTransport`` handlers; no real
university endpoint is ever contacted.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_rooms import (
    extract_booking_error_message,
    extract_booking_html_error_message,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

UID = "B24090107630"


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "v092_p113_room_helper",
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


def _freeze_room_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)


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


def test_p113_mixed_html_with_policy_and_hidden_error_stays_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_raw_text = (
        "<html><body>"
        '<div class="alert-danger" style="display:none">超過每日上限，已拒絕。</div>'
        "<p>規則：超過每日借用上限或時段衝突將會被拒絕。</p>"
        "<p>歷史申請：8000 已拒絕。</p>"
        "<script>console.error('超過上限，拒絕申請');</script>"
        "<p>申請已提交，編號 9001。</p>"
        "</body></html>"
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"

    with pytest.raises(AppError) as unknown:
        _book(_client(mock))
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert "9001" in {app_no for app_no, _ in mock.my_applications}


def test_p113_ajax_alert_danger_fragment_is_rejected_without_snapshot_access(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = '<div class="alert-danger">超過當日研討室借用次數上限，已拒絕申請。</div>'
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    post_seen = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_seen
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            response = mock.handler(request)
            post_seen = True
            return response
        if request.url.path == "/urp/ican/workflow/my" and post_seen:
            return httpx.Response(503, text="temporary unavailable")
        return mock.handler(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "超過當日研討室借用次數上限" in rejected.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p113_alert_script_rejection_fails_even_when_snapshots_unavailable(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        "<html><body><script>window.alert('超過當日借用上限，拒絕申請');</script></body></html>"
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    post_seen = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_seen
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            response = mock.handler(request)
            post_seen = True
            return response
        if request.url.path == "/urp/ican/workflow/my" and post_seen:
            return httpx.Response(503, text="temporary unavailable")
        return mock.handler(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "超過當日借用上限" in rejected.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p113_explicit_error_node_after_empty_sibling_still_fails_without_snapshot(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ASP.NET renders one validation span per field; only later ones may be populated."""
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        '<div class="validation-summary-errors"><ul><li style="display:none"></li></ul></div>'
        '<span class="field-validation-error"></span>'
        '<span class="field-validation-error">用途欄位無效，請重新選擇</span>'
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    post_seen = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_seen
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            response = mock.handler(request)
            post_seen = True
            return response
        if request.url.path == "/urp/ican/workflow/my" and post_seen:
            return httpx.Response(503, text="temporary unavailable")
        return mock.handler(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "用途欄位無效" in rejected.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p113_broad_html_rejection_waits_for_snapshots_then_reports_failed(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = "<div>已拒絕：超過當日研討室借用次數上限。</div>"
    mock.workflow_post_content_type = "text/html; charset=utf-8"

    with pytest.raises(AppError) as rejected:
        _book(_client(mock))

    assert rejected.value.code == "urp_booking_failed"
    assert "超過當日研討室借用次數上限" in rejected.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p113_broad_html_rejection_with_unavailable_snapshot_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        "<html><body><p>規則：超過每日上限或時段衝突將會被拒絕。</p>"
        "<p>已拒絕：超過當日研討室借用次數上限。</p></body></html>"
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    post_seen = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_seen
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            response = mock.handler(request)
            post_seen = True
            return response
        if request.url.path == "/urp/ican/workflow/my" and post_seen:
            return httpx.Response(503, text="temporary unavailable")
        return mock.handler(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p113_early_extraction_ignores_broad_plain_text_but_reads_all_error_nodes() -> None:
    broad = (
        "<html><body><p>規則：超過每日上限或時段衝突將會被拒絕。</p>"
        "<p>歷史申請：8000 已拒絕。</p></body></html>"
    )
    assert extract_booking_html_error_message(broad, include_plain=False) == ""
    assert "已拒絕" in extract_booking_html_error_message(broad)

    multi_node = (
        '<div class="validation-summary-errors"><ul><li></li></ul></div>'
        '<span class="field-validation-error"></span>'
        '<span class="field-validation-error">時段已被預約</span>'
    )
    assert extract_booking_html_error_message(multi_node, include_plain=False) == "時段已被預約"


def test_p113_redacts_before_slicing_in_every_error_extraction_path() -> None:
    for prefix_len in (385, 394, 395, 396, 399, 400, 405):
        prefix = "x" * prefix_len + " "

        # JSON payload string
        payload_string = extract_booking_error_message(
            json.dumps(prefix + UID + " 超過上限", ensure_ascii=False)
        )
        assert UID not in payload_string and "B24" not in payload_string

        # JSON dict message value
        message = extract_booking_error_message(
            json.dumps({"Message": prefix + UID + " 超過上限"}, ensure_ascii=False)
        )
        assert UID not in message and "B24" not in message

        # JSON errors mapping and list (600-char boundary path)
        mapping = extract_booking_error_message(
            json.dumps({"errors": {"venue": prefix + UID + " 已被預約"}}, ensure_ascii=False)
        )
        assert UID not in mapping and "B24" not in mapping

        listed = extract_booking_error_message(
            json.dumps(
                {"Errors": [{"field": "venue", "message": prefix + UID + " 已被預約"}]}, ensure_ascii=False
            )
        )
        assert UID not in listed and "B24" not in listed

        # Explicit HTML error node
        explicit = extract_booking_html_error_message(
            f'<html><body><div class="alert-danger">{prefix}{UID}</div></body></html>'
        )
        assert UID not in explicit and "B24" not in explicit

        # alert() message
        alert = extract_booking_html_error_message(
            f'<html><body><script>alert("{prefix}{UID} 已拒絕")</script></body></html>'
        )
        assert UID not in alert and "B24" not in alert
        assert "已拒絕" in alert

        # Broad visible HTML text (marker-centered window)
        broad = extract_booking_html_error_message(f"<html><body><p>{prefix}{UID} 超過上限</p></body></html>")
        assert UID not in broad and "B24" not in broad
        assert "超過上限" in broad
        assert "<red" in broad

        # Known redact_values crossing the boundary
        known = extract_booking_error_message(
            json.dumps({"Message": prefix + "F24TEST 超過上限"}, ensure_ascii=False),
            redact_values=("F24TEST",),
        )
        assert "F24TEST" not in known and "F24" not in known

    # Marker beyond the old 400-char truncation window must still be returned.
    late_marker = extract_booking_html_error_message(f"<html><body><p>{'x' * 520}已拒絕</p></body></html>")
    assert "已拒絕" in late_marker
    assert late_marker != "x" * 400


def test_p113_late_error_node_text_with_uid_is_redacted_before_slice() -> None:
    node = extract_booking_html_error_message(
        f'<div class="alert-error">{"x" * 394} {UID}</div>',
        include_plain=False,
    )
    assert UID not in node
    assert "B24" not in node
    assert "<red" in node
