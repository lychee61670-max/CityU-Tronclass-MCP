"""Comprehensive regression tests for Issue #11 audit (P0-1..P0-7, P1-1..P1-8, P2-1..P2-6)."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zipfile import ZipFile
from zoneinfo import ZoneInfo

import httpx
import pytest
from icalendar import Calendar
from starlette.applications import Starlette
from starlette.testclient import TestClient

from cityu_tronclass_mcp import (
    cli,
    clients,
    config,
    diagnostics,
    http_server,
    ics_export,
    library_login,
    materials,
    privacy,
    probe,
    setup_web,
)
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp import vault as vault_mod
from cityu_tronclass_mcp.confirmation import ConfirmationStore
from cityu_tronclass_mcp.download_links import DownloadLinkBroker, attach_asgi_download_route
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _format_loan
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.urp_timetable import TimetableSession, UrpTimetableClient, merge_adjacent_sessions
from cityu_tronclass_mcp.vault import (
    KEYRING_ACCOUNT,
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
    export_portable_session,
)


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def test_p0_1_primo_camelcase_safe_keys_and_renewal_preview(isolated_env: Path) -> None:
    formatted = _format_loan(
        {
            "id": "L1",
            "title": "Python",
            "dueDate": "2026-12-31",
            "loanDate": "2026-12-01",
            "subLocation": "Main",
            "callNumber": "QA76",
            "canRenew": True,
            "patronName": "Secret Name",
        }
    )
    assert formatted["loan_id"] == "L1"
    assert formatted["due_date"] == "2026-12-31"
    assert formatted["loan_date"] == "2026-12-01"
    assert formatted["location"] == "Main"
    assert formatted["call_number"] == "QA76"
    assert formatted["can_renew"] is True
    assert "patronName" not in formatted["details"]

    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value="p1", domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
        )
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/myaccount/fines"):
            return httpx.Response(
                200,
                json={"status": "ok", "data": {"fines": {"fine": [{"fineSum": "25.50", "title": "Book"}]}}},
            )
        if req.url.path.endswith("/myaccount/loans"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "loans": {
                            "loan": [{"id": "L1", "title": "Book", "dueDate": "2026-12-31", "canRenew": True}]
                        }
                    },
                },
            )
        return httpx.Response(404)

    acct = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    assert acct.get_fines()["total_fines"] == 25.5
    preview = acct.renew_loans(loan_id="L1", submit=False)
    assert preview["loans"][0]["can_renew"] is True
    assert preview["loans"][0]["due_date"] == "2026-12-31"


def test_p0_2_http_transport_security_hosts_origins_ipv6_and_download_guard(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    srv = server_mod.build_server(paths=config.resolve_paths(), vault=SessionVault(config.resolve_paths()))
    token = "http-security-strong-token-987654"

    # Unspecified bind 0.0.0.0 without allowed_hosts or public_url must fail closed, never use ["*"].
    with pytest.raises(AppError) as missing_hosts:
        http_server.build_authenticated_http_app(
            srv,
            host="0.0.0.0",
            allow_remote=True,
            auth_token=token,
            trust_proxy=True,
        )
    assert missing_hosts.value.code == "allowed_hosts_required"

    with pytest.raises(AppError) as wildcard_err:
        http_server.build_authenticated_http_app(
            srv,
            host="0.0.0.0",
            allow_remote=True,
            auth_token=token,
            trust_proxy=True,
            allowed_hosts=["*"],
        )
    assert wildcard_err.value.code == "invalid_allowed_hosts"

    # docker-compose style: 0.0.0.0 + --insecure-http + loopback allowed_hosts accepts localhost + http Origin.
    compose_app = http_server.build_authenticated_http_app(
        srv,
        host="0.0.0.0",
        allow_remote=True,
        auth_token=token,
        allow_insecure_http=True,
        allowed_hosts=["127.0.0.1", "localhost", "[::1]"],
    )
    init_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Origin": "http://localhost:8765",
    }
    with TestClient(compose_app, base_url="http://localhost:8765") as client:
        resp = client.post("/mcp", headers=headers, json=init_body)
        assert resp.status_code == 200

    # Non-loopback IPv6 literal preserves brackets in Host/Origin validation.
    ipv6_srv = server_mod.build_server(paths=config.resolve_paths(), vault=SessionVault(config.resolve_paths()))
    ipv6_app = http_server.build_authenticated_http_app(
        ipv6_srv,
        host="2001:db8::1",
        allow_remote=True,
        auth_token=token,
        allow_insecure_http=True,
    )
    ipv6_headers = {**headers, "Origin": "http://[2001:db8::1]:8765"}

    async def _exercise_ipv6() -> int:
        async with ipv6_app.app.router.lifespan_context(ipv6_app.app):
            transport = httpx.ASGITransport(app=ipv6_app)
            async with httpx.AsyncClient(transport=transport, base_url="http://[2001:db8::1]:8765") as client:
                resp_v6 = await client.post("/mcp", headers=ipv6_headers, json=init_body)
                return resp_v6.status_code

    assert asyncio.run(_exercise_ipv6()) == 200

    # CLI serve on 0.0.0.0 without --public-url must not synthesize http://127.0.0.1:8765.
    captured_build: dict[str, object] = {}

    def fake_build_server(**kwargs: object) -> object:
        captured_build.update(kwargs)
        return srv

    monkeypatch.setenv(http_server.HTTP_TOKEN_ENV, token)
    monkeypatch.setattr(cli, "build_server", fake_build_server)
    monkeypatch.setattr("uvicorn.run", lambda *_a, **_k: None)
    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "0.0.0.0",
            "--allow-remote",
            "--trust-proxy",
            "--allowed-hosts",
            "mcp.example.com",
        ]
    )
    assert rc == 0
    assert captured_build["download_base_url"] == ""


def test_p0_3_midweek_semester_start_does_not_shift_monday_classes() -> None:
    meetings = [
        ics_export.CourseMeeting(
            course_name="Monday Class",
            weekday=1,
            start_time="09:00",
            end_time="10:30",
            weeks=[1, 2],
        ),
        ics_export.CourseMeeting(
            course_name="Friday Class",
            weekday=5,
            start_time="14:00",
            end_time="15:30",
            weeks=[1, 2],
        ),
    ]
    # Semester officially starts Wednesday 2026-09-02 (Week 1 Monday is 2026-08-31).
    ics_text, summary = ics_export.build_timetable_ics(meetings, semester_start_date="2026-09-02")
    assert summary["week1_monday"] == "2026-08-31"
    assert summary["adjusted_start_to_monday"] is True
    assert summary["skipped_before_start_count"] == 1

    parsed = Calendar.from_ical(ics_text)
    by_title: dict[str, list[str]] = {}
    for comp in parsed.walk():
        if comp.name == "VEVENT":
            by_title.setdefault(str(comp.get("SUMMARY")), []).append(
                str(comp.get("DTSTART").dt.date())
            )
    assert by_title["Friday Class"] == ["2026-09-04", "2026-09-11"]
    assert by_title["Monday Class"] == ["2026-09-07"]  # Week 2 Monday, NOT shifted to 2026-09-14!


def test_p0_4_confirmation_normalization_session_binding_and_pool_guard(isolated_env: Path) -> None:
    # Pool guard + SHA-256 digest storage
    store = ConfirmationStore(max_pending=2)
    t1 = store.issue("a", "p1")["confirmation_token"]
    t2 = store.issue("a", "p2")["confirmation_token"]
    assert t1 not in store._tokens
    with pytest.raises(AppError) as full_err:
        store.issue("a", "p3")
    assert full_err.value.code == "confirmation_limit_exceeded"
    # First token was NOT evicted by overflow attempts!
    store.consume(t1, "a", "p1")
    store.consume(t2, "a", "p2")

    # Canonicalized booking fingerprint + session & renew_all loan-list binding
    class FakeRooms:
        def book_seminar_room(self, **kwargs: object) -> dict[str, object]:
            return {
                "ok": True,
                "status": "submitted" if kwargs.get("submit", True) else "preview",
                "campus": "golden_dragon",
                "date": "2026-12-20",
                "start_time": "09:00",
                "end_time": "10:00",
                "room_id": "GDCF2031",
                "purpose": "自習",
            }

    class FakeLib:
        def __init__(self) -> None:
            self.loans = [{"loan_id": "L1"}, {"loan_id": "L2"}]

        def renew_loans(self, *, loan_id: str = "", renew_all: bool = False, submit: bool = True) -> dict:
            if not submit:
                return {"ok": True, "status": "preview", "loans": list(self.loans)}
            return {"ok": True, "status": "submitted", "renewed_count": len(self.loans)}

    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="ASP.NET_SessionId", value="u1", domain=config.URP_HOST),
                StoredCookie(name="JSESSIONID", value="p1", domain=config.PRIMO_HOST),
            ],
            auth_method="browser_sso",
            account_hint="B22****01",
        )
    )
    fake_lib = FakeLib()
    srv = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        urp_services=FakeRooms(),  # type: ignore[arg-type]
        library_account=fake_lib,  # type: ignore[arg-type]
    )

    prev = asyncio.run(
        srv.call_tool(
            "preview_seminar_room_booking",
            {
                "campus": "金龍",
                "date": "20/12/2026",
                "start_time": "9:00",
                "end_time": "10:00",
                "room_id": "G2031",
                "purpose": "study",
            },
        )
    )
    assert prev.is_error is False
    tok = _tool_payload(prev)["confirmation_token"]

    booked = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {
                "campus": "golden_dragon",
                "date": "2026-12-20",
                "start_time": "09:00",
                "end_time": "10:00",
                "room_id": "GDCF2031",
                "purpose": "自習",
                "confirmation_token": tok,
            },
        )
    )
    assert booked.is_error is False
    assert _tool_payload(booked)["status"] == "submitted"

    # renew_all loan set change invalidates token
    lib_prev = asyncio.run(srv.call_tool("preview_library_renewal", {"renew_all": True}))
    lib_tok = _tool_payload(lib_prev)["confirmation_token"]
    fake_lib.loans.append({"loan_id": "L3"})
    changed = asyncio.run(
        srv.call_tool("renew_library_loans", {"renew_all": True, "confirmation_token": lib_tok})
    )
    assert changed.is_error is True
    assert _tool_payload(changed)["error"]["code"] == "confirmation_mismatch"


def test_p0_5_chainer_keyring_rejection_and_isolated_home_host_key_protection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class PlaintextKeyring:
        __module__ = "keyrings.alt.file"

    class NativeMacKeyring:
        __module__ = "keyring.backends.macOS"

    class FakeChainer:
        __module__ = "keyring.backends.chainer"

        def __init__(self, backends: list[object]) -> None:
            self.backends = backends

    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: FakeChainer([PlaintextKeyring()]))
    assert vault_mod._keyring_backend_is_safe() is False

    monkeypatch.setattr(
        vault_mod.keyring,
        "get_keyring",
        lambda: (_ for _ in ()).throw(RuntimeError("dbus unavailable")),
    )
    assert vault_mod._keyring_backend_is_safe() is False

    monkeypatch.setattr(
        vault_mod.keyring,
        "get_keyring",
        lambda: FakeChainer([NativeMacKeyring(), PlaintextKeyring()]),
    )
    assert vault_mod._keyring_backend_is_safe() is True

    # Host legacy "vault-key" must NEVER be read or deleted by an isolated CITYU_TRONCLASS_MCP_HOME.
    keyring_store: dict[tuple[str, str], str] = {
        (config.APP_NAME, KEYRING_ACCOUNT): "HOST_PRODUCTION_FERNET_KEY"
    }
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(tmp_path / "iso_home"))
    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: NativeMacKeyring())
    monkeypatch.setattr(vault_mod.keyring, "get_password", lambda s, a: keyring_store.get((s, a)))
    monkeypatch.setattr(vault_mod.keyring, "set_password", lambda s, a, v: keyring_store.__setitem__((s, a), v))
    monkeypatch.setattr(vault_mod.keyring, "delete_password", lambda s, a: keyring_store.pop((s, a), None))

    iso_vault = SessionVault(config.resolve_paths())
    iso_vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="iso", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )
    assert keyring_store[(config.APP_NAME, KEYRING_ACCOUNT)] == "HOST_PRODUCTION_FERNET_KEY"
    iso_vault.clear()
    assert keyring_store[(config.APP_NAME, KEYRING_ACCOUNT)] == "HOST_PRODUCTION_FERNET_KEY"


def test_p0_6_and_p0_7_library_login_timeout_expired_cookie_and_status_split(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # P0-7: expired Primo cookie raises library_not_authenticated before network
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="JSESSIONID",
                    value="expired-primo",
                    domain=config.PRIMO_HOST,
                    expires=int(time.time()) - 60,
                )
            ],
            auth_method="browser_sso",
        )
    )
    called = False

    def fail_if_called(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    lib_client = LibraryAccountClient(vault, transport=httpx.MockTransport(fail_if_called))
    with pytest.raises(AppError) as exp_err:
        lib_client.get_account()
    assert exp_err.value.code == "library_not_authenticated"
    assert called is False

    # Primo-only login does NOT report TronClass logged_in=True or emit TronClass-only URP warning
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value="valid-primo", domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
        )
    )
    st = vault.status()
    assert st["logged_in"] is False
    assert st["tronclass_session"] is False
    assert st["library_session"] is True
    assert st["urp_warning"] == ""
    assert cli.main(["status", "--verify"]) == 1
    captured_status = capsys.readouterr()
    assert captured_status.out == ""
    out_err = json.loads(captured_status.err)
    assert out_err["ok"] is False
    assert out_err["error"]["code"] == "not_authenticated"

    # P0-6: login_library_via_browser deduplicates verify calls and reaches library_login_timeout
    verify_calls = 0
    now_mono = [0.0]

    class FakeProc:
        pid = 99999

        def poll(self) -> None:
            return None

    monkeypatch.setattr(library_login, "find_system_browser", lambda _p="": Path("/bin/echo"))
    monkeypatch.setattr(library_login, "_pick_free_port", lambda: 9333)
    monkeypatch.setattr(library_login.subprocess, "Popen", lambda *_a, **_k: FakeProc())
    monkeypatch.setattr(library_login, "_terminate_browser_tree", lambda _p: None)
    monkeypatch.setattr(library_login, "_cdp_close_browser", lambda *_a: None)
    monkeypatch.setattr(library_login, "_get_cdp_browser_ws", lambda _port: "")
    monkeypatch.setattr(
        library_login,
        "_list_cdp_pages",
        lambda _port: [
            {
                "url": f"https://{config.PRIMO_HOST}/discovery/account",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9333/devtools/page/NEW",
            }
        ],
    )
    monkeypatch.setattr(
        library_login,
        "_cdp_get_cookies",
        lambda ws: [{"name": "anon", "value": "1", "domain": config.PRIMO_HOST, "path": "/"}]
        if ws.endswith("NEW")
        else [],
    )

    def fake_verify(_cookies: list[StoredCookie]) -> bool:
        nonlocal verify_calls
        verify_calls += 1
        return False

    def fake_sleep(_s: float) -> None:
        now_mono[0] += 10.0

    monkeypatch.setattr(library_login, "_verify_primo_cookies", fake_verify)
    monkeypatch.setattr(library_login.time, "monotonic", lambda: now_mono[0])
    monkeypatch.setattr(library_login.time, "sleep", fake_sleep)

    with pytest.raises(AppError) as timeout_err:
        library_login.login_library_via_browser(timeout_seconds=30, ephemeral=True, vault=vault)
    assert timeout_err.value.code == "library_login_timeout"
    assert verify_calls == 3  # Retries are throttled by the 5s cooldown instead of locked forever.


def test_p1_1_valid_download_ticket_survives_unauthenticated_probe_flood(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/1/activities":
            return httpx.Response(
                200,
                json={"activities": [{"id": 1, "title": "A", "uploads": [{"id": 9, "name": "ok.txt", "allow_download": True}]}]},
            )
        if request.url.path == "/api/uploads/9/blob":
            return httpx.Response(200, content=b"valid-payload")
        return httpx.Response(404)

    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=config.resolve_paths().cache_dir,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        local_max_requests=2,
        local_rate_window_seconds=60.0,
    )
    app = Starlette()
    attach_asgi_download_route(app, broker)
    issued = broker.issue(upload_id=9, course_id=1, filename="ok.txt")
    path = urlparse(issued["download_url"]).path

    with TestClient(app) as client:
        for _ in range(2):
            assert client.get("/downloads/" + "a" * 43).status_code == 404
        assert client.get("/downloads/" + "b" * 43).status_code == 429
        # Legitimate ticket STILL succeeds despite the 429 probe flood!
        ok_resp = client.get(path)
        assert ok_resp.status_code == 200
        assert ok_resp.content == b"valid-payload"


def test_p1_2_setup_fragment_cookie_handshake_and_import_session_preserves_library(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = SessionVault(config.resolve_paths())
    srv = setup_web._make_setup_server(vault=vault, port=0)
    assert getattr(srv, "setup_token", "") != ""
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        # Query ?token= must be rejected with 403
        with pytest.raises(urllib.error.HTTPError) as q_err:
            opener.open(f"{base}/?token={srv.setup_token}", timeout=5.0)
        assert q_err.value.code == 403

        with opener.open(base + "/", timeout=5.0) as page_resp:
            html = page_resp.read().decode("utf-8")
        assert srv.setup_token not in html
        auth_req = urllib.request.Request(
            base + "/api/session-auth",
            data=b"",
            headers={"Origin": base, "X-Setup-Token": srv.setup_token},
            method="POST",
        )
        with opener.open(auth_req, timeout=5.0) as auth_resp:
            assert auth_resp.headers.get("Set-Cookie") is None
            auth_payload = json.loads(auth_resp.read().decode("utf-8"))
        assert auth_payload["ok"] is True
        assert auth_payload.get("csrf_token")
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5.0)

    # CLI import-session preserves existing Primo VE cookies
    source_vault = SessionVault(config.AppPaths(data_dir=tmp_path / "src_d", cache_dir=tmp_path / "src_c"))
    source_vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="imported-tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
            account_hint="B22****01",
            account_key=account_key_from_identifier("B22000001"),
        )
    )
    bundle_file = tmp_path / "session.bundle"
    bundle_file.write_text(export_portable_session(source_vault, "strong-passphrase-123"), encoding="utf-8")

    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="JSESSIONID", value="keep-primo", domain=config.PRIMO_HOST)],
            auth_method="browser_sso",
            account_hint="B22****01",
            account_key=account_key_from_identifier("B22000001"),
            library_account_key=account_key_from_identifier("B22000001"),
        )
    )
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "strong-passphrase-123")
    assert cli.main(["import-session", "--in", str(bundle_file)]) == 0
    reloaded = vault.load()
    assert reloaded is not None
    domains = {c.domain: c.value for c in reloaded.cookies}
    assert domains[config.TRONCLASS_HOST] == "imported-tc"
    assert domains[config.PRIMO_HOST] == "keep-primo"


def test_p1_3_and_p1_5_room_positive_confirmation_past_slots_and_brokered_graduation_doc(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "test_urp_rooms_helper",
        Path(__file__).with_name("test_urp_rooms.py"),
    )
    assert spec is not None and spec.loader is not None
    room_test_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(room_test_mod)
    RoomMockServer = room_test_mod.RoomMockServer

    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST)],
            auth_method="browser_sso",
        )
    )
    # Freeze Macau time to 2026-12-18 15:05 -> 10:00-11:00 on 2026-12-18 is in the past!
    fixed_afternoon = datetime(2026, 12, 18, 15, 5, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed_afternoon)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed_afternoon)

    room_mock = RoomMockServer()
    svc = UrpServicesClient(vault, rpm=6000, transport=httpx.MockTransport(room_mock.handler))
    avail = svc.get_seminar_room_availability("taipa", "2026-12-18", "10:00", "11:00")
    assert avail["requested_slot"]["bookable_within_rules"] is False
    assert "已過去" in avail["message"]

    with pytest.raises(AppError) as past_err:
        svc.book_seminar_room("taipa", "2026-12-18", "10:00", "11:00", "HLG101")
    assert past_err.value.code == "past_time_slot"

    # Future date 2026-12-19: test {"Result": false} and HTML business rejection
    room_mock.workflow_post_json = {"Result": False, "Message": "超過當日借用次數"}
    with pytest.raises(AppError) as res_false:
        svc.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "HLG101")
    assert res_false.value.code == "urp_booking_failed"

    # P1-5: get_graduation_document_download_link brokers URL without leaking upstream token
    class FakeTc:
        def find_campus_app_url(self, _kw: tuple[str, ...]) -> str:
            return "https://urp.cityu.edu.mo/Edurp.web/outerLoginForStudent?other=TOK"

    def grad_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="ok")
        if req.url.path == "/Edurp.Web/api/acade/login/Student":
            return httpx.Response(200, json={"Role": "Student"})
        if req.url.path.endswith("/GraduationStatus"):
            return httpx.Response(200, json="graduated")
        if req.url.path.endswith("/GetExportFilePara"):
            return httpx.Response(
                200,
                json=[
                    {
                        "Para_PhsiName": "GradCert",
                        "Para_DispName": "畢業證書",
                        "Para_DispNameInEnglish": "Graduation Certificate",
                    }
                ],
            )
        if req.url.path.endswith("/Download/GradCert"):
            return httpx.Response(
                200,
                json="https://urp.cityu.edu.mo/Edurp.Web/secret-download?sig=UPSTREAM_SECRET_SIG",
            )
        if req.url.path == "/Edurp.Web/secret-download":
            return httpx.Response(200, content=b"%PDF-1.4 grad cert")
        return httpx.Response(404)

    transport = httpx.MockTransport(grad_handler)
    http_cli = TronClassHttpClient(vault, rpm=6000, transport=transport)
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=config.resolve_paths().cache_dir,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
    )
    broker.media_transport = transport
    grad_svc = UrpServicesClient(vault, rpm=6000, transport=transport, tronclass=FakeTc())
    link_res = grad_svc.get_graduation_document_download_link("GradCert", download_broker=broker)
    assert "UPSTREAM_SECRET_SIG" not in json.dumps(link_res, ensure_ascii=False)
    assert link_res["download_url"].startswith("https://mcp.example.com/downloads/")
    token = urlparse(link_res["download_url"]).path.rsplit("/", 1)[-1]
    prepared = broker.consume_and_prepare(token)
    assert prepared.path.read_bytes() == b"%PDF-1.4 grad cert"
    prepared.path.unlink(missing_ok=True)


def test_p1_4_privacy_plural_containers_user_profile_and_probe_sanitization(isolated_env: Path) -> None:
    scrubbed = privacy.scrub_sensitive_fields(
        {
            "students": [{"name": "張三", "fullName": "Zhang San"}],
            "sender": {"name": "李四"},
            "uploader": {"displayName": "王五"},
            "applicant": {"realName": "陳六"},
        }
    )
    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for name in ("張三", "Zhang San", "李四", "王五", "陳六"):
        assert name not in dumped

    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )
    http_cli = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={"id": 42, "name": "陳大文", "user_no": "B22091234", "email": "a@cityu.edu.mo"},
            )
        ),
    )
    prof = TronClassClient(http_cli).get_user_profile()
    prof_dump = json.dumps(prof, ensure_ascii=False)
    assert "陳大文" not in prof_dump
    assert "B22091234" not in prof_dump
    assert "a@cityu.edu.mo" not in prof_dump

    assert "陳大文" not in probe._sanitize_probe_text("學生姓名：陳大文")
    assert "{uid}" in probe._sanitize_path("/ClassSelectWeb/ClassList/StudentClassList/B22091234")


def test_p1_6_and_p1_7_clients_symlink_claude_code_conflict_and_cli_stdio_stderr(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Symlink preservation + mode preservation + claude-code client
    dotfiles_dir = tmp_path / "dotfiles"
    dotfiles_dir.mkdir()
    real_cfg = dotfiles_dir / "claude.json"
    real_cfg.write_text('{"mcpServers": {}}\n', encoding="utf-8")
    os.chmod(real_cfg, 0o644)
    link_cfg = tmp_path / ".claude.json"
    try:
        link_cfg.symlink_to(real_cfg)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")

    res = clients.connect_client("claude-code", apply=True, config_path_override=link_cfg)
    assert res["applied"] is True
    assert link_cfg.is_symlink()
    assert Path(res["backup_path"]).name.startswith("claude-code-.claude.json.")
    if sys.platform != "win32":
        assert stat.S_IMODE(real_cfg.stat().st_mode) == 0o644

    # Foreign entry conflict protection
    foreign_cfg = tmp_path / "foreign.json"
    foreign_cfg.write_text(
        json.dumps({"mcpServers": {"cityu-tronclass": {"command": "npx", "args": ["@other/pkg"]}}}),
        encoding="utf-8",
    )
    with pytest.raises(AppError) as conflict:
        clients.connect_client("cursor", apply=True, config_path_override=foreign_cfg)
    assert conflict.value.code == "client_config_conflict"

    # CLI serve startup AppError goes to stderr, NEVER polluting stdout!
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_DISABLE_TOOLS", "nonexistent_tool_xyz")
    assert cli.main(["serve"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "invalid_disabled_tool"


def test_p1_8_timetable_date_range_scope_time_merge_postback_login_and_edurp_fallback(
    isolated_env: Path,
) -> None:
    # Numerical time comparison: "9:00" vs "10:00"
    merged = merge_adjacent_sessions(
        [
            TimetableSession(
                date="2026-09-07",
                weekday=1,
                start_time="08:00",
                end_time="9:00",
                course_name="Math",
            ),
            TimetableSession(
                date="2026-09-07",
                weekday=1,
                start_time="09:05",
                end_time="10:00",
                course_name="Math",
            ),
        ],
        max_gap_minutes=15,
    )
    assert len(merged) == 1
    assert merged[0].end_time == "10:00"

    # Edurp bootstrap fallback when "畢業文件下載" tile is missing for lower-year students
    class LowerYearTc:
        def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
            if "教學評價" in keywords:
                return "https://urp.cityu.edu.mo/Edurp.web/outerLoginForStudent?other=EVAL_TOK"
            return None

    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST)],
            auth_method="browser_sso",
        )
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="ok")
        if req.url.path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(req.content.decode())["other"] == "EVAL_TOK"
            return httpx.Response(200, json={"Role": "Student"})
        if req.url.path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(200, json=[{"id": 9, "name": "教學評價", "path": "survey"}])
        if req.url.path == "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/9":
            return httpx.Response(200, json="https://urp.cityu.edu.mo/survey?other=STOK")
        if req.url.path == "/survey-management-api/api/users/verify":
            return httpx.Response(200, json={"access_token": "AT"})
        if req.url.path == "/survey-management-api/api/users/me":
            return httpx.Response(200, json={"id": "U1"})
        if req.url.path == "/survey-management-api/api/seme/type/me":
            return httpx.Response(200, json="10")
        if req.url.path == "/survey-service-api/api/v1/plans/me/canWrite":
            return httpx.Response(200, json=[])
        if req.url.path == "/survey-service-api/api/v1/plans/me":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    svc = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=LowerYearTc(),  # type: ignore[arg-type]
    )
    evals = svc.get_teaching_evaluations()
    assert evals["ok"] is True
    assert evals["pending_count"] == 0

    # _postback login detection raises needs_browser_sso
    tt_cli = UrpTimetableClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                text="<html><body><form><input type='password' name='password'/></form></body></html>",
            )
        ),
    )
    from bs4 import BeautifulSoup

    with tt_cli._session_client() as raw_client, pytest.raises(AppError) as sso_err:
        tt_cli._postback(
            raw_client,
            "https://urp.cityu.edu.mo/ClassManagement/Pages/OuterStudWeeklySchedule.aspx",
            BeautifulSoup("<form></form>", "html.parser"),
            event_target="ctl00$ddl",
        )
    assert sso_err.value.code == "needs_browser_sso"


def test_p2_mcp_contract_optional_cli_docs_semver_redirect_and_stdio_e2e(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Tool schema & annotations contract
    srv = server_mod.build_server(paths=config.resolve_paths(), vault=SessionVault(config.resolve_paths()))
    tools = asyncio.run(srv.list_tools())
    assert len(tools) == 60
    by_name = {t.name: t for t in tools}
    for stateful in (
        "get_course_file_download_link",
        "get_graduation_document_download_link",
        "preview_library_renewal",
        "preview_seminar_room_booking",
    ):
        assert by_name[stateful].annotations is not None
        assert by_name[stateful].annotations.idempotent_hint is False
        assert by_name[stateful].model_dump(by_alias=True, exclude_none=True)["annotations"]["idempotentHint"] is False

    for t in tools:
        dumped = t.model_dump(by_alias=True, exclude_none=True)
        assert "outputSchema" not in dumped
        for prop_name, prop_schema in dumped.get("inputSchema", {}).get("properties", {}).items():
            assert prop_schema.get("description"), f"Missing description on {t.name}.{prop_name}"

    # Optional [cli-docs] graceful error when python-docx is absent
    docx_file = tmp_path / "sample.docx"
    with ZipFile(docx_file, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(AppError) as missing_dep:
        materials.extract_document_text(docx_file)
    assert missing_dep.value.code == "missing_optional_dependency"
    assert "cli-docs" in missing_dep.value.hint

    # Bundled SKILL.md export
    skill_out = tmp_path / "SKILL.md"
    assert cli.main(["skill", "export", "--out", str(skill_out)]) == 0
    assert "name: cityu-tronclass" in skill_out.read_text(encoding="utf-8")

    # SemVer pre-release ordering & 3xx handling in check_latest_release
    assert diagnostics._semver_sort_key("0.8.5") > diagnostics._semver_sort_key("0.8.5-rc.1")
    rc_resp = diagnostics.check_latest_release(
        current_version="0.8.5",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"tag_name": "v0.8.5-rc.1"})
        ),
    )
    assert rc_resp["update_available"] is False

    with pytest.raises(AppError) as redir_err:
        diagnostics.check_latest_release(
            current_version="0.8.5",
            transport=httpx.MockTransport(lambda _r: httpx.Response(302)),
        )
    assert redir_err.value.code == "update_check_failed"

    # Real subprocess stdio MCP initialize + tools/call e2e handshake
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        [sys.executable, "-m", "cityu_tronclass_mcp", "serve", "--transport", "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "e2e-test", "version": "1.0"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        init_line = json.loads(proc.stdout.readline())
        assert init_line.get("id") == 1 and "result" in init_line

        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "get_capabilities", "arguments": {}},
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        call_resp: dict[str, object] | None = None
        while True:
            raw = proc.stdout.readline()
            assert raw, "Unexpected EOF before tools/call response"
            parsed = json.loads(raw)
            if parsed.get("id") == 2:
                call_resp = parsed
                break
        assert call_resp is not None
        result_obj = call_resp["result"]
        assert isinstance(result_obj, dict) and not result_obj.get("isError")
        proc.stdin.close()
        proc.stdin = None
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
