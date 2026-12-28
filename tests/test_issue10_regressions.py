"""Regression tests for the Issue #10 audit (v0.8.5 hardening)."""

from __future__ import annotations

import asyncio
import json
import os
import struct
import time
import tomllib
from pathlib import Path
from typing import Any

import httpx
import pytest
from icalendar import Calendar
from starlette.applications import Starlette
from starlette.testclient import TestClient

from cityu_tronclass_mcp import cli, clients, ics_export, materials, privacy, probe
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.config import PRIMO_HOST, resolve_paths
from cityu_tronclass_mcp.confirmation import ConfirmationStore
from cityu_tronclass_mcp.download_links import DownloadLinkBroker, attach_asgi_download_route
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    persist_cookie_jar_updates,
)
from cityu_tronclass_mcp.http_server import BearerTokenASGIApp
from cityu_tronclass_mcp.library_account import LibraryAccountClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_academic import (
    parse_survey_plans,
    parse_thesis_search_result_html,
)
from cityu_tronclass_mcp.urp_rooms import (
    normalize_room_identifier,
    parse_single_day_room_timetable,
    split_room_identity,
)
from cityu_tronclass_mcp.urp_timetable import TimetableSession
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie, _cross_process_lock

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def _seed_vault(vault: SessionVault, *, expires: int | None = None) -> None:
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="session",
                    value="tc",
                    domain="tronclass.cityu.edu.mo",
                    expires=expires,
                ),
                StoredCookie(name="JSESSIONID", value="old", domain=PRIMO_HOST),
            ],
            auth_method="browser_sso",
            account_hint="B22****34",
        )
    )


def test_cli_without_subcommand_does_not_crash_and_defaults_to_stdio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transports: list[str] = []

    class FakeServer:
        def run(self, *, transport: str) -> None:
            transports.append(transport)

    monkeypatch.setattr(cli, "build_server", lambda **kwargs: FakeServer())
    assert cli.main([]) == 0
    assert transports == ["stdio"]


def test_cookie_expiry_is_preserved_and_logout_is_not_resurrected(
    isolated_env: Path,
) -> None:
    vault = SessionVault(resolve_paths())
    expires = int(time.time()) + 7200
    _seed_vault(vault, expires=expires)
    record = vault.load()
    assert record is not None
    jar = build_valid_cookies(record)
    by_domain = {cookie.domain: cookie.expires for cookie in jar.jar}
    assert by_domain["tronclass.cityu.edu.mo"] == expires

    client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"ok": True})),
    )
    client.get_json("/api/my-semesters")
    reloaded = vault.load()
    assert reloaded is not None
    stored = next(c for c in reloaded.cookies if c.name == "session")
    assert stored.expires == expires

    # An in-flight request finishing after logout must not recreate session.enc.
    vault.clear()
    persist_cookie_jar_updates(vault, reloaded, jar.jar, sent_keys=set())
    assert vault.load() is None
    assert not vault.paths.session_file.exists()


def test_vault_refreshes_cached_key_after_external_logout_and_relogin(
    isolated_env: Path,
) -> None:
    vault_a = SessionVault(resolve_paths())
    vault_a.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="old", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
            account_hint="OLD",
        )
    )
    assert vault_a.load() is not None

    vault_b = SessionVault(resolve_paths())
    vault_b.clear()
    vault_b.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="new", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
            account_hint="NEW",
        )
    )
    loaded = vault_a.load()
    assert loaded is not None
    assert loaded.account_hint == "NEW"
    assert loaded.cookies[0].value == "new"


