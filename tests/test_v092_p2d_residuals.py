"""Residual regression checks for Issue #13 P2-01/03/04/06/26."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from cityu_tronclass_mcp import cli, clients, config, http_server
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.confirmation import ConfirmationStore
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _format_loan
from cityu_tronclass_mcp.server import build_server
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


def _seed_room_vault() -> SessionVault:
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
        )
    )
    return vault


class _KwargsOnlyRooms:
    def __init__(self) -> None:
        self.submit_calls = 0

    def book_seminar_room(self, **kwargs: Any) -> dict[str, Any]:
        if kwargs.get("submit") is False:
            return {"ok": True, "status": "preview"}
        self.submit_calls += 1
        return {"ok": True, "status": "submitted"}


def test_p2_01_kwargs_only_duck_service_consumes_before_submit(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _seed_room_vault()
    rooms = _KwargsOnlyRooms()
    srv = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        urp_services=rooms,  # type: ignore[arg-type]
        allow_local_download_server=False,
    )
    preview = asyncio.run(
        srv.call_tool("preview_seminar_room_booking", BOOKING_ARGS)
    )
    assert preview.is_error is False
    token = str(_tool_payload(preview)["confirmation_token"])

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
    assert rooms.submit_calls == 0


TOKEN = "p2d-loopback-http-token-123456789"
INIT_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "1.0"},
    },
}


def test_p2_03_p2_04_inner_space_bracketed_loopback_host(
    isolated_env: Path,
) -> None:
    assert http_server.is_loopback_host("[ ::1 ]") is True
    paths = config.resolve_paths()
    srv = build_server(paths=paths, vault=SessionVault(paths))
    app = http_server.build_authenticated_http_app(
        srv,
        host="[ ::1 ]",
        auth_token=TOKEN,
    )
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Host": "[::1]:8765",
        "Origin": "http://[::1]:8765",
    }
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.post("/mcp", headers=headers, json=INIT_BODY).status_code == 200
        download = client.get(
            "/downloads/" + "a" * 40,
            headers={"Host": "[::1]:8765"},
        )
        assert download.status_code == 404


def test_p2_04_cli_inner_space_bracketed_loopback_uses_loopback_url(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_server: dict[str, Any] = {}
    captured_http: dict[str, Any] = {}
    captured_uvicorn: dict[str, Any] = {}
    monkeypatch.setattr(
        cli,
        "build_server",
        lambda **kwargs: (captured_server.update(kwargs), object())[1],
    )
    monkeypatch.setattr(
        cli,
        "build_authenticated_http_app",
        lambda _server, **kwargs: (captured_http.update(kwargs), object())[1],
    )
    monkeypatch.setattr(
        "uvicorn.run",
        lambda _app, **kwargs: captured_uvicorn.update(kwargs),
    )

    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "[ ::1 ]",
        ]
    )
    assert rc == 0
    assert captured_http["host"] == "[ ::1 ]"
    assert captured_server["download_base_url"] == "http://[::1]:8765"
    assert captured_uvicorn["host"] == "::1"


def test_p2_06_debug_scrubber_handles_escaped_json_and_dotted_keys() -> None:
    escaped = server_mod._scrub_debug_text(
        r'{\"access_token\": \"escaped-access-secret\", '
        r'\"client_secret\": \"escaped-client-secret\"}'
    )
    assert "escaped-access-secret" not in escaped
    assert "escaped-client-secret" not in escaped
    assert "<redacted>" in escaped

    dotted = server_mod._scrub_debug_text("vault.key=dotted-vault-secret")
    assert "dotted-vault-secret" not in dotted


def test_p2_06_client_config_encoding_error_is_wrapped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        clients,
        "_resolve_server_command",
        lambda: ("/tmp/bad\ud800/cityu-mcp", ["serve"]),
    )
    target = tmp_path / "config.toml"
    with pytest.raises(AppError) as exc_info:
        clients.connect_client("codex", apply=True, config_path_override=target)
    assert exc_info.value.code == "client_config_io_failed"


def _seed_primo_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="p2d-primo-session",
                    domain=config.PRIMO_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def test_p2_26_renew_all_empty_item_object_is_unknown() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        return httpx.Response(
            200,
            json={"status": "ok", "data": {"loans": {"loan": [{}]}}},
        )

    client = LibraryAccountClient(
        _seed_primo_vault(),
        transport=httpx.MockTransport(handler),
    )
    assert _format_loan({}) == {}
    with pytest.raises(AppError) as exc_info:
        client.renew_loans(renew_all=True, expected_loan_ids=["L1"])
    assert exc_info.value.code == "library_renew_result_unknown"
    assert calls == ["POST"]


def test_p2_26_pagination_uses_outer_has_more_with_single_object_pages() -> None:
    requested_offsets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/myaccount/loans")
        offset = request.url.params["offset"]
        requested_offsets.append(offset)
        if offset == "1":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "loans": {"loan": {"loanId": "L1", "title": "First"}},
                        "hasMore": True,
                    },
                },
            )
        if offset == "2":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "loans": {
                            "loan": {
                                "loanId": "L2",
                                "title": "Target",
                                "canRenew": "Y",
                            }
                        },
                        "showMore": ["N"],
                    },
                },
            )
        return httpx.Response(404)

    client = LibraryAccountClient(
        _seed_primo_vault(),
        transport=httpx.MockTransport(handler),
    )
    preview = client.renew_loans(loan_id="L2", submit=False)
    assert requested_offsets == ["1", "2"]
    assert [loan["loan_id"] for loan in preview["loans"]] == ["L2"]
