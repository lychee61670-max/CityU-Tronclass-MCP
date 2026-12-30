"""Regression checks for the complete MCP registry, CLI and cross-tool labels."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import Mock

import pytest
from icalendar import Calendar

from cityu_tronclass_mcp import cli
from cityu_tronclass_mcp.changes import _value
from cityu_tronclass_mcp.course_search import _text as search_title
from cityu_tronclass_mcp.learning_progress import _title as activity_title
from cityu_tronclass_mcp.learning_tasks import _text as task_title
from cityu_tronclass_mcp.server import DISABLE_TOOLS_ENV, MINIMAL_PROFILE_DISABLED_TOOLS, build_server


def test_every_tool_honors_visibility_and_direct_call_boundaries(monkeypatch):
    monkeypatch.delenv(DISABLE_TOOLS_ENV, raising=False)

    async def check():
        full = build_server()
        names = [tool.name for tool in await full.list_tools()]
        assert len(names) == len(set(names))
        for server, hidden in [
            (full, set()),
            (build_server(profile="minimal"), MINIMAL_PROFILE_DISABLED_TOOLS),
            (build_server(disabled_tools=names), set(names) - {"get_capabilities"}),
        ]:
            registered = await server.list_tools()
            visible = {tool.name for tool in registered}
            assert visible == set(names) - hidden
            result = await server.call_tool("get_capabilities", {})
            caps = json.loads(result.content[0].text)
            assert caps["read_scope"]["capabilities_offline"] is True
            assert caps["read_scope"]["side_effect_free_guaranteed_for_remote_reads"] is False
            assert visible == {"get_capabilities", *caps["public_tools"], *caps["authenticated_tools"]}
            assert not set(caps["public_tools"]).intersection(caps["authenticated_tools"])
            for tool in registered:
                assert tool.description and tool.input_schema["type"] == "object"
                assert tool.annotations is not None
            for name in sorted(hidden):
                reply = await server.call_tool(name, {})
                assert reply.is_error, name
                assert json.loads(reply.content[0].text)["error"]["code"] == "tool_disabled", name

    asyncio.run(check())


def test_disabled_calendar_index_is_not_used_indirectly(monkeypatch):
    fetch = Mock(side_effect=AssertionError)
    monkeypatch.setattr("cityu_tronclass_mcp.server.read_calendar_pdf", fetch)
    server = build_server(disabled_tools=["list_academic_calendars"])
    result = asyncio.run(server.call_tool("read_academic_calendar", {"structured": True}))
    assert result.is_error and json.loads(result.content[0].text)["error"]["code"] == "tool_disabled"
    fetch.assert_not_called()


def test_private_strings_do_not_travel_in_display_titles_or_snapshots():
    raw = "BASIC Research /downloads/tempcode F1234567 person@example.invalid Authorization: Basic sample"
    tc = Mock()
    tc.list_todos.return_value = {"ok": True, "todos": [{"title": raw, "course_name": raw}]}
    reply = asyncio.run(build_server(tronclass=tc).call_tool("list_todos", {}))
    todo = json.loads(reply.content[0].text)["todos"][0]
    for value in (task_title(raw), search_title(raw), activity_title(raw), _value(raw), *todo.values()):
        assert "BASIC Research" in value
        for private in ("tempcode", "F1234567", "person@", "sample"):
            assert private not in value


def test_cli_preview_matches_export_and_refuses_changed_selection(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv(DISABLE_TOOLS_ENV, raising=False)
    row = {"id": 5, "course_id": 7, "type": "homework", "title": "Test", "end_time": "2027-01-05"}
    tc = Mock()
    tc.list_todos.return_value = {"ok": True, "todos": [row, {**row, "id": 8, "course_id": 9}]}
    monkeypatch.setattr(cli, "TronClassClient", lambda http: tc)
    filters = [
        "--mode",
        "todos",
        "--course-id",
        "7",
        "--start-date",
        "2027-01-01",
        "--end-date",
        "2027-01-31",
    ]
    assert cli.main(["tasks", *filters]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["count"] == 1
    out = tmp_path / "result.ics"
    command = [
        "export-todos-ics",
        *filters,
        "--selection-id",
        preview["selection_id"],
        "--out",
        str(out),
        "--extra-reminder",
        "10",
        "--extra-reminder",
        "60",
    ]
    assert cli.main(command) == 0
    payload = json.loads(capsys.readouterr().out)
    saved = out.read_bytes()
    assert payload["selection_id"] == preview["selection_id"]
    assert payload["summary"]["events_created"] == preview["calendar_preview"]["events_count"] == 1
    assert len(Calendar.from_ical(saved).walk("VALARM")) == 2
    assert cli.main(command) == 1
    assert json.loads(capsys.readouterr().err)["ok"] is False
    row["end_time"] = "2027-01-06"
    assert cli.main([*command, "--overwrite"]) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "task_selection_changed"
    assert out.read_bytes() == saved


@pytest.mark.parametrize(
    "args,disabled",
    [
        (["tasks"], "get_learning_tasks"),
        (["export-todos-ics"], "list_todos"),
        (["export-todos-ics"], "export_todos_to_ics"),
        (["export-todos-ics", "--mode", "details"], "get_learning_tasks"),
    ],
)
def test_cli_respects_disabled_sources_before_login(args, disabled, monkeypatch, capsys):
    monkeypatch.setenv(DISABLE_TOOLS_ENV, disabled)
    monkeypatch.setattr(cli, "SessionVault", Mock(side_effect=AssertionError))
    assert cli.main(args) == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "tool_disabled"
