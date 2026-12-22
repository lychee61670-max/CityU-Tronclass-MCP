"""Regression tests for Issue #13 P2-01 booking confirmation precheck."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.confirmation import ConfirmationStore
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

BOOKING_ARGS = {
    "campus": "taipa",
    "date": "2026-12-19",
    "start_time": "10:00",
    "end_time": "11:00",
    "room_id": "HLG101",
    "purpose": "自習",
}


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp-session",
                    domain=config.URP_HOST,
                ),
                StoredCookie(
                    name="session",
                    value="tc-session",
                    domain=config.TRONCLASS_HOST,
                ),
            ],
            auth_method="browser_sso",
            login_lineage_id="login-lineage-a",
            tronclass_lineage_id="tc-lineage-a",
        )
    )
    return vault


class _HookRooms:
    def __init__(self) -> None:
        self.preview_calls = 0
        self.submit_calls = 0

    def book_seminar_room(
        self,
        *,
        campus: str,
        date: str,
        start_time: str,
        end_time: str,
        room_id: str,
        purpose: str,
        submit: bool = True,
        on_before_submit: Any = None,
    ) -> dict[str, Any]:
        if not submit:
            self.preview_calls += 1
            return {
                "ok": True,
                "status": "preview",
                "campus": campus,
                "date": date,
                "start_time": start_time,
                "end_time": end_time,
                "room_id": room_id,
                "purpose": purpose,
            }
        assert on_before_submit is not None
        on_before_submit()
        self.submit_calls += 1
        return {
            "ok": True,
            "status": "submitted",
            "campus": campus,
            "date": date,
            "start_time": start_time,
            "end_time": end_time,
            "room_id": room_id,
            "purpose": purpose,
        }


class _NoHookRooms:
    def __init__(self) -> None:
        self.preview_calls = 0
        self.submit_calls = 0

    def book_seminar_room(
        self,
        campus: str,
        date: str,
        start_time: str,
        end_time: str,
        room_id: str,
        purpose: str = "自習",
        submit: bool = True,
    ) -> dict[str, Any]:
        if not submit:
            self.preview_calls += 1
            return {
                "ok": True,
                "status": "preview",
                "campus": campus,
                "date": date,
                "start_time": start_time,
                "end_time": end_time,
                "room_id": room_id,
                "purpose": purpose,
            }
        self.submit_calls += 1
        return {
            "ok": True,
            "status": "submitted",
            "campus": campus,
            "date": date,
            "start_time": start_time,
            "end_time": end_time,
            "room_id": room_id,
            "purpose": purpose,
        }


def _build_server(vault: SessionVault, rooms: object) -> Any:
    return server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        urp_services=rooms,  # type: ignore[arg-type]
        allow_local_download_server=False,
    )


def _preview(srv: Any) -> str:
    result = asyncio.run(srv.call_tool("preview_seminar_room_booking", BOOKING_ARGS))
    assert result.is_error is False
    return str(_tool_payload(result)["confirmation_token"])


def test_p2_01_tampered_params_rejected_before_service_call(isolated_env: Path) -> None:
    vault = _seed_vault()
    rooms = _HookRooms()
    srv = _build_server(vault, rooms)
    token = _preview(srv)

    changed = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "room_id": "HLG102", "confirmation_token": token},
        )
    )
    assert changed.is_error is True
    assert _tool_payload(changed)["error"]["code"] == "confirmation_mismatch"
    assert rooms.submit_calls == 0

    # A mismatched attempt must not burn the still-valid preview token.
    submitted = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "confirmation_token": token},
        )
    )
    assert submitted.is_error is False
    assert _tool_payload(submitted)["status"] == "submitted"
    assert rooms.submit_calls == 1

    replay = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "confirmation_token": token},
        )
    )
    assert replay.is_error is True
    assert _tool_payload(replay)["error"]["code"] == "confirmation_invalid"
    assert rooms.submit_calls == 1


def test_p2_01_stale_session_rejected_before_service_call(isolated_env: Path) -> None:
    vault = _seed_vault()
    rooms = _HookRooms()
    srv = _build_server(vault, rooms)
    token = _preview(srv)

    record = vault.load()
    assert record is not None
    vault.save(record.model_copy(update={"tronclass_lineage_id": "tc-lineage-b"}))

    stale = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "confirmation_token": token},
        )
    )
    assert stale.is_error is True
    assert _tool_payload(stale)["error"]["code"] == "confirmation_mismatch"
    assert rooms.preview_calls == 1
    assert rooms.submit_calls == 0


def test_p2_01_no_hook_service_never_submits_with_mismatched_params(
    isolated_env: Path,
) -> None:
    vault = _seed_vault()
    rooms = _NoHookRooms()
    srv = _build_server(vault, rooms)
    token = _preview(srv)

    changed = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "date": "2026-12-20", "confirmation_token": token},
        )
    )
    assert changed.is_error is True
    assert _tool_payload(changed)["error"]["code"] == "confirmation_mismatch"
    assert rooms.submit_calls == 0

    submitted = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "confirmation_token": token},
        )
    )
    assert submitted.is_error is False
    assert rooms.submit_calls == 1

    replay = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "confirmation_token": token},
        )
    )
    assert replay.is_error is True
    assert _tool_payload(replay)["error"]["code"] == "confirmation_invalid"
    assert rooms.submit_calls == 1


def test_p2_01_no_hook_fallback_consumes_before_calling_service(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _seed_vault()
    rooms = _NoHookRooms()
    srv = _build_server(vault, rooms)
    token = _preview(srv)

    def _fail_consume(
        self: ConfirmationStore,
        token_value: str,
        action: str,
        payload: str,
    ) -> None:
        raise AppError("confirmation_invalid", "確認令牌已失效。")

    monkeypatch.setattr(ConfirmationStore, "consume", _fail_consume)

    failed = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {**BOOKING_ARGS, "confirmation_token": token},
        )
    )
    assert failed.is_error is True
    assert _tool_payload(failed)["error"]["code"] == "confirmation_invalid"
    # If the fallback called the service before consume(), submit_calls would be 1.
    assert rooms.submit_calls == 0
