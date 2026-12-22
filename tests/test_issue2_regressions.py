"""Regression tests covering all 16 items from GitHub Issue #2 (v0.6.0)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import sys
import time
import tomllib
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from bs4 import BeautifulSoup
from icalendar import Calendar
from pydantic import ValidationError

from cityu_tronclass_mcp import (
    browser_login,
    calendar_public,
    clients,
    config,
    http_client,
    http_server,
    ics_export,
    library_public,
    materials,
    registry_public,
    server,
    setup_web,
    tronclass,
    urp_timetable,
)
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_timetable import TimetableSession, UrpWeekInfo
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    export_portable_session,
    import_portable_session,
)


def _seed_session(vault: SessionVault, *, with_urp: bool = True) -> None:
    cookies = [StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")]
    if with_urp:
        cookies.append(StoredCookie(name="ASP.NET_SessionId", value="urp", domain="urp.cityu.edu.mo"))
    vault.save(SessionRecord(cookies=cookies, auth_method="browser_sso"))


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def test_issue2_1_concurrent_materials_and_fresh_download_preservation(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_session(vault)

    mat_dir = vault.paths.materials_cache_dir
    mat_dir.mkdir(parents=True, exist_ok=True)
    fresh_dl = mat_dir / "active.download"
    fresh_dl.write_bytes(b"in-flight")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Slides",
                            "uploads": [
                                {"id": 101, "name": "doc_101.txt", "allow_download": True},
                                {"id": 102, "name": "doc_102.txt", "allow_download": True},
                                {"id": 103, "name": "doc_103.txt", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if not request.url.path.startswith("/api/uploads/"):
            return httpx.Response(404)
        uid = request.url.path.split("/")[3]
        time.sleep(0.02)
        return httpx.Response(
            200,
            content=f"content-{uid}".encode(),
            headers={"Content-Disposition": f'filename="doc_{uid}.txt"'},
        )

    transport = httpx.MockTransport(handler)
    client = http_client.TronClassHttpClient(vault, rpm=6000, transport=transport)

    def read_one(arg: tuple[int, bool]) -> str:
        uid, force_refresh = arg
        res = materials.download_and_read_upload(
            vault,
            uid,
            course_id=50,
            refresh=force_refresh,
            http_client=client,
        )
        return res["text"]

    jobs = [(101, True), (101, True), (102, True), (103, True), (101, False), (102, False)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(read_one, jobs))

    assert results[0] == "content-101"
    assert results[2] == "content-102"
    assert results[3] == "content-103"
    assert fresh_dl.exists()  # Fresh (<10m) in-flight .download must NOT be deleted
    assert not list(mat_dir.glob(".upload_*_*.download"))


def test_issue2_2_and_15_portable_session_env_key_and_urp_status(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = SessionVault(config.resolve_paths())
    # Only TronClass cookie -> urp_session must be False with helpful warning
    _seed_session(vault, with_urp=False)
    st = vault.status()
    assert st["logged_in"] is True
    assert st["urp_session"] is False
    assert "urp.cityu.edu.mo" in st["urp_warning"]

    bundle = export_portable_session(vault, "strong-passphrase-123")
    with pytest.raises(AppError) as bad_pw:
        import_portable_session(bundle, "wrong-pass")
    assert bad_pw.value.code == "invalid_passphrase"

    imported = import_portable_session(bundle, "strong-passphrase-123")
    assert len(imported.cookies) == 1
    assert imported.cookies[0].name == "session"

    # Env key backend
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_VAULT_KEY", "container-secret-passkey")
    env_vault = SessionVault(config.resolve_paths())
    _seed_session(env_vault, with_urp=True)
    env_st = env_vault.status()
    assert env_st["key_backend"] == "env_key"
    assert env_st["urp_session"] is True
    assert env_st["urp_warning"] == ""

    # get_capabilities adds urp_note when logged in without URP
    srv = server.build_server(paths=config.resolve_paths(), vault=vault)
    caps = _tool_payload(asyncio.run(srv.call_tool("get_capabilities", {})))
    assert "urp_note" not in caps  # because CITYU_TRONCLASS_MCP_VAULT_KEY was used to save with_urp=True above

    _seed_session(env_vault, with_urp=False)
    caps_no_urp = _tool_payload(asyncio.run(srv.call_tool("get_capabilities", {})))
    assert "urp_note" in caps_no_urp


def test_issue2_3_timetable_default_current_week_and_semester_pagination(isolated_env: Path) -> None:
    weeks = [
        UrpWeekInfo(week_number=1, week_label="第1周", start_date="2026-09-07", event_target="w1"),
        UrpWeekInfo(week_number=2, week_label="第2周", start_date="2026-09-14", event_target="w2"),
    ]
    assert urp_timetable.detect_current_week_number(weeks, today=date(2026, 9, 16)) == 2
    assert urp_timetable.detect_current_week_number(weeks, today=date(2026, 8, 20)) == 1
    assert urp_timetable.detect_current_week_number(weeks, today=date(2026, 12, 30)) == 2

    vault = SessionVault(config.resolve_paths())
    _seed_session(vault)
    html_w1 = """
    <html><body><form action="./OuterStudWeeklySchedule.aspx">
      <select id="ContentPlaceHolder1_ddlOpenSemeYear"><option value="2026" selected>2026</option></select>
      <select id="ContentPlaceHolder1_ddlOpenSemeSter"><option value="10:10" selected>第一學期</option></select>
      <table id="ContentPlaceHolder1_gvWeeks">
        <tr><td><a href="javascript:__doPostBack('w1','')">第1周 7/9/2026</a></td></tr>
        <tr><td><a href="javascript:__doPostBack('w2','')">第2周 14/9/2026</a></td></tr>
      </table>
      <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
        <tr><th></th><th>7/9/2026<br/>星期一</th></tr>
        <tr><td>09:00 - 10:15</td><td class="Used"><div><span>CourseA<br/>Prof<br/>G101</span></div></td></tr>
      </table>
    </form></body></html>
    """
    html_w2 = html_w1.replace("7/9/2026", "14/9/2026").replace("CourseA", "CourseB")
    post_count = 0

    def urp_handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.url.host == "tronclass.cityu.edu.mo" and request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'UID1')")
        if request.url.port == 8082:
            return httpx.Response(
                200,
                json={"groups": [{"apps": [{"name": "課表", "url": "https://urp.cityu.edu.mo/sched"}]}]},
            )
        if request.method == "POST":
            post_count += 1
            return httpx.Response(200, text=html_w2)
        return httpx.Response(200, text=html_w1)

    client = urp_timetable.UrpTimetableClient(vault, rpm=6000, transport=httpx.MockTransport(urp_handler))
    res_week = client.fetch_semester_timetable(week_number=1, scope="week")
    assert res_week["weeks_scanned"] == 1
    assert post_count == 0

    res_paged = client.fetch_semester_timetable(scope="semester", sessions_offset=1, sessions_limit=1)
    assert res_paged["weeks_scanned"] == 2
    assert res_paged["session_count"] == 2
    assert res_paged["returned_sessions"] == 1
    assert res_paged["sessions"][0]["course_name"] == "CourseB"

    post_count = 0
    res_range = client.fetch_semester_timetable(
        scope="semester",
        start_date="2026-09-14",
        end_date="2026-09-20",
    )
    assert res_range["weeks_scanned"] == 1
    assert res_range["sessions"][0]["course_name"] == "CourseB"
    assert post_count == 1

    with pytest.raises(AppError) as bad_range:
        client.fetch_semester_timetable(
            scope="semester",
            start_date="2026-09-20",
            end_date="2026-09-14",
        )
    assert bad_range.value.code == "invalid_date_range"


def test_issue2_4_allow_download_compliance(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_session(vault)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Slides",
                            "type": "material",
                            "uploads": [
                                {"id": 201, "name": "forbidden.pdf", "allow_download": False},
                                {"id": 202, "name": "open.txt", "allow_download": True},
                                {"id": 203, "name": "unset.txt", "allow_download": None},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/courses/51/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 2,
                            "title": "Other course",
                            "uploads": [{"id": 999, "name": "other.txt", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path.startswith("/api/uploads/"):
            return httpx.Response(200, content=b"ok text", headers={"Content-Disposition": 'filename="open.txt"'})
        return httpx.Response(404)

    http_cli = http_client.TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    tc = tronclass.TronClassClient(http_cli)

    with pytest.raises(AppError) as denied:
        materials.download_and_read_upload(vault, 201, course_id=50, http_client=http_cli, tronclass=tc)
    assert denied.value.code == "download_not_allowed"

    with pytest.raises(AppError) as missing_course:
        materials.download_and_read_upload(vault, 201, course_id=0, http_client=http_cli, tronclass=tc)
    assert missing_course.value.code == "course_id_required"

    with pytest.raises(AppError) as wrong_course:
        materials.download_and_read_upload(vault, 201, course_id=51, http_client=http_cli, tronclass=tc)
    assert wrong_course.value.code == "upload_not_found_in_course"

    ok1 = materials.download_and_read_upload(vault, 202, course_id=50, http_client=http_cli, tronclass=tc)
    assert ok1["text"] == "ok text"
    ok2 = materials.download_and_read_upload(vault, 203, course_id=50, http_client=http_cli, tronclass=tc)
    assert ok2["text"] == "ok text"


def test_issue2_5_and_6_cdp_tab_guard_and_setup_web_headers(isolated_env: Path) -> None:
    assert browser_login._is_allowed_cdp_tab_url("about:blank") is True
    assert browser_login._is_allowed_cdp_tab_url("https://tronclass.cityu.edu.mo/user/index") is True
    assert browser_login._is_allowed_cdp_tab_url("https://evil.example.com/steal") is False

    html = setup_web._render_page(csrf_token="c", status={"logged_in": False}, csp_nonce="n123")
    assert '<script nonce="n123">' in html
    assert "onclick=" not in html
    assert "onsubmit=" not in html
    assert 'id="cookie-form" method="post" action="/api/import-cookie"' in html
    assert 'id="password-form" method="post" action="/api/login"' in html


def test_issue2_7_and_8_tronclass_html_strip_and_exact_pii_rules(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_session(vault)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/org-bulletin/bulletins":
            return httpx.Response(
                200,
                json={
                    "bulletins": [
                        {
                            "id": 1,
                            "title": "Notice",
                            "content": "<p style='color:red'>Important <b>Exam</b> Info</p>",
                            "author": {"id": 9, "name": "Student Alice", "user_no": "S999"},
                            "instructors": [{"id": 2, "name": "Prof. Lee"}],
                            "token_count": 42,
                            "access_token": "secret-tok",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    tc = tronclass.TronClassClient(http_client.TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler)))
    res = tc.list_announcements(course_id=0)
    assert res["trust"] == "external"
    item = res["bulletins"][0]
    assert item["content"] == "Important Exam Info"
    assert item["author"]["name"] == "<redacted>"
    assert item["author"]["user_no"] == "<redacted>"
    assert item["instructors"][0]["name"] == "Prof. Lee"
    assert item["token_count"] == 42
    assert item["access_token"] == "<redacted>"


def test_issue2_9_non_loopback_requires_tls_or_explicit_plaintext_opt_in(
    isolated_env: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    srv = server.build_server(paths=config.resolve_paths(), vault=SessionVault(config.resolve_paths()))
    with pytest.raises(AppError) as tls_exc:
        http_server.build_authenticated_http_app(
            srv,
            host="0.0.0.0",
            allow_remote=True,
            auth_token="remote-secret-token-1234",
            has_tls=False,
            trust_proxy=False,
        )
    assert tls_exc.value.code == "tls_required"

    http_server.build_authenticated_http_app(
        srv,
        host="0.0.0.0",
        allow_remote=True,
        auth_token="remote-secret-token-1234",
        has_tls=False,
        trust_proxy=False,
        allow_insecure_http=True,
        allowed_hosts=["mcp.example.com"],
    )
    assert "WARNING" in capsys.readouterr().err

    http_server.build_authenticated_http_app(
        srv,
        host="0.0.0.0",
        allow_remote=True,
        auth_token="remote-secret-token-1234",
        has_tls=False,
        trust_proxy=True,
        allowed_hosts=["mcp.example.com"],
    )
    assert capsys.readouterr().err == ""

    http_server.build_authenticated_http_app(
        srv,
        host="0.0.0.0",
        allow_remote=True,
        auth_token="remote-secret-token-1234",
        has_tls=True,
        allowed_hosts=["mcp.example.com"],
    )
    assert capsys.readouterr().err == ""


def test_issue2_10_and_11_ssl_cache_vault_mtime_cache_and_single_acl(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx1 = config.build_ssl_context()
    ctx2 = config.build_ssl_context()
    assert ctx1 is ctx2

    vault = SessionVault(config.resolve_paths())
    _seed_session(vault)
    r1 = vault.load()
    r2 = vault.load()
    assert r1 is r2  # Hit in-memory (mtime_ns, size) cache

    if sys.platform == "win32":
        icacls_calls: list[list[str]] = []
        from cityu_tronclass_mcp import vault as vault_mod

        vault_mod._ACL_APPLIED_DIRS.clear()
        monkeypatch.setattr(
            vault_mod.subprocess,
            "run",
            lambda cmd, **_kw: (icacls_calls.append(cmd), type("R", (), {"returncode": 0})())[1],
        )
        _seed_session(vault)
        _seed_session(vault)
        _seed_session(vault)
        assert len(icacls_calls) == 1  # Directory ACL applied only once, never 3x per save


def test_issue2_12_and_13_login_redirect_and_retry_and_public_ratelimit() -> None:
    assert http_client.is_login_redirect_url("https://tcmedia.cityu.edu.mo/files/login_system_design.pdf") is False
    assert http_client.is_login_redirect_url("https://tronclass.cityu.edu.mo/api/docs?from=login") is False
    assert http_client.is_login_redirect_url("https://tronclass.cityu.edu.mo/login?next=/user/index") is True
    assert http_client.is_login_redirect_url("https://tcidentity.cityu.edu.mo/auth/realms/cityu") is True

    attempts = 0
    slept: list[float] = []

    def retry_handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0.25"})
        if attempts == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"info": {"total": 0}, "docs": []})

    with httpx.Client(transport=httpx.MockTransport(retry_handler)) as cli:
        resp = http_client.request_get_with_retry(
            cli,
            "https://cityumo.primo.exlibrisgroup.com/primaws/rest/pub/pnxs",
            sleeper=slept.append,
        )
    assert resp.status_code == 200
    assert attempts == 3
    assert slept[0] == 0.25

    # Public modules wire cleanly to retry+limiter mocks
    lib_calls = 0

    def lib_retry(request: httpx.Request) -> httpx.Response:
        nonlocal lib_calls
        lib_calls += 1
        if lib_calls == 1:
            return httpx.Response(502)
        if request.url.host == "cityumo.primo.exlibrisgroup.com":
            return httpx.Response(200, json={"info": {"total": 0}, "docs": []})
        return httpx.Response(200, text="<html><body><a href='https://cityu.edu.mo/2026-2027.pdf'>2026-2027校曆</a></body></html>")

    http_client.reset_shared_rate_limiters()
    res_lib = library_public.search_library_catalog("python", transport=httpx.MockTransport(lib_retry))
    assert res_lib["ok"] is True
    assert lib_calls == 2

    reg_ok = registry_public.list_registry_forms(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, text="<a href='/f.pdf'>Form</a>"))
    )
    assert reg_ok["count"] == 1
    cal_ok = calendar_public.fetch_calendar_index(transport=httpx.MockTransport(lib_retry))
    assert cal_ok["ok"] is True


def test_issue2_14_ics_2400_corrupt_skip_and_week_bounds() -> None:
    s_ok = TimetableSession(date="2026-09-21", weekday=1, start_time="22:00", end_time="24:00", course_name="Late")
    s_bad = TimetableSession(date="2026-09-22", weekday=2, start_time="bad", end_time="10:00", course_name="Bad")
    ics_txt, summary = ics_export.build_sessions_ics([s_ok, s_bad], reminder_minutes=0)
    assert summary["events_created"] == 1
    assert summary["skipped_invalid_time_count"] == 1
    ev = [c for c in Calendar.from_ical(ics_txt).walk() if c.name == "VEVENT"][0]
    assert ev.get("DTEND").dt.day == 22
    assert ev.get("DTEND").dt.hour == 0

    with pytest.raises(ValidationError):
        ics_export.CourseMeeting(
            course_name="TooFar",
            weekday=1,
            start_time="09:00",
            end_time="10:00",
            weeks=[999999],
        )


def test_issue2_16_connect_preserves_custom_fields_and_timestamped_backups(tmp_path: Path) -> None:
    cfg = tmp_path / "mcp.json"
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cityu-tronclass": {
                        "command": "old",
                        "args": ["serve"],
                        "env": {"CITYU_TRONCLASS_MCP_EXPORT_DIR": "D:/Exports"},
                        "disabled": False,
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    r1 = clients.connect_client("cursor", apply=True, config_path_override=cfg)
    r2 = clients.connect_client("cursor", apply=True, config_path_override=cfg)
    assert r1["backup_path"] != r2["backup_path"]
    assert Path(r1["backup_path"]).exists()
    assert Path(r2["backup_path"]).exists()
    updated = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["cityu-tronclass"]
    assert updated["env"] == {"CITYU_TRONCLASS_MCP_EXPORT_DIR": "D:/Exports"}
    assert updated["disabled"] is False

    toml_cfg = tmp_path / "config.toml"
    toml_cfg.write_text(
        '[mcp_servers.cityu-tronclass]\ncommand = "old"\nargs = ["serve"]\nstartup_timeout_sec = 30\n',
        encoding="utf-8",
    )
    clients.connect_client("codex", apply=True, config_path_override=toml_cfg)
    parsed = tomllib.loads(toml_cfg.read_text(encoding="utf-8"))
    assert parsed["mcp_servers"]["cityu-tronclass"]["startup_timeout_sec"] == 30
    assert isinstance(BeautifulSoup("<p>x</p>", "html.parser"), BeautifulSoup)
    assert isinstance(BytesIO(b""), BytesIO)
