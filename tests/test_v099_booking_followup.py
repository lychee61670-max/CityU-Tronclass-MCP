"""Offline regression coverage for ambiguous receipts and single-shot booking."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from test_issue13_central import _freeze_macau_clock
from test_urp_rooms import RoomMockServer, _seed_vault

from cityu_tronclass_mcp import server
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_services import UrpServicesClient

ARGS = dict(campus="taipa", date="2026-12-19", start_time="10:00", end_time="11:00", room_id="HLG101")
NEW = "/urp/ican/workflow/new"
MY = "/urp/ican/workflow/my"


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    _freeze_macau_clock(monkeypatch)

    def no_real_transport(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Unexpected real HTTP transport")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_real_transport)


@pytest.mark.parametrize("value", ["false", "0", "true", "", None, 0, 1, 0.0, [], {}])
def test_bad_submit_type_is_rejected_before_session_lookup(
    monkeypatch: pytest.MonkeyPatch, value: Any,
) -> None:
    mock = RoomMockServer()
    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(mock.handler))

    def fail() -> None:
        pytest.fail("Unexpected access to session or confirmation")

    monkeypatch.setattr(client, "_load_record", fail)
    with pytest.raises(AppError) as caught:
        client.book_seminar_room(**ARGS, submit=value, on_before_submit=fail)
    assert caught.value.code == "invalid_submit"
    assert not mock.post_paths


@pytest.mark.parametrize("value", ["false", "0"])
def test_false_like_string_never_runs_submission_hook_or_transport(value: str) -> None:
    mock = RoomMockServer()
    mock.workflow_post_json = {"success": True}
    events = []

    def handle(request: httpx.Request) -> httpx.Response:
        events.append("request")
        return mock.handler(request)

    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handle))
    with pytest.raises(AppError) as caught:
        client.book_seminar_room(**ARGS, submit=value, on_before_submit=lambda: events.append("hook"))
    assert caught.value.code == "invalid_submit"
    assert not events


@pytest.mark.parametrize("kwargs", [{}, {"submit": True}, {"submit": False}])
def test_explicit_receipt_and_preview_keep_their_contract(kwargs: dict[str, bool]) -> None:
    mock = RoomMockServer()
    mock.workflow_post_json = {"success": True, "message": "申請已提交"}
    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(mock.handler))
    hooks = []
    result = client.book_seminar_room(**ARGS, **kwargs, on_before_submit=lambda: hooks.append(True))
    submitted = kwargs.get("submit", True)
    assert result["submitted"] is submitted
    assert result["approval_required"] is True
    assert result["status"] == ("submitted" if submitted else "preview")
    assert len(hooks) == mock.post_paths.count(NEW) == int(submitted)


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, ""), (200, "{}"), (200, '{"result":1}'), (204, ""), (302, ""), (503, "")],
)
@pytest.mark.parametrize(
    ("state", "room", "date", "times"),
    [
        ("已取消", "HLG102", "2026-12-21", "14:00–15:00"),
        ("退件", "HLG101", "2026-12-19", "10:00–11:00"),
        ("審批中", "HLG102", "2026-12-19", "10:00–11:00"),
        ("審批中", "HLG101", "2026-12-21", "10:00–11:00"),
        ("審批中", "HLG101", "2026-12-19", "14:00–15:00"),
        ("已批准", "HLG101", "2026-12-19", "10:00–11:00"),
    ],
)
def test_new_number_or_free_text_never_proves_which_booking_was_saved(
    status: int, body: str, state: str, room: str, date: str, times: str,
) -> None:
    mock = RoomMockServer()
    mock.record_successful_booking = False
    form = "圖書館（氹仔校區）研討室借用申請"
    mock.my_applications = [("8000", form)]
    events = []

    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/history-task"):
            pytest.fail("The list must not trigger a detail lookup")
        response = mock.handler(request)
        if request.method == "POST" and path == NEW:
            events.append("submit")
            mock.my_applications.append(("983211", f"{form} {room} {date} {times}"))
            return httpx.Response(status, text=body, headers={"Location": MY})
        if path == MY:
            events.append("list")
            if mock.booking_forms:
                return httpx.Response(200, text=response.text.replace("審批中", state))
        return response

    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handle))
    with pytest.raises(AppError) as caught:
        client.book_seminar_room(**ARGS)
    assert caught.value.code == "booking_result_unknown"
    assert "切勿自動重試" in caught.value.hint
    assert "983211" not in caught.value.message + caught.value.hint
    assert events == ["list", "submit", "list"]
    assert mock.post_paths.count(NEW) == 1


@pytest.mark.parametrize(
    "extra",
    [
        {"status": "已取消"}, {"message": "申請退件"}, {"msg": "提交失敗"},
        {"message": "申请已被拒绝"}, {"is_cancelled": True}, {"returned": True},
        {"message": "Booking has been canceled"}, {"applicationStatus": "rejected"},
        {"data": {"status": "退回"}}, {"data": [{"success": False}]},
        {"data": {"error": "denied"}}, {"data": {"isRejected": True}},
        {"submitted": False}, {"data": {"is_submitted": "false"}},
        {"workflow_status": "RETURNED_TO_APPLICANT"}, {"messages": ["申請已撤回"]},
        {"data": {"statusCode": 403}}, {"message": "未提交"},
        {"message": "申請未提交"}, {"message": "尚未提交申請"},
        {"isSubmitted": False}, {"data": {"submitted": False}},
    ],
)
def test_positive_flag_cannot_override_contradictory_receipt(extra: dict[str, Any]) -> None:
    mock = RoomMockServer()
    mock.workflow_post_json = {"success": True, **extra}
    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(mock.handler))
    with pytest.raises(AppError) as caught:
        client.book_seminar_room(**ARGS)
    assert caught.value.code in {"booking_result_unknown", "urp_booking_failed"}
    assert mock.post_paths.count(NEW) == 1


@pytest.mark.parametrize(
    "raw",
    [
        '{"success":false,"success":true}',
        '{"ok":true,"data":{"status":"cancelled","status":"ok"}}',
    ],
)
def test_duplicate_fields_cannot_hide_a_contradiction(raw: str) -> None:
    mock = RoomMockServer()
    mock.workflow_post_raw_text = raw
    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(mock.handler))
    with pytest.raises(AppError) as caught:
        client.book_seminar_room(**ARGS)
    assert caught.value.code == "booking_result_unknown"
    assert mock.post_paths.count(NEW) == 1


def test_pending_approval_and_policy_text_do_not_contradict_submission() -> None:
    mock = RoomMockServer()
    mock.workflow_post_json = {
        "success": True,
        "approved": False,
        "cancelled": False,
        "message": "申請已提交，逾時會自動取消",
        "policy": "遲到15分鐘自動取消",
        "data": {"submitted": True, "error": None},
    }
    client = UrpServicesClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(mock.handler))
    result = client.book_seminar_room(**ARGS)
    assert result["submitted"] is True
    assert result["approval_required"] is True
    assert mock.post_paths.count(NEW) == 1


def test_unknown_receipt_consumes_confirmation_without_retry_or_detail_lookup() -> None:
    mock = RoomMockServer()
    mock.workflow_post_json = {}
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return mock.handler(request)

    vault = _seed_vault()
    client = UrpServicesClient(vault, rpm=6000, transport=httpx.MockTransport(handle))
    mcp = server.build_server(vault=vault, urp_services=client, allow_local_download_server=False)

    async def exercise() -> None:
        preview = await mcp.call_tool("preview_seminar_room_booking", dict(ARGS))
        assert not preview.is_error
        token = json.loads(preview.content[0].text)["confirmation_token"]
        args = {**ARGS, "confirmation_token": token}
        assert ("POST", NEW) not in calls
        for expected in ("booking_result_unknown", "confirmation_invalid"):
            before = len(calls)
            attempt = await mcp.call_tool("book_seminar_room", dict(args))
            assert attempt.is_error
            assert json.loads(attempt.content[0].text)["error"]["code"] == expected
            if expected == "confirmation_invalid":
                assert len(calls) == before

    asyncio.run(exercise())
    assert calls.count(("POST", NEW)) == 1
    assert calls.count(("GET", MY)) == 2
    assert not any(path.endswith("/history-task") for _, path in calls)