@pytest.mark.skipif(fcntl is None, reason="POSIX flock test")
def test_cross_process_lock_times_out_instead_of_hanging(tmp_path: Path) -> None:
    lock_path = tmp_path / ".lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        assert fcntl is not None
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(AppError) as blocked, _cross_process_lock(lock_path, timeout=0.05):
            pass
        assert blocked.value.code == "vault_locked"
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_ics_header_sanitization_sunday_start_uid_and_symlink_rules(tmp_path: Path) -> None:
    meeting = ics_export.CourseMeeting(
        course_name="Course",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        weeks=[1, 2],
    )
    ics_text, summary = ics_export.build_timetable_ics(
        [meeting],
        "2026-08-16",  # Sunday start
        calendar_name="MyCal\rX-INJECTED:EVIL\nLine2",
    )
    assert not any(line.startswith("X-INJECTED:") for line in ics_text.splitlines())
    assert summary["week1_start"] == "2026-08-16"
    parsed = Calendar.from_ical(ics_text)
    events = [comp for comp in parsed.walk() if comp.name == "VEVENT"]
    assert str(events[0].get("DTSTART").dt.date()) == "2026-08-17"

    sessions = [
        TimetableSession(
            date="2026-09-07",
            weekday=1,
            start_time="09:00",
            end_time="10:15",
            course_name="Course",
            location="G101",
            session_tag="停課",
            is_cancelled=True,
        ),
        TimetableSession(
            date="2026-09-07",
            weekday=1,
            start_time="09:00",
            end_time="10:15",
            course_name="Course",
            location="G101",
            session_tag="補課",
            is_cancelled=False,
        ),
    ]
    ics_collision, _ = ics_export.build_sessions_ics(sessions, include_cancelled=True)
    parsed_collision = Calendar.from_ical(ics_collision)
    uids = [str(comp.get("UID")) for comp in parsed_collision.walk() if comp.name == "VEVENT"]
    assert len(uids) == 2 and len(set(uids)) == 2

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    target = downloads / "evil.sh"
    target.write_text("echo hi", encoding="utf-8")
    link = downloads / "cal.ics"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable on this platform")
    with pytest.raises(AppError) as symlink_err:
        ics_export.resolve_safe_ics_output_path(
            str(link),
            allowed_roots=[downloads],
            include_cwd=False,
        )
    assert symlink_err.value.code == "invalid_output_path"

    existing = downloads / "existing.ics"
    existing.write_text("old", encoding="utf-8")
    with pytest.raises(AppError) as exists_err:
        ics_export.write_ics_file("new", existing, overwrite=False)
    assert exists_err.value.code == "file_exists"
    assert existing.read_text(encoding="utf-8") == "old"


def test_codex_apply_preserves_env_comments_and_custom_serve_args(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '# keep this comment\n'
        '[mcp_servers."cityu-tronclass"]\n'
        'command = "old"\n'
        'args = ["serve", "--profile", "minimal"]\n'
        'env = { CITYU_TRONCLASS_MCP_DISABLE_TOOLS = "get_tuition_bills" }\n',
        encoding="utf-8",
    )
    clients._apply_codex_toml(cfg, "/bin/echo", ["-m", "cityu_tronclass_mcp", "serve"])
    text = cfg.read_text(encoding="utf-8")
    assert "# keep this comment" in text
    parsed = tomllib.loads(text)
    entry = parsed["mcp_servers"]["cityu-tronclass"]
    assert entry["command"] == "/bin/echo"
    assert entry["args"][-2:] == ["--profile", "minimal"]
    assert entry["env"]["CITYU_TRONCLASS_MCP_DISABLE_TOOLS"] == "get_tuition_bills"


def test_privacy_handles_camel_case_personal_fields_and_rich_text() -> None:
    cleaned = privacy.scrub_sensitive_fields(
        {
            "createdBy": {"fullName": "Zhang San", "realName": "張三"},
            "student": {"displayName": "Alice"},
            "courseOutline": "<p>Hello</p>",
        },
        strip_html_fields=True,
    )
    dumped = json.dumps(cleaned, ensure_ascii=False)
    for secret in ("Zhang San", "張三", "Alice"):
        assert secret not in dumped
    assert cleaned["courseOutline"] == "Hello"


def test_confirmation_store_is_bound_single_use_and_expiring() -> None:
    now = [100.0]
    store = ConfirmationStore(ttl_seconds=30.0, clock=lambda: now[0])
    issued = store.issue("act", "campus=taipa")
    token = issued["confirmation_token"]
    with pytest.raises(AppError) as mismatch:
        store.consume(token, "act", "campus=golden_dragon")
    assert mismatch.value.code == "confirmation_mismatch"
    # A mismatched attempt must not destroy a still-valid confirmation token.
    store.consume(token, "act", "campus=taipa")
    with pytest.raises(AppError) as reused:
        store.consume(token, "act", "campus=taipa")
    assert reused.value.code == "confirmation_invalid"
    second = store.issue("act", "x")["confirmation_token"]
    now[0] = 140.0
    with pytest.raises(AppError) as expired:
        store.consume(second, "act", "x")
    assert expired.value.code == "confirmation_invalid"


