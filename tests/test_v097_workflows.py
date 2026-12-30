"""Offline integration checks for the campus tools and public catalog."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from icalendar import Calendar

from cityu_tronclass_mcp import cli, config, materials, server
from cityu_tronclass_mcp.download_links import get_download_broker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_academic import extract_js_json_assignment
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def call(app, tool, **kwargs):
    result = asyncio.run(app.call_tool(tool, kwargs))
    return json.loads(result.content[0].text)


def login():
    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[
                StoredCookie(name="session", value="local", domain=host)
                for host in (config.TRONCLASS_HOST, config.URP_HOST)
            ],
        )
    )
    return vault


def test_catalog_in_cli_and_mcp(monkeypatch, capsys):
    lookup = Mock(return_value={"ok": True, "items": []})
    monkeypatch.setattr(cli, "search_library_catalog", lookup)
    monkeypatch.setattr(server._library, "search_library_catalog", lookup)
    assert cli.main(["library", "search", "music", "--scope", "books"]) == 0
    assert json.loads(capsys.readouterr().out)["items"] == []
    app = server.build_server(
        disabled_tools=["get_library_account", "preview_library_renewal", "renew_library_loans"]
    )
    caps = call(app, "get_capabilities")
    assert caps["disabled_tool_count"] == 0
    assert "library_session" not in caps["auth"]
    assert {name for name in caps["public_tools"] if "library" in name} == {
        "search_library_catalog",
        "search_library_resources",
        "get_library_hours",
        "list_library_announcements",
        "read_library_announcement",
    }
    assert call(app, "search_library_catalog", query="music", scope="books")["items"] == []
    assert lookup.call_count == 2
    assert all(args.kwargs["scope"] == "books" for args in lookup.call_args_list)


def test_server_uses_vault_paths_and_shared_download_directory(tmp_path, monkeypatch):
    paths = config.AppPaths(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")
    vault = SessionVault(paths)
    app = server.build_server(vault=vault)
    broker = get_download_broker(app)
    assert broker.cache_dir == paths.cache_dir / "agent_downloads"
    fetch = Mock(return_value={"ok": True})
    monkeypatch.setattr(server, "read_calendar_pdf", fetch)
    assert call(app, "read_academic_calendar")["ok"]
    assert fetch.call_args.kwargs["cache_dir"] == paths.calendar_cache_dir
    broker.cache_dir.mkdir(parents=True, exist_ok=True)
    live = broker.cache_dir / ".agent_7_live.part"
    old = broker.cache_dir / ".dl_old.part"
    live.touch()
    old.touch()
    os.utime(old, (1000000000, 1000000000))
    second = server.build_server(vault=vault)
    get_download_broker(second).close()
    assert live.exists()
    assert not old.exists()


@pytest.mark.parametrize("tool", ["export_my_timetable_to_ics", "export_todos_to_ics"])
def test_calendar_exports_through_mcp(tool, tmp_path, monkeypatch):
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    tc, urp = Mock(), Mock()
    tc.list_todos.return_value = {"todos": [{"title": "Essay", "due_date": "2027-01-04T12:00:00+08:00"}]}
    urp.fetch_semester_timetable.return_value = {
        "academic_year": "2026",
        "semester_label": "1",
        "courses_summary": [],
        "holidays": [],
        "sessions": [
            dict(date="2027-01-04", weekday=1, start_time="09:00", end_time="10:00", course_name="Music")
        ],
    }
    app = server.build_server(tronclass=tc, urp_client=urp)
    target = tmp_path / "sample.ics"
    result = call(app, tool, output_path=str(target))
    assert result["ok"] and result["ics_content_omitted"]
    assert len(Calendar.from_ical(target.read_bytes()).walk("VEVENT")) == 1
    if tool == "export_my_timetable_to_ics":
        assert urp.fetch_semester_timetable.call_args.kwargs["scope"] == "semester"


@pytest.mark.parametrize(
    "payload, offset",
    [
        ({"has_more": True, "replies": []}, 1),
        ({"reply_count": 8}, 0),
        ({"reply_count": 4, "replies": [{"id": n} for n in range(3)]}, 2),
    ],
)
def test_discussion_terminal_page(payload, offset):
    client = TronClassClient(SimpleNamespace(get_json=lambda *a, **kw: (payload, "topic")))
    assert not client.get_discussion_topic(1, offset=offset, limit=1)["has_more"]


@pytest.mark.parametrize(
    "prefix", ["// registerData = [];\n", "/* registerData = []; */", "registerData = [NaN];"]
)
def test_registration_uses_active_json(prefix):
    assert extract_js_json_assignment(prefix + 'registerData = [{"term":1}];', "registerData") == [
        {"term": 1}
    ]


def test_material_cache_tracks_session_state():
    vault = login()
    client = TronClassClient(TronClassHttpClient(vault))
    client.list_course_materials = Mock(return_value={"activities": []})
    client.get_course_modules = Mock(return_value={"modules": []})
    assert not materials.list_course_files(client, 1)["from_cache"]
    assert materials.list_course_files(client, 1)["from_cache"]
    vault.record_session_check(vault.load(), config.TRONCLASS_HOST, valid=False)
    assert not materials.list_course_files(client, 1)["from_cache"]
    assert client.get_course_modules.call_count == 2


@pytest.mark.parametrize("previous", [False, True])
def test_graduation_status_tracks_login(previous, monkeypatch):
    vault = login()
    vault.record_session_check(vault.load(), config.URP_HOST, valid=previous)
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"status": 401}))
    client = UrpServicesClient(vault, transport=transport)
    monkeypatch.setattr(client, "_bootstrap_edurp", lambda client: None)
    with pytest.raises(AppError):
        client.get_graduation_documents()
    assert vault.status()["urp_state"] == "invalid"


def test_legacy_session_keeps_campus_data_only():
    old = {
        "auth_method": "browser_sso",
        "cookies": [
            {"name": "session", "domain": host, "value": "local"}
            for host in (config.TRONCLASS_HOST, config.URP_HOST, config.PRIMO_HOST)
        ],
        "library_lineage_id": "retired",
        "library_account_key": "retired",
    }
    record = SessionRecord.model_validate_json(json.dumps(old))
    assert [c.domain for c in record.cookies] == [config.TRONCLASS_HOST, config.URP_HOST]
    assert not any(key.startswith("library_") for key in record.model_dump())


def test_grouped_course_table_preserves_row_shape():
    from cityu_tronclass_mcp.urp_records import parse_study_map_html

    html = """
    <div id="content"><label>Study</label>
    <table>
      <tr><th rowspan="2">學期</th><th colspan="2">課程</th></tr>
      <tr><th>名稱</th><th>學分</th></tr>
      <tr><td rowspan="2">1</td><td>Music</td><td>3</td></tr>
      <tr><td>Art</td><td>2</td></tr>
    </table></div>
    """
    assert parse_study_map_html(html)["tables"][0] == [
        ["學期", "課程"],
        ["名稱", "學分"],
        ["1", "Music", "3"],
        ["Art", "2"],
    ]
