"""The MCP wrapper must not turn a rejected or changed preview into a confirmation."""

import asyncio
import json

import pytest
from test_v093_p2_01 import BOOKING_ARGS

from cityu_tronclass_mcp.server import build_server


def _preview(response):
    class Service:
        def preview_seminar_room_booking(self, **fields):
            assert "submit" not in fields and "expected_session" in fields
            return response

    server = build_server(urp_services=Service(), allow_local_download_server=False)
    reply = asyncio.run(server.call_tool("preview_seminar_room_booking", BOOKING_ARGS.copy()))
    return reply.is_error, json.loads(reply.content[0].text)


@pytest.mark.parametrize(
    "changes",
    [
        {"ok": False},
        {"ok": "true"},
        {"error": {"code": "not_available"}},
        {"status": "failed"},
        {"status": "submitted", "submitted": True},
        {"submitted": True},
        {"submitted": "false"},
        {"date": "2026-12-20"},
        {"campus": "golden_dragon"},
        {"start_time": "10:30"},
        {"end_time": "12:00"},
        {"purpose": "會議"},
        {"room_id": "HLG102"},
        {"room_id": []},
        {"room_id": ""},
        {"campus": "PRIVATE_BRANCH_NAME"},
    ],
)
def test_changes_or_failures_cannot_issue_a_confirmation(changes):
    failed, payload = _preview(
        {"ok": True, "status": "preview", "submitted": False, **BOOKING_ARGS, **changes}
    )
    assert failed and not payload["ok"]
    assert payload["error"]["code"] == "booking_preview_mismatch"
    assert "confirmation_token" not in payload and "PRIVATE_" not in str(payload)


def test_equivalent_labels_still_issue_a_preview():
    failed, payload = _preview(
        dict(
            ok=True,
            status="preview",
            submitted=False,
            campus="氹仔",
            purpose="study",
            date="19/12/2026",
            room_id="hlg101",
            start_time="10:0",
            end_time="11:00",
        )
    )
    assert not failed and "confirmation_token" not in payload
    assert payload["submitted"] is False