def test_server_write_tools_require_preview_confirmation_token(isolated_env: Path) -> None:
    class FakeLibraryAccount:
        def __init__(self) -> None:
            self.calls: list[tuple[str, bool, bool]] = []

        def get_account(self, *, section: str = "summary", loan_type: str = "active") -> dict:
            return {"ok": True, "section": section}

        def renew_loans(
            self,
            *,
            loan_id: str = "",
            renew_all: bool = False,
            submit: bool = True,
            expected_session: str | None = None,
        ) -> dict:
            self.calls.append((loan_id, renew_all, submit))
            if not submit:
                return {"ok": True, "status": "preview", "loans": [{"loan_id": loan_id}]}
            return {"ok": True, "status": "submitted", "renewed_count": 1}

    vault = SessionVault(resolve_paths())
    _seed_vault(vault)
    fake = FakeLibraryAccount()
    srv = server_mod.build_server(
        paths=resolve_paths(),
        vault=vault,
        library_account=fake,  # type: ignore[arg-type]
    )
    missing = asyncio.run(srv.call_tool("renew_library_loans", {"loan_id": "L1"}))
    assert missing.is_error is True
    assert _tool_payload(missing)["error"]["code"] == "confirmation_required"
    assert fake.calls == []

    preview = asyncio.run(srv.call_tool("preview_library_renewal", {"loan_id": "L1"}))
    assert preview.is_error is False
    token = _tool_payload(preview)["confirmation_token"]
    assert fake.calls == [("L1", False, False)]

    wrong = asyncio.run(
        srv.call_tool(
            "renew_library_loans",
            {"loan_id": "L2", "confirmation_token": token},
        )
    )
    assert wrong.is_error is True
    assert _tool_payload(wrong)["error"]["code"] == "confirmation_mismatch"

    preview2 = asyncio.run(srv.call_tool("preview_library_renewal", {"loan_id": "L1"}))
    token2 = _tool_payload(preview2)["confirmation_token"]
    done = asyncio.run(
        srv.call_tool(
            "renew_library_loans",
            {"loan_id": "L1", "confirmation_token": token2},
        )
    )
    assert done.is_error is False
    assert _tool_payload(done)["status"] == "submitted"
    replay = asyncio.run(
        srv.call_tool(
            "renew_library_loans",
            {"loan_id": "L1", "confirmation_token": token2},
        )
    )
    assert replay.is_error is True
    assert _tool_payload(replay)["error"]["code"] == "confirmation_invalid"


def test_http_bearer_rejects_non_ascii_and_duplicate_headers() -> None:
    called = False

    async def inner(scope, receive, send):
        nonlocal called
        called = True

    async def send(_message):
        return None

    async def receive():
        return {"type": "http.request"}

    app = BearerTokenASGIApp(inner, "valid-token-123456")
    for headers in (
        [(b"authorization", b"Bearer \xff\xfe")],
        [
            (b"authorization", b"Bearer valid-token-123456"),
            (b"authorization", b"Bearer other-token-123456"),
        ],
    ):
        asyncio.run(app({"type": "http", "path": "/mcp", "headers": headers}, receive, send))
    assert called is False


def test_asgi_download_rejects_head_without_consuming_and_rate_limits(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)
    http_cli = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _r: httpx.Response(404)),
    )
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=resolve_paths().cache_dir,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        local_max_requests=1,
        local_rate_window_seconds=60.0,
    )
    app = Starlette()
    attach_asgi_download_route(app, broker)
    client = TestClient(app)
    issued = broker.issue(upload_id=1, course_id=2, filename="a.txt")
    token = issued["download_url"].rsplit("/", 1)[-1]

    # HEAD must not consume the ticket (or trigger the preparation/download path).
    head = client.head(f"/downloads/{token}")
    assert head.status_code == 405
    ticket = broker.consume(token)
    assert ticket.upload_id == 1

    # The second GET in the window is rate limited before touching a ticket.
    assert client.get("/downloads/not-a-token").status_code == 404
    assert client.get("/downloads/not-a-token").status_code == 429
    broker.close()


def test_library_rotation_persists_and_rejected_renewal_is_not_counted(
    isolated_env: Path,
) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/renew_loans"):
            return httpx.Response(
                200,
                headers={"Set-Cookie": f"JSESSIONID=rotated; Path=/; Domain={PRIMO_HOST}"},
                json={
                    "status": "ok",
                    "data": {"loans": {"loan": [{"id": "L1", "title": "Book", "renewed": "N"}]}},
                },
            )
        return httpx.Response(404)

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    result = client.renew_loans(loan_id="L1")
    assert result["renewed_count"] == 0
    assert result["not_renewed_count"] == 1
    assert result["source_path"] == "/primaws/rest/priv/myaccount/renew_loans"
    reloaded = vault.load()
    assert reloaded is not None
    assert any(
        c.name == "JSESSIONID" and c.value == "rotated" and c.domain == PRIMO_HOST
        for c in reloaded.cookies
    )


