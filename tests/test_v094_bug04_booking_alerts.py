"""Regression tests for Issue #14 P1 BUG-04 room booking HTML error scan order.

All URP interactions here use offline ``httpx.MockTransport`` handlers; no real
university endpoint is ever contacted.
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
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "v094_bug04_room_helper",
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


def _client_with_events(
    mock: Any,
    *,
    fail_my_after_post: bool = False,
    fail_my_always: bool = False,
) -> tuple[UrpServicesClient, list[str]]:
    events: list[str] = []
    post_seen = False
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_seen
        path = request.url.path
        if path == "/urp/ican/workflow/my":
            marker = "my_after_submit" if post_seen else "my_before_submit"
            if marker not in events:
                events.append(marker)
            if fail_my_always or (fail_my_after_post and post_seen):
                return httpx.Response(503, text="temporary unavailable")
            return original(request)
        if path == "/urp/ican/workflow/new" and request.method == "POST":
            response = original(request)
            post_seen = True
            if "post" not in events:
                events.append("post")
            return response
        return original(request)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    return client, events


def _book(client: UrpServicesClient) -> dict[str, Any]:
    return client.book_seminar_room(
        "taipa",
        "2026-12-19",
        "10:00",
        "11:00",
        "HLG101",
    )


def _track_error_scans(
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
) -> None:
    from cityu_tronclass_mcp import urp_room_booking

    original = urp_room_booking.extract_booking_html_error_message

    def tracked(*args: Any, **kwargs: Any) -> str:
        events.append("scan")
        return original(*args, **kwargs)

    monkeypatch.setattr(
        urp_room_booking,
        "extract_booking_html_error_message",
        tracked,
    )


@pytest.mark.parametrize(
    "html",
    [
        (
            "<html><body><p>申請已提交。</p><script>"
            "function cancelBooking(){ if (confirm('確定取消？')) {"
            " $.post('/cancel'); alert(\"取消失敗\"); } }"
            "</script></body></html>"
        ),
        (
            "<html><body>"
            '<div class="alert alert-danger">注意：遲到15分鐘自動取消</div>'
            "<p>申請已提交。</p></body></html>"
        ),
        (
            "<html><body>"
            '<div class="alert alert-danger">注意：遲到15分鐘自動取消</div>'
            "<script>function cancelBooking(){ alert('取消失敗'); }</script>"
            "<p>申請已提交。</p></body></html>"
        ),
        (
            "<html><body>"
            '<div class="alert-danger">超過當日研討室借用次數上限，已拒絕申請。</div>'
            "</body></html>"
        ),
    ],
)
def test_bug04_list_change_keeps_ambiguous_html_unknown_without_error_scan(
    html: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_raw_text = html
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    client, events = _client_with_events(mock)
    _track_error_scans(monkeypatch, events)

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert "9001" in {app_no for app_no, _ in mock.my_applications}
    assert events == ["my_before_submit", "post", "my_after_submit"]
    assert "scan" not in events


@pytest.mark.parametrize(
    "fragment",
    [
        (
            '<div class="alert-danger">'
            "超過當日研討室借用次數上限，已拒絕申請。</div>"
        ),
        (
            "<html><body><script>"
            "window.alert('超過當日借用上限，拒絕申請');"
            "</script></body></html>"
        ),
        (
            '<div class="validation-summary-errors"><ul><li></li></ul></div>'
            '<span class="field-validation-error"></span>'
            '<span class="field-validation-error">用途欄位無效，請重新選擇</span>'
        ),
    ],
)
def test_bug04_unconfirmed_explicit_rejection_fails_even_snapshot_503(
    fragment: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = fragment
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    client, events = _client_with_events(mock, fail_my_after_post=True)
    _track_error_scans(monkeypatch, events)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert events == ["my_before_submit", "post", "my_after_submit", "scan"]


def test_bug04_unconfirmed_explicit_rejection_fails_even_all_snapshots_503(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        '<div class="alert-danger">超過當日研討室借用次數上限，已拒絕申請。</div>'
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    client, events = _client_with_events(mock, fail_my_always=True)
    _track_error_scans(monkeypatch, events)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "超過當日研討室借用次數上限" in rejected.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert events == ["my_before_submit", "post", "my_after_submit", "scan"]


def test_bug04_unconfirmed_explicit_rejection_fails_after_snapshot_check(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        '<div class="alert-danger">超過當日研討室借用次數上限，已拒絕申請。</div>'
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    client, events = _client_with_events(mock)
    _track_error_scans(monkeypatch, events)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert "超過當日研討室借用次數上限" in rejected.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert events == ["my_before_submit", "post", "my_after_submit", "scan"]


def test_bug04_unconfirmed_broad_text_with_snapshot_503_stays_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        "<html><body>"
        "<p>規則：超過每日上限或時段衝突將會被拒絕。</p>"
        "<p>歷史申請：8000 已拒絕。</p>"
        "<p>申請已提交。</p>"
        "</body></html>"
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    client, events = _client_with_events(mock, fail_my_after_post=True)
    _track_error_scans(monkeypatch, events)

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert events == ["my_before_submit", "post", "my_after_submit", "scan"]
