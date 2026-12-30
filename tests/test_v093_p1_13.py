"""Regression tests for Issue #13 P1-13 room booking HTTP 200 handling."""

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


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "v093_p1_13_room_helper",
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


def test_p1_13_mixed_html_with_rejection_words_checks_list_and_stays_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    mock.workflow_post_raw_text = (
        "<html><body>"
        "<p>規則：超過每日上限或時段衝突將會被拒絕。</p>"
        "<p>歷史申請：8000 已拒絕。</p>"
        "<script>console.error('超過上限，拒絕申請');</script>"
        "<p>申請已提交。</p>"
        "</body></html>"
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"

    with pytest.raises(AppError) as unknown:
        _book(_client(mock))
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert "9002" in {app_no for app_no, _ in mock.my_applications}


def test_p1_13_broad_html_rejection_still_fails_after_after_apps(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        "<html><body><p>已拒絕：超過當日研討室借用次數上限。</p></body></html>"
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"

    with pytest.raises(AppError) as rejected:
        _book(_client(mock))

    assert rejected.value.code == "urp_booking_failed"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p1_13_snapshot_failure_with_broad_html_rejection_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    mock.workflow_post_raw_text = (
        "<html><body>"
        "<p>規則：超過每日上限或時段衝突將會被拒絕。</p>"
        "<p>歷史申請：8000 已拒絕。</p>"
        "<p>申請已提交。</p>"
        "</body></html>"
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


def test_p1_13_pre_submit_snapshot_failure_with_recovered_after_snapshot_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    mock.workflow_post_raw_text = (
        "<html><body>"
        "<p>規則：超過每日上限或時段衝突將會被拒絕。</p>"
        "<p>歷史申請：8000 已拒絕。</p>"
        "<p>申請已提交。</p>"
        "</body></html>"
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    post_seen = False
    my_calls_after_post = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_seen, my_calls_after_post
        if request.url.path == "/urp/ican/workflow/my":
            if not post_seen:
                return httpx.Response(503, text="temporary unavailable before submit")
            my_calls_after_post += 1
            return mock.handler(request)
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            response = mock.handler(request)
            post_seen = True
            return response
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
    assert my_calls_after_post == 1
    assert "9002" in {app_no for app_no, _ in mock.my_applications}


def test_p1_13_snapshot_failure_with_ambiguous_json_message_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.workflow_post_json = {"result": 1, "message": "失敗"}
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


def test_p1_13_explicit_html_error_still_fails_when_snapshot_unavailable(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = (
        '<div class="alert-danger">超過當日研討室借用次數上限，已拒絕申請。</div>'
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
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize(
    "fragment",
    [
        '<div class="alert-danger">超過當日研討室借用次數上限，已拒絕申請。</div>',
        "<div>超過當日研討室借用次數上限，已拒絕申請。</div>",
    ],
)
def test_p1_13_ajax_rejection_fragment_without_html_root_is_rejected(
    fragment: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = fragment
    mock.workflow_post_content_type = "text/html; charset=utf-8"

    with pytest.raises(AppError) as rejected:
        _book(_client(mock))

    assert rejected.value.code == "urp_booking_failed"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p1_13_redacts_before_slicing_and_centers_plain_marker_window() -> None:
    uid = "B24090107630"
    prefix = "x" * 394 + " "

    json_message = extract_booking_error_message(
        json.dumps({"Message": f"{prefix}{uid} 超過上限"}, ensure_ascii=False)
    )
    assert uid not in json_message
    assert "B24" not in json_message
    assert "<red" in json_message

    explicit_html = extract_booking_html_error_message(
        f'<html><body><div class="alert-danger">{prefix}{uid}</div></body></html>'
    )
    assert uid not in explicit_html
    assert "B24" not in explicit_html

    broad_html = extract_booking_html_error_message(
        f"<html><body><p>{prefix}{uid} 超過上限</p></body></html>"
    )
    assert "超過上限" in broad_html
    assert uid not in broad_html
    assert "B24" not in broad_html

    late_marker_html = extract_booking_html_error_message(
        f"<html><body><p>{'x' * 500}已拒絕</p></body></html>"
    )
    assert "已拒絕" in late_marker_html
    assert late_marker_html != "x" * 400
