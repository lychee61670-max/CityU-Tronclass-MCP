"""Offline concurrency coverage for retained single-use booking confirmations."""

import asyncio
import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from retained import adapters
from retained.clients import UrpServicesClient
from retained.fixtures import AdapterFixture
from test_issue13_central import _freeze_macau_clock
from test_urp_rooms import RoomMockServer, _seed_vault


@pytest.mark.parametrize("status", [200, 503])
def test_concurrent_calls_with_one_booking_token_reach_urp_once(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    _freeze_macau_clock(monkeypatch)
    mock = RoomMockServer()
    mock.workflow_post_status = status
    vault = _seed_vault()
    client = UrpServicesClient(vault, rpm=6000, transport=httpx.MockTransport(mock.handler))

    # Rendezvous at the server lock so both calls must be in flight before
    # either can consume the token. Use a real lock, with no timing sleeps.
    ready = threading.Barrier(2, timeout=10)
    lock = threading.Lock()

    class BookingLock:
        def __enter__(self):
            ready.wait()
            lock.acquire()

        def __exit__(self, *args):
            lock.release()

    with monkeypatch.context() as patch:
        patch.setattr(adapters, "threading", SimpleNamespace(Lock=BookingLock))
        mcp = AdapterFixture(vault=vault, urp_services=client)

    async def race():
        args = dict(campus="taipa", date="2026-12-19", start_time="10:00", end_time="11:00", room_id="HLG101")
        preview = await mcp.invoke("preview_seminar_room_booking", args)
        assert not preview.is_error
        args["confirmation_token"] = json.loads(preview.content[0].text)["confirmation_token"]
        return await asyncio.gather(*(mcp.invoke("book_seminar_room", dict(args)) for _ in range(2)))

    results = [json.loads(result.content[0].text) for result in asyncio.run(race())]
    outcomes = [r["status"] if r["ok"] else r["error"]["code"] for r in results]
    expected = "submitted" if status == 200 else "booking_result_unknown"
    assert sorted(outcomes) == sorted(["confirmation_invalid", expected])
    # Only the preview and the winning call may perform availability checks.
    assert mock.post_paths.count("/RoomManagement/WebPage/RoomListForForm.aspx") == 2
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
