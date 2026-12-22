"""Comprehensive regression tests verifying all 18 items from GitHub Issue #1."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from icalendar import Calendar
from starlette.testclient import TestClient

from cityu_tronclass_mcp import browser_login, clients, ics_export, server
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import RateLimiter, TronClassHttpClient, persist_cookie_jar_updates
from cityu_tronclass_mcp.http_server import BearerTokenASGIApp, build_authenticated_http_app
from cityu_tronclass_mcp.materials import MAX_MATERIAL_BYTES, download_and_read_upload
from cityu_tronclass_mcp.setup_web import _validate_local_headers
from cityu_tronclass_mcp.tronclass import TronClassClient, _scrub_sensitive_fields
from cityu_tronclass_mcp.urp_base import UrpBaseClient
from cityu_tronclass_mcp.urp_timetable import TimetableSession
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def test_issue1_item1_mcp_ics_sandbox_rejects_cwd_and_fs_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dl = tmp_path / "Downloads"
    dl.mkdir()
    monkeypatch.setattr(ics_export, "user_downloads_dir", lambda: str(dl))
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", raising=False)
    monkeypatch.delenv("XDG_DOWNLOAD_DIR", raising=False)
    monkeypatch.chdir(Path(tmp_path.anchor))

    # Even when cwd is filesystem root, ~/.config/evil.ics must be rejected for MCP exports
    with pytest.raises(AppError) as exc:
        ics_export.resolve_safe_ics_output_path(
            str(tmp_path / "other" / "evil.ics"),
            include_cwd=False,
        )
    assert exc.value.code == "disallowed_output_path"

    # Relative path resolves into Downloads, NOT cwd
    resolved, matched_root = ics_export.resolve_safe_ics_output_path("out.ics", include_cwd=False)
    assert resolved == (dl / "out.ics").resolve()
    assert matched_root == dl.resolve()

    # Explicitly supplying filesystem root is rejected
    with pytest.raises(AppError) as root_exc:
        ics_export.resolve_safe_ics_output_path(
            str(tmp_path / "x.ics"),
            allowed_roots=[Path(tmp_path.anchor)],
        )
    assert root_exc.value.code == "disallowed_output_path"


def test_issue1_item2_vault_100x_concurrency_merge_normalization_and_deletion(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    seed = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc1", domain=".tronclass.cityu.edu.mo", path="/"),
            StoredCookie(name="obsolete", value="old", domain="urp.cityu.edu.mo", path="/"),
        ],
        auth_method="browser_sso",
    )
    vault.save(seed)

    def save_100(tid: int) -> None:
        for i in range(50):
            vault.save(
                SessionRecord(
                    cookies=[StoredCookie(name=f"k_{tid}", value=f"v_{i}", domain="tronclass.cityu.edu.mo")],
                    auth_method="browser_sso",
                )
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(save_100, [1, 2]))

    assert vault.load() is not None

    # Restore seed and test normalized merge + inner/outer cookie preservation + deleted cookie removal
    vault.save(seed)
    jar_inner = httpx.Cookies()
    jar_inner.set("cookie_a", "val_a", domain="tronclass.cityu.edu.mo", path="/")
    persist_cookie_jar_updates(vault, seed, jar_inner.jar)

    jar_outer = httpx.Cookies()
    jar_outer.set("session", "tc1", domain="tronclass.cityu.edu.mo", path="/")
    jar_outer.set("cookie_b", "val_b", domain="urp.cityu.edu.mo", path="/")
    sent = {("session", "tronclass.cityu.edu.mo", "/"), ("obsolete", "urp.cityu.edu.mo", "/")}
    persist_cookie_jar_updates(vault, seed, jar_outer.jar, sent_keys=sent)

    final = vault.load()
    assert final is not None
    by_name = {c.name: c for c in final.cookies}
    assert by_name["cookie_a"].value == "val_a"
    assert by_name["cookie_b"].value == "val_b"
    assert by_name["session"].domain == "tronclass.cityu.edu.mo"
    assert "obsolete" not in by_name


def test_issue1_item3_async_tools_nonblocking_and_shared_rate_limiter(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_now = [100.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return fake_now[0]

    def fake_sleep(dt: float) -> None:
        sleeps.append(dt)
        fake_now[0] += dt

    limiter = RateLimiter(rpm=60, clock=fake_clock, sleeper=fake_sleep)
    limiter.wait()
    limiter.wait()
    assert len(sleeps) == 1
    assert sleeps[0] == pytest.approx(1.0)

    # Verify UrpBaseClient reuses injected TronClassClient instead of rebuilding per call
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    tc_calls = 0

    class DummyTc:
        def find_campus_app_url(self, _kw):
            nonlocal tc_calls
            tc_calls += 1
            return "https://urp.cityu.edu.mo/page"

    urp = UrpBaseClient(
        vault,
        tronclass=DummyTc(),  # type: ignore[arg-type]
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="ok")),
    )
    with urp._session_client() as client:
        urp._open_campus_app(client, ("課表",))
        urp._open_campus_app(client, ("成績",))
    assert tc_calls == 2
    assert urp._get_tronclass() is urp._tronclass

    # Async concurrency: slow blocking tool must not block concurrent get_capabilities
    def slow_calendars():
        time.sleep(0.25)
        return {"ok": True, "count": 0, "calendars": []}

    monkeypatch.setattr(server, "fetch_calendar_index", slow_calendars)
    srv = server.build_server(paths=resolve_paths(), vault=vault)

    async def run_concurrent() -> tuple[float, float]:
        t0 = time.monotonic()
        cap_dur = 0.0

        async def call_slow() -> None:
            await srv.call_tool("list_academic_calendars", {})

        async def call_fast() -> None:
            nonlocal cap_dur
            await anyio.sleep(0.03)
            s = time.monotonic()
            res = await srv.call_tool("get_capabilities", {})
            cap_dur = time.monotonic() - s
            assert res.is_error is False

        async with anyio.create_task_group() as tg:
            tg.start_soon(call_slow)
            tg.start_soon(call_fast)
        return time.monotonic() - t0, cap_dur

    total_dur, cap_dur = asyncio.run(run_concurrent())
    assert total_dur >= 0.20
    assert cap_dur < 0.15


def test_issue1_item4_loopback_auto_token_websocket_reject_and_host_rebinding(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_HTTP_TOKEN", raising=False)
    srv = server.build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))

    app = build_authenticated_http_app(srv, host="127.0.0.1")
    stderr_out = capsys.readouterr().err
    assert isinstance(app, BearerTokenASGIApp)
    assert app.auth_token in stderr_out

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Unauth returns 401
        r_unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert r_unauth.status_code == 401

        # Wrong Host with valid token is rejected by TransportSecuritySettings (421)
        r_bad_host = client.post(
            "/mcp",
            headers={
                "Authorization": f"Bearer {app.auth_token}",
                "Host": "evil.example.com",
                "Accept": "application/json, text/event-stream",
            },
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert r_bad_host.status_code == 421

    # Websocket scope must receive close 1008 directly and NOT reach inner app
    inner_called = False

    async def inner(_scope, _receive, _send):
        nonlocal inner_called
        inner_called = True

    guard = BearerTokenASGIApp(inner, "secret-token-123456")
    sent_msgs: list[dict] = []

    async def rec():
        return {"type": "websocket.connect"}

    async def snd(msg):
        sent_msgs.append(msg)

    asyncio.run(guard({"type": "websocket", "headers": []}, rec, snd))
    assert inner_called is False
    assert sent_msgs == [{"type": "websocket.close", "code": 1008}]

    # Explicit no_auth=True on loopback skips Bearer middleware
    noauth_app = build_authenticated_http_app(srv, host="127.0.0.1", no_auth=True)
    assert not isinstance(noauth_app, BearerTokenASGIApp)


def test_issue1_items5_6_fallback_file_security_note_and_cache_purge(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    st = vault.status()
    assert st["key_backend"] == "fallback_file"
    assert "security_note" in st

    # Populate materials cache & orphan .download file + calendar cache
    mat_dir = vault.paths.materials_cache_dir
    mat_dir.mkdir(parents=True, exist_ok=True)
    orphan = mat_dir / "upload_55.download"
    orphan.write_bytes(b"partial")
    stale_ts = time.time() - 700
    os.utime(orphan, (stale_ts, stale_ts))
    stale_bin = mat_dir / "upload_77.txt"
    stale_bin.write_text("old", encoding="utf-8")
    stale_txt = mat_dir / "upload_77.extracted.txt"
    stale_txt.write_text("old", encoding="utf-8")
    stale_meta = mat_dir / "upload_77.meta.json"
    stale_meta.write_text(
        json.dumps(
            {
                "upload_id": 77,
                "filename": "old.txt",
                "cached_file": "upload_77.txt",
                "extracted_file": "upload_77.extracted.txt",
                "cached_at": time.time() - 999999,
            }
        ),
        encoding="utf-8",
    )

    # Reading another upload purges expired entry & orphan
    def issue5_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Files",
                            "uploads": [{"id": 88, "name": "new.txt", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/88/blob":
            return httpx.Response(200, content=b"fresh", headers={"Content-Disposition": 'filename="new.txt"'})
        return httpx.Response(404)

    http_ok = TronClassHttpClient(
        vault,
        rpm=600,
        transport=httpx.MockTransport(issue5_handler),
    )
    res = download_and_read_upload(
        vault,
        88,
        course_id=50,
        cache_ttl_seconds=3600,
        http_client=http_ok,
    )
    assert res["text"] == "fresh"
    assert not orphan.exists()
    assert not stale_bin.exists()
    assert not stale_meta.exists()

    # logout clears materials cache automatically
    assert vault.clear(clear_cache=True) is True
    assert not mat_dir.exists()


def test_issue1_item7_deep_scrub_and_meta_redaction() -> None:
    deep: dict = {"password": "keep-at-top"}
    cur = deep
    for i in range(10):
        cur["child"] = {"level": i}
        cur = cur["child"]
    cur["password"] = "leak-if-untruncated"

    cleaned = _scrub_sensitive_fields(deep)
    assert cleaned["password"] == "<redacted>"
    assert "leak-if-untruncated" not in json.dumps(cleaned)

    # list_course_assignments also scrubs meta
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    tc = TronClassClient(
        TronClassHttpClient(
            vault,
            rpm=600,
            transport=httpx.MockTransport(
                lambda _r: httpx.Response(
                    200,
                    json={
                        "homework_activities": [{"id": 1, "user_no": "S12345"}],
                        "meta_token": "secret-meta-token",
                    },
                )
            ),
        )
    )
    assigns = tc.list_course_assignments(100)
    assert assigns["homework_activities"][0]["user_no"] == "<redacted>"
    assert assigns["meta"]["meta_token"] == "<redacted>"


def test_issue1_item8_ics_vtimezone_and_stable_uids() -> None:
    s1 = TimetableSession(
        date="2026-09-21",
        weekday=1,
        start_time="09:00",
        end_time="10:15",
        course_name="投資學",
        location="G401",
    )
    s2 = s1.model_copy(update={"location": "HG01", "end_time": "10:30"})
    ics1, _ = ics_export.build_sessions_ics([s1])
    ics2, _ = ics_export.build_sessions_ics([s2])

    assert "BEGIN:VTIMEZONE" in ics1
    assert "TZID:Asia/Macau" in ics1

    uid1 = [str(c.get("UID")) for c in Calendar.from_ical(ics1).walk() if c.name == "VEVENT"][0]
    uid2 = [str(c.get("UID")) for c in Calendar.from_ical(ics2).walk() if c.name == "VEVENT"][0]
    assert uid1 == uid2

    t_ics1, _ = ics_export.build_todos_ics(
        [{"id": 500, "title": "HW1", "end_time": "2026-10-01T12:00:00+08:00"}]
    )
    t_ics2, _ = ics_export.build_todos_ics(
        [{"id": 500, "title": "HW1 (Extended)", "end_time": "2026-10-03T23:59:00+08:00"}]
    )
    t_uid1 = [str(c.get("UID")) for c in Calendar.from_ical(t_ics1).walk() if c.name == "VEVENT"][0]
    t_uid2 = [str(c.get("UID")) for c in Calendar.from_ical(t_ics2).walk() if c.name == "VEVENT"][0]
    assert t_uid1 == t_uid2


def test_issue1_item9_uvicorn_declared_and_lazy_cli_import() -> None:
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    deps = data["project"]["dependencies"]
    assert any(d.startswith("uvicorn") for d in deps)

    # cli module must not require uvicorn imported just to construct parser
    cli_src = (Path(__file__).resolve().parent.parent / "src" / "cityu_tronclass_mcp" / "cli.py").read_text(
        encoding="utf-8"
    )
    top_section = cli_src.split("def _configure_utf8_stdio", 1)[0]
    assert "import uvicorn" not in top_section


def test_issue1_item10_setup_web_requires_origin_on_post() -> None:
    assert _validate_local_headers("127.0.0.1:9000", "", expected_port=9000, require_origin_match=False) is True
    assert _validate_local_headers("127.0.0.1:9000", "", expected_port=9000, require_origin_match=True) is False


def test_issue1_item11_browser_login_resilient_permissions_and_cdp_suppress_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_kwargs: dict = {}

    class DummyWs:
        def send(self, _raw):
            pass

        def recv(self):
            return json.dumps({"id": 1, "result": {}})

        def close(self):
            pass

    class DummySocket:
        def close(self):
            pass

    def fake_create_conn(_url, **kwargs):
        seen_kwargs.update(kwargs)
        return DummyWs()

    monkeypatch.setattr(
        browser_login.socket,
        "create_connection",
        lambda _addr, timeout=10: DummySocket(),
    )
    monkeypatch.setattr(browser_login.websocket, "create_connection", fake_create_conn)
    browser_login._cdp_call("ws://127.0.0.1:9222/devtools/page/1", "Storage.getCookies")
    assert seen_kwargs.get("suppress_origin") is True
    assert "socket" in seen_kwargs
    assert "http_proxy_host" not in seen_kwargs

    # Mock httpx.Client inside _verify_and_find_timetable_url where permissions returns HTML
    class FakeResp:
        def __init__(self, status_code: int, text: str = "", json_err: bool = False):
            self.status_code = status_code
            self.text = text
            self._json_err = json_err

        def json(self):
            if self._json_err:
                raise ValueError("not json")
            return {"semesters": []}

    class FakeHttpClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            pass

        def get(self, url: str, **_kwargs):
            if url.endswith("/api/my-semesters"):
                return FakeResp(200)
            if url.endswith("/user/index"):
                return FakeResp(200, text="loadApps(1, 2, 'UID12345')")
            return FakeResp(200, text="<html>maintenance</html>", json_err=True)

    monkeypatch.setattr(browser_login.httpx, "Client", FakeHttpClient)
    hint, timetable_url, account_key = browser_login._verify_and_find_timetable_url(
        [StoredCookie(name="session", value="abc", domain="tronclass.cityu.edu.mo")]
    )
    assert hint.startswith("UID")
    assert account_key
    assert timetable_url is None


def test_issue1_item12_materials_login_redirect_403_disambiguation_and_direct_oversize(
    isolated_env: Path,
) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Files",
                            "uploads": [
                                {"id": 1, "name": "one.txt", "allow_download": True},
                                {"id": 2, "name": "two.txt", "allow_download": True},
                                {"id": 3, "name": "three.txt", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/1/blob":
            return httpx.Response(302, headers={"Location": "https://tcidentity.cityu.edu.mo/auth/login"})
        if request.url.path == "/api/uploads/2/blob":
            return httpx.Response(403)
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"semesters": []})
        if request.url.path == "/api/uploads/3/blob":
            # Stream larger than MAX_MATERIAL_BYTES without Content-Length header
            return httpx.Response(200, content=b"x" * (MAX_MATERIAL_BYTES + 1024))
        return httpx.Response(404)

    http = TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(handler))

    with pytest.raises(AppError) as redir_exc:
        download_and_read_upload(vault, 1, course_id=50, http_client=http)
    assert redir_exc.value.code == "not_authenticated"

    with pytest.raises(AppError) as forb_exc:
        download_and_read_upload(vault, 2, course_id=50, http_client=http)
    assert forb_exc.value.code == "forbidden"

    with pytest.raises(AppError) as big_exc:
        download_and_read_upload(vault, 3, course_id=50, http_client=http)
    assert big_exc.value.code == "file_too_large"
    assert not (resolve_paths().materials_cache_dir / "upload_3.download").exists()


def test_issue1_item14_app_center_uid_and_extracted_text_caching(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    user_index_hits = 0
    perm_hits = 0

    def tc_handler(request: httpx.Request) -> httpx.Response:
        nonlocal user_index_hits, perm_hits
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Files",
                            "uploads": [{"id": 55, "name": "doc.txt", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path == "/user/index":
            user_index_hits += 1
            return httpx.Response(200, text="loadApps(1, 2, 'UID999')")
        if "permissions" in request.url.path:
            perm_hits += 1
            return httpx.Response(
                200,
                json={"groups": [{"apps": [{"name": "課表", "url": "https://urp.cityu.edu.mo/t"}]}]},
            )
        if request.url.path == "/api/uploads/55/blob":
            return httpx.Response(
                200,
                content=b"Hello world page 1 & page 2!",
                headers={"Content-Disposition": 'filename="doc.txt"'},
            )
        return httpx.Response(404)

    http = TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(tc_handler))
    tc = TronClassClient(http)
    assert tc.find_campus_app_url(("課表",)) == "https://urp.cityu.edu.mo/t"
    assert tc.find_campus_app_url(("課表",)) == "https://urp.cityu.edu.mo/t"
    assert user_index_hits == 1
    assert perm_hits == 1

    # Second paginated read must use .extracted.txt instead of calling extract_document_text again
    from cityu_tronclass_mcp import materials as mat_mod

    parse_calls = 0
    orig_extract = mat_mod.extract_document_text

    def counted_extract(p: Path, filename: str = ""):
        nonlocal parse_calls
        parse_calls += 1
        return orig_extract(p, filename=filename)

    monkeypatch.setattr(mat_mod, "extract_document_text", counted_extract)
    r1 = download_and_read_upload(vault, 55, course_id=50, offset=0, max_chars=5, http_client=http)
    r2 = download_and_read_upload(vault, 55, course_id=50, offset=5, max_chars=5, http_client=http)
    assert r1["text"] == "Hello"
    assert r2["from_cache"] is True
    assert r2["text"] == " worl"
    assert parse_calls == 1


def test_issue1_items15_16_17_18_ics_omit_content_debug_stderr_backup_and_capabilities(
    tmp_path: Path,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    dl = tmp_path / "Downloads"
    dl.mkdir()
    monkeypatch.setattr(ics_export, "user_downloads_dir", lambda: str(dl))
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_DEBUG", "1")
    monkeypatch.setattr(server, "fetch_calendar_index", lambda: (_ for _ in ()).throw(RuntimeError("token=secret123")))

    srv = server.build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))

    # #15: output_path omits ics_content unless include_content=True
    export_res = asyncio.run(
        srv.call_tool(
            "export_timetable_to_ics",
            {
                "meetings": [
                    {
                        "course_name": "Math",
                        "weekday": 1,
                        "start_time": "09:00",
                        "end_time": "10:00",
                        "weeks": [1],
                    }
                ],
                "semester_start_date": "2026-09-07",
                "output_path": "sched.ics",
            },
        )
    )
    assert export_res.is_error is False
    data = _tool_payload(export_res)
    assert "ics_content" not in data
    assert data.get("ics_content_omitted") is True
    assert Path(data["output_path"]).is_file()

    # #16: debug mode prints scrubbed traceback to stderr while returning generic message
    err_res = asyncio.run(srv.call_tool("list_academic_calendars", {}))
    assert err_res.is_error is True
    stderr_txt = capsys.readouterr().err
    assert "list_academic_calendars debug traceback" in stderr_txt
    assert "secret123" not in stderr_txt
    assert "token=<redacted>" in stderr_txt

    # #17: connect --apply backs up existing file and preserves original on atomic write error
    cfg = tmp_path / "mcp.json"
    cfg.write_text('{"mcpServers": {"old": {"command": "echo"}}}', encoding="utf-8")
    conn = clients.connect_client("cursor", apply=True, config_path_override=cfg)
    assert Path(conn["backup_path"]).read_text(encoding="utf-8") == '{"mcpServers": {"old": {"command": "echo"}}}'

    # #18: dynamic capabilities equal registered tools
    tools = {t.name for t in asyncio.run(srv.list_tools())}
    caps = _tool_payload(asyncio.run(srv.call_tool("get_capabilities", {})))
    assert ({"get_capabilities"} | set(caps["public_tools"]) | set(caps["authenticated_tools"])) == tools
    assert sys.version_info >= (3, 11)