def test_room_identifier_and_parser_edge_cases() -> None:
    assert normalize_room_identifier("GD2031") == "GD2031"
    assert normalize_room_identifier("G2031") == "GDCF2031"
    assert split_room_identity("HLG101A 研討室")[0] == "HLG101A"
    assert split_room_identity("HLG101B 研討室")[0] == "HLG101B"
    html = """
    <table id="ContentPlaceHolder1_uiTable">
      <tr><td>教室名稱</td><td>容量</td><td>8:00</td></tr>
      <tr><td>HLG101 研討室</td><td>15</td><td class="Used">&nbsp;</td></tr>
    </table>
    """
    with pytest.raises(AppError) as err:
        parse_single_day_room_timetable(html)
    assert err.value.code == "urp_parse_error"


def test_parser_and_profile_fail_closed_edges(isolated_env: Path) -> None:
    with pytest.raises(AppError):
        parse_survey_plans({"status": 500, "error": "boom"})
    with pytest.raises(AppError):
        parse_thesis_search_result_html("<table id='tblList'></table>")

    with pytest.raises(AppError) as unknown_tool:
        server_mod.build_server(
            paths=resolve_paths(),
            vault=SessionVault(resolve_paths()),
            disabled_tools=["typo_tool"],
        )
    assert unknown_tool.value.code == "invalid_disabled_tool"

    minimal = server_mod.build_server(
        paths=resolve_paths(),
        vault=SessionVault(resolve_paths()),
        profile="minimal",
    )
    names = {tool.name for tool in asyncio.run(minimal.list_tools())}
    for hidden in (
        "book_seminar_room",
        "renew_library_loans",
        "preview_seminar_room_booking",
        "preview_library_renewal",
        "get_graduation_document_download_link",
        "get_student_status",
        "get_library_account",
    ):
        assert hidden not in names


def test_probe_paths_and_text_redact_student_ids() -> None:
    paths = probe._extract_sanitized_nav_paths(
        '<a href="/api/users/F2024001234/permissions">x</a>'
    )
    assert paths == ["/api/users/{uid}/permissions"]
    assert "F2024001234" not in probe._sanitize_probe_text("F2024001234")


def test_office_zip_declared_oversized_entry_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "spoof.docx"
    import zipfile

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"0" * 4096)
    raw = bytearray(path.read_bytes())
    local = raw.index(b"PK\x03\x04")
    central = raw.index(b"PK\x01\x02")
    oversized = materials.MAX_ARCHIVE_ENTRY_BYTES + 1
    raw[local + 22 : local + 26] = struct.pack("<I", oversized)
    raw[central + 24 : central + 28] = struct.pack("<I", oversized)
    path.write_bytes(raw)
    with zipfile.ZipFile(path) as zf:
        assert zf.infolist()[0].file_size == oversized
    with pytest.raises(AppError) as err:
        materials._validate_office_archive(path)
    assert err.value.code == "document_too_complex"


def test_office_zip_declared_size_spoof_is_rejected_without_acceptance(tmp_path: Path) -> None:
    path = tmp_path / "hidden-bomb.docx"
    import zipfile

    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"0" * (materials.MAX_ARCHIVE_ENTRY_BYTES + 1024))
    raw = bytearray(path.read_bytes())
    local = raw.index(b"PK\x03\x04")
    central = raw.index(b"PK\x01\x02")
    raw[local + 22 : local + 26] = struct.pack("<I", 10)
    raw[central + 24 : central + 28] = struct.pack("<I", 10)
    path.write_bytes(raw)
    with zipfile.ZipFile(path) as zf:
        assert zf.infolist()[0].file_size == 10
    with pytest.raises(AppError) as err:
        materials._validate_office_archive(path)
    assert err.value.code in {"document_parse_failed", "document_too_complex"}


def test_logout_and_cache_clear_include_agent_downloads(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)
    agent_dir = vault.paths.cache_dir / "agent_downloads"
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / ".agent_1_x.part").write_bytes(b"secret")
    cleared = materials.clear_all_caches(vault.paths)
    assert cleared["agent_downloads_removed"] == 1
    assert not agent_dir.exists()
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "x").write_bytes(b"secret")
    assert vault.clear(clear_cache=True) is True
    assert not agent_dir.exists()
