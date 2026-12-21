"""Regression tests for audit issue #13 (P2-12, P2-13, P2-14, P2-20, and P2-01 ics export)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import httpx
import pytest
from icalendar import Calendar

from cityu_tronclass_mcp import diagnostics, ics_export, materials, registry_public
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.library_public import (
    parse_library_announcements_html,
    search_library_catalog,
)
from cityu_tronclass_mcp.urp_timetable import TimetableSession
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _event_uids(ics_text: str) -> list[str]:
    return [str(comp.get("UID")) for comp in Calendar.from_ical(ics_text).walk() if comp.name == "VEVENT"]


def _event_descriptions(ics_text: str) -> list[str]:
    return [
        str(comp.get("DESCRIPTION") or "")
        for comp in Calendar.from_ical(ics_text).walk()
        if comp.name == "VEVENT"
    ]


# --- P2-12 ics_export -----------------------------------------------------


def test_p2_12_todo_uid_includes_type_and_course_and_collisions_are_unique() -> None:
    todos = [
        {
            "id": 7,
            "course_id": 55,
            "course_name": "Data Mining",
            "title": "Midterm",
            "type": "homework",
            "end_time": "2026-10-15T23:59:00+08:00",
        },
        {
            "id": 7,
            "course_id": 55,
            "course_name": "Data Mining",
            "title": "Midterm",
            "type": "exam",
            "end_time": "2026-10-15T23:59:00+08:00",
        },
        {
            "id": 7,
            "course_id": 55,
            "course_name": "Data Mining",
            "title": "Midterm duplicate",
            "type": "exam",
            "end_time": "2026-10-15T23:59:00+08:00",
        },
    ]
    ics_text, summary = ics_export.build_todos_ics(todos)
    assert summary["events_created"] == 3
    uids = _event_uids(ics_text)
    assert len(uids) == 3 and len(set(uids)) == 3


def test_p2_12_timetable_and_sessions_uids_avoid_collisions() -> None:
    meeting = ics_export.CourseMeeting(
        course_name="Calculus",
        course_code="MATH101",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        weeks=[1],
    )
    duplicate = meeting.model_copy()
    other_room = meeting.model_copy(update={"location": "L305"})
    ics_text, summary = ics_export.build_timetable_ics(
        [meeting, duplicate, other_room],
        "2026-09-07",
    )
    assert summary["events_created"] == 3
    uids = _event_uids(ics_text)
    assert len(uids) == 3 and len(set(uids)) == 3

    session = TimetableSession(
        date="2026-09-07",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        course_name="Calculus",
    )
    sessions_text, _ = ics_export.build_sessions_ics([session, session.model_copy()])
    session_uids = _event_uids(sessions_text)
    assert len(session_uids) == 2 and len(set(session_uids)) == 2


def test_p2_12_zero_events_raise_empty_calendar_events() -> None:
    with pytest.raises(AppError) as todos_empty:
        ics_export.build_todos_ics([])
    assert todos_empty.value.code == "empty_calendar_events"

    with pytest.raises(AppError) as todos_no_due:
        ics_export.build_todos_ics([{"id": 1, "title": "No due", "end_time": None}])
    assert todos_no_due.value.code == "empty_calendar_events"

    meeting = ics_export.CourseMeeting(
        course_name="Skipped",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        weeks=[1],
    )
    with pytest.raises(AppError) as timetable_empty:
        ics_export.build_timetable_ics([meeting], "2026-09-07", exclude_dates=["2026-09-07"])
    assert timetable_empty.value.code == "empty_calendar_events"

    cancelled = TimetableSession(
        date="2026-09-07",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        course_name="Cancelled",
        is_cancelled=True,
    )
    with pytest.raises(AppError) as sessions_empty:
        ics_export.build_sessions_ics([cancelled])
    assert sessions_empty.value.code == "empty_calendar_events"


def test_p2_12_control_characters_are_filtered_from_ics_text() -> None:
    meeting = ics_export.CourseMeeting(
        course_name="Clean\x00Course",
        course_code="CS\x00101",
        weekday=1,
        start_time="09:00",
        end_time="10:00",
        weeks=[1],
        location="Room\x07A\x00",
        instructor="Prof\x00. Li",
        notes="Bring\x00notes\x08",
    )
    ics_text, _ = ics_export.build_timetable_ics([meeting], "2026-09-07")
    assert "\x00" not in ics_text
    assert "\x07" not in ics_text
    assert "\x08" not in ics_text
    descriptions = _event_descriptions(ics_text)
    assert descriptions and all("\x00" not in desc for desc in descriptions)

    todos_text, _ = ics_export.build_todos_ics(
        [
            {
                "id": 1,
                "title": "HW\x00",
                "type": "homework\x00\x07",
                "course_id": 55,
                "end_time": "2026-10-15T23:59:00+08:00",
            }
        ]
    )
    assert "\x00" not in todos_text
    assert "\x07" not in todos_text


def test_p2_12_pure_date_due_date_defaults_to_end_of_day() -> None:
    ics_text, summary = ics_export.build_todos_ics(
        [{"id": 99, "title": "Pure date", "due_date": "2026-10-15"}],
        reminder_minutes=60,
    )
    assert summary["events_created"] == 1
    parsed = Calendar.from_ical(ics_text)
    events = [comp for comp in parsed.walk() if comp.name == "VEVENT"]
    assert len(events) == 1
    dtend = events[0].get("DTEND").dt
    dtstart = events[0].get("DTSTART").dt
    assert (dtend.year, dtend.month, dtend.day, dtend.hour, dtend.minute) == (2026, 10, 15, 23, 59)
    assert (dtstart.year, dtstart.month, dtstart.day, dtstart.hour, dtstart.minute) == (2026, 10, 15, 23, 29)


# --- P2-01 ics export path hardening --------------------------------------


def test_p2_01_write_ics_file_expands_home_before_symlink_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("original", encoding="utf-8")
    link = home / "evil.ics"
    try:
        link.symlink_to(victim)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable on this platform")

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file("overwritten", Path("~/evil.ics"), overwrite=True)
    assert exc.value.code == "invalid_output_path"
    assert victim.read_text(encoding="utf-8") == "original"

    with pytest.raises(AppError) as suffix_exc:
        ics_export.write_ics_file("data", Path("~/not-calendar.txt"), overwrite=True)
    assert suffix_exc.value.code == "invalid_output_path"


def test_p2_01_resolve_and_write_reject_parent_symlink_and_enforce_allowed_roots(
    tmp_path: Path,
) -> None:
    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link_dir = allowed_root / "linked"
    try:
        link_dir.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink unavailable on this platform")

    escaped_target = link_dir / "escape.ics"
    with pytest.raises(AppError) as resolve_exc:
        ics_export.resolve_safe_ics_output_path(str(escaped_target), allowed_roots=[allowed_root])
    assert resolve_exc.value.code == "invalid_output_path"

    with pytest.raises(AppError) as write_exc:
        ics_export.write_ics_file("data", escaped_target, overwrite=True, allowed_roots=[allowed_root])
    assert write_exc.value.code == "invalid_output_path"
    assert not (outside / "escape.ics").exists()

    outside_target = outside / "free.ics"
    with pytest.raises(AppError) as outside_exc:
        ics_export.write_ics_file("data", outside_target, overwrite=True, allowed_roots=[allowed_root])
    assert outside_exc.value.code == "disallowed_output_path"
    assert not outside_target.exists()

    valid_target = allowed_root / "nested" / "ok.ics"
    saved = ics_export.write_ics_file(
        "BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n",
        valid_target,
        overwrite=True,
        allowed_roots=[allowed_root],
    )
    assert saved == valid_target.resolve()
    assert saved.read_text(encoding="utf-8").startswith("BEGIN:VCALENDAR")


def test_p2_01_write_ics_file_revalidates_parent_before_atomic_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed_root = tmp_path / "allowed"
    sub = allowed_root / "sub"
    sub.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = sub / "schedule.ics"
    real_mkstemp = tempfile.mkstemp
    swapped = {"done": False}

    def swapping_mkstemp(*args, **kwargs):
        fd, name = real_mkstemp(*args, **kwargs)
        if not swapped["done"]:
            swapped["done"] = True
            # Windows cannot rename a directory that still contains an open file.
            # Release the handle around the swap, then reopen the already-created
            # temp file at its moved location so the product revalidation path runs.
            os.close(fd)
            sub.rename(allowed_root / "sub_moved")
            sub.symlink_to(outside, target_is_directory=True)
            fd = os.open(
                allowed_root / "sub_moved" / Path(name).name,
                os.O_WRONLY | getattr(os, "O_BINARY", 0),
            )
        return fd, name

    monkeypatch.setattr(ics_export.tempfile, "mkstemp", swapping_mkstemp)
    with pytest.raises(AppError) as exc:
        ics_export.write_ics_file(
            "malicious content",
            target,
            overwrite=True,
            allowed_roots=[allowed_root],
        )
    assert exc.value.code == "invalid_output_path"
    assert not (outside / "schedule.ics").exists()


# --- P2-13 materials ------------------------------------------------------


def _seed_materials_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    return vault


def test_p2_13_failed_refresh_preserves_previous_cache_and_failed_first_download_leaves_no_cache(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _seed_materials_vault()
    state = {"blob": b"old content"}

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
                                {"id": 60, "name": "doc.txt", "allow_download": True},
                                {"id": 61, "name": "fresh.txt", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/60/blob":
            return httpx.Response(
                200,
                content=state["blob"],
                headers={"Content-Disposition": 'filename="doc.txt"'},
            )
        if request.url.path == "/api/uploads/61/blob":
            return httpx.Response(
                200,
                content=b"first attempt",
                headers={"Content-Disposition": 'filename="fresh.txt"'},
            )
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    mat_dir = resolve_paths().materials_cache_dir
    first = materials.download_and_read_upload(vault, 60, course_id=50, http_client=client)
    assert first["text"] == "old content"
    cached_file = mat_dir / "upload_60.txt"
    extracted_file = mat_dir / "upload_60.extracted.txt"
    meta_file = mat_dir / "upload_60.meta.json"
    original_meta = meta_file.read_text(encoding="utf-8")
    old_mtime = cached_file.stat().st_mtime_ns

    state["blob"] = b"new content"
    original_extract = materials.extract_document_text

    def failing_extract(*args, **kwargs):
        raise AppError("document_parse_failed", "simulated parser failure")

    monkeypatch.setattr(materials, "extract_document_text", failing_extract)
    with pytest.raises(AppError) as refresh_exc:
        materials.download_and_read_upload(
            vault,
            60,
            course_id=50,
            refresh=True,
            http_client=client,
        )
    assert refresh_exc.value.code == "document_parse_failed"
    assert cached_file.read_text(encoding="utf-8") == "old content"
    assert cached_file.stat().st_mtime_ns == old_mtime
    assert extracted_file.read_text(encoding="utf-8") == "old content"
    assert meta_file.read_text(encoding="utf-8") == original_meta

    # First download whose extraction fails must leave no orphan official cache file.
    with pytest.raises(AppError) as first_exc:
        materials.download_and_read_upload(vault, 61, course_id=50, http_client=client)
    assert first_exc.value.code == "document_parse_failed"
    assert not (mat_dir / "upload_61.txt").exists()
    assert not (mat_dir / "upload_61.extracted.txt").exists()
    assert not (mat_dir / "upload_61.meta.json").exists()
    assert not list(mat_dir.glob(".upload_61_*.download"))

    monkeypatch.setattr(materials, "extract_document_text", original_extract)
    refreshed = materials.download_and_read_upload(
        vault,
        60,
        course_id=50,
        refresh=True,
        http_client=client,
    )
    assert refreshed["text"] == "new content"
    assert cached_file.read_text(encoding="utf-8") == "new content"
    assert extracted_file.read_text(encoding="utf-8") == "new content"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    assert meta["size_bytes"] == len(b"new content")


def test_p2_13_purge_removes_stale_orphan_cache_without_meta(tmp_path: Path) -> None:
    target = tmp_path / "materials"
    target.mkdir()
    orphan_bin = target / "upload_70.txt"
    orphan_bin.write_text("orphan", encoding="utf-8")
    orphan_txt = target / "upload_70.extracted.txt"
    orphan_txt.write_text("orphan text", encoding="utf-8")
    old_time = time.time() - (materials.ORPHAN_DOWNLOAD_MAX_AGE_SECONDS + 120)
    os.utime(orphan_bin, (old_time, old_time))
    os.utime(orphan_txt, (old_time, old_time))

    kept = target / "upload_71.txt"
    kept.write_text("valid", encoding="utf-8")
    kept_meta = target / "upload_71.meta.json"
    kept_meta.write_text(
        json.dumps(
            {
                "cached_file": kept.name,
                "extracted_file": "",
                "cached_at": time.time(),
            }
        ),
        encoding="utf-8",
    )

    removed = materials.purge_expired_material_cache(target, 3600)
    assert removed == 2
    assert not orphan_bin.exists()
    assert not orphan_txt.exists()
    assert kept.exists()
    assert kept_meta.exists()


def test_p2_13_parser_exceptions_wrapped_and_utf8_sig_bom_removed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bom_file = tmp_path / "bom.txt"
    bom_file.write_bytes("\ufeffHello BOM".encode("utf-8"))
    text, _ = materials.extract_document_text(bom_file)
    assert text == "Hello BOM"

    pdf_file = tmp_path / "broken.pdf"
    pdf_file.write_bytes(b"%PDF-1.4")
    docx_file = tmp_path / "broken.docx"
    with ZipFile(docx_file, "w") as archive:
        archive.writestr("word/document.xml", "<w:document/>")
    pptx_file = tmp_path / "broken.pptx"
    with ZipFile(pptx_file, "w") as archive:
        archive.writestr("ppt/presentation.xml", "<p:presentation/>")

    with monkeypatch.context() as scoped:
        scoped.setattr(
            materials,
            "PdfReader",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("corrupt pdf")),
        )
        with pytest.raises(AppError) as pdf_exc:
            materials.extract_document_text(pdf_file)
        assert pdf_exc.value.code == "document_parse_failed"

        scoped.setattr(
            materials,
            "_load_docx_module",
            lambda: SimpleNamespace(
                Document=lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("corrupt docx"))
            ),
        )
        with pytest.raises(AppError) as docx_exc:
            materials.extract_document_text(docx_file)
        assert docx_exc.value.code == "document_parse_failed"

        scoped.setattr(
            materials,
            "_load_pptx_presentation",
            lambda: lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("corrupt pptx")),
        )
        with pytest.raises(AppError) as pptx_exc:
            materials.extract_document_text(pptx_file)
        assert pptx_exc.value.code == "document_parse_failed"

    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(AppError) as dep_exc:
        materials.extract_document_text(docx_file)
    assert dep_exc.value.code == "missing_optional_dependency"
    assert "cli-docs" in dep_exc.value.hint


# --- P2-14 diagnostics ----------------------------------------------------


def test_p2_14_run_doctor_survives_permission_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class _RestrictedPath:
        def __str__(self) -> str:
            return "/restricted/config.json"

        def exists(self) -> bool:
            raise PermissionError("denied")

    monkeypatch.setattr(diagnostics, "_client_config_path", lambda _name: _RestrictedPath())
    doc = diagnostics.run_doctor()
    assert doc["ok"] is True
    assert doc["client_configs"]
    assert all(cfg["exists"] is False for cfg in doc["client_configs"].values())


def test_p2_14_semver_fullmatch_pep440_prerelease_tag_strip_and_release_url() -> None:
    assert diagnostics.parse_semver("release-2026.12.20-v0.9.0") == (0, 0, 0)
    assert diagnostics.parse_semver("v0.9.2rc1") == (0, 9, 2)
    rc1 = diagnostics._semver_sort_key("0.9.2rc1")
    rc2 = diagnostics._semver_sort_key("0.9.2rc2")
    final = diagnostics._semver_sort_key("0.9.2")
    assert rc1 < rc2 < final
    assert diagnostics._semver_sort_key("0.8.5") > diagnostics._semver_sort_key("0.8.5-rc.1")

    rc_result = diagnostics.check_latest_release(
        current_version="0.9.2",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "tag_name": "v0.9.2rc1",
                    "html_url": "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases/tag/v0.9.2rc1",
                },
            )
        ),
    )
    assert rc_result["latest_version"] == "0.9.2rc1"
    assert rc_result["update_available"] is False

    final_result = diagnostics.check_latest_release(
        current_version="0.9.2rc1",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "tag_name": "v0.9.2",
                    "html_url": "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases/tag/v0.9.2",
                },
            )
        ),
    )
    assert final_result["update_available"] is True

    tag_result = diagnostics.check_latest_release(
        current_version="0.9.2",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "tag_name": "version-1.0.0",
                    "html_url": "https://evil.example.com/releases/tag/version-1.0.0",
                },
            )
        ),
    )
    assert tag_result["latest_version"] == "version-1.0.0"
    assert tag_result["update_available"] is False
    assert tag_result["release_url"].startswith("https://github.com/")
    assert "evil.example.com" not in tag_result["release_url"]

    stripped_result = diagnostics.check_latest_release(
        current_version="0.9.2",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "tag_name": "V1.2.3",
                    "html_url": "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases/tag/v1.2.3",
                },
            )
        ),
    )
    assert stripped_result["latest_version"] == "1.2.3"
    assert stripped_result["release_url"] == (
        "https://github.com/lychee61670-max/CityU-Tronclass-MCP/releases/tag/v1.2.3"
    )


# --- P2-20 library_public / registry_public -------------------------------


def test_p2_20_library_query_sanitization_and_total_floor() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["q"] = request.url.params["q"]
        return httpx.Response(200, json={"info": {"total": -5}, "docs": []})

    res = search_library_catalog("A, B; C", transport=httpx.MockTransport(handler))
    assert seen["q"] == "any,contains,A B C"
    assert res["query"] == "A B C"
    assert res["total_results"] == 0

    with pytest.raises(AppError) as empty_exc:
        search_library_catalog(" , ; ")
    assert empty_exc.value.code == "invalid_query"


def test_p2_20_library_date_boundaries_and_relative_announcement_links() -> None:
    html = """
    <html><body>
      <div>日期2026/11/25起 <a href="announcement/329.html">相對路徑公告</a></div>
      <div>編號2026/11/250 <a href="/announcement/330.html">數字邊界公告</a></div>
      <div>2026/10/26 <a href="../announcement/331.html">上層相對公告</a></div>
    </body></html>
    """
    items = parse_library_announcements_html(
        html,
        source_url="https://lib.cityu.edu.mo/announcement.html",
    )
    by_id = {item["announcement_id"]: item for item in items}
    assert set(by_id) == {329, 330, 331}
    assert by_id[329]["date"] == "2026/11/25"
    assert by_id[329]["url"] == "https://lib.cityu.edu.mo/announcement/329.html"
    assert by_id[330]["date"] == ""
    assert by_id[331]["date"] == "2026/10/26"
    assert by_id[331]["url"] == "https://lib.cityu.edu.mo/announcement/331.html"


def test_p2_20_registry_unquoted_attachment_keyword_and_null_rendered() -> None:
    html = """
    <html><body>
      <a href="/wp-content/uploads/%E7%B7%A9%E8%80%83.pdf">表格下載</a>
      <a href="/wp-content/uploads/%E6%88%90%E7%B8%BE%E8%A6%86%E6%A0%B8.pdf"></a>
    </body></html>
    """
    filtered = registry_public.parse_registry_forms_html(html, keyword="緩考")
    assert len(filtered) == 1
    assert filtered[0]["title"] == "表格下載"
    assert filtered[0]["file_type"] == "pdf"

    all_forms = registry_public.parse_registry_forms_html(html)
    assert len(all_forms) == 2
    assert all_forms[1]["title"] == "成績覆核.pdf"

    post = {
        "id": 123,
        "title": {"rendered": None},
        "excerpt": {"rendered": None},
        "content": {"rendered": None},
        "link": "https://registry.cityu.edu.mo/2026/11/25/notice/",
    }
    parsed = registry_public.parse_registry_post(post, include_full_content=True)
    assert parsed["title"] == ""
    assert parsed["excerpt"] == ""
    assert parsed["content_text"] == ""
    assert parsed["attachments"] == []
