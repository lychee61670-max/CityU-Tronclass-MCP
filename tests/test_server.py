"""Tests for MCP server registration, tool metadata, and client config generation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from cityu_tronclass_mcp.clients import connect_client
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionVault


def test_build_server_lists_expected_tools(isolated_env: Path) -> None:
    server = build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))
    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}
    expected = {
        "get_capabilities",
        "list_academic_calendars",
        "read_academic_calendar",
        "list_semesters",
        "list_courses",
        "get_course_modules",
        "list_course_materials",
        "list_course_files",
        "read_course_file",
        "list_todos",
        "list_course_assignments",
        "get_assignment_detail",
        "list_announcements",
        "list_notifications",
        "list_course_grades",
        "list_course_exams",
        "list_campus_apps",
        "get_my_timetable",
        "export_my_timetable_to_ics",
        "get_academic_records",
        "get_course_selection_list",
        "search_teacher_tutoring",
        "get_study_map",
        "get_tuition_bills",
        "export_todos_to_ics",
        "export_timetable_to_ics",
    }
    assert expected.issubset(names)
    assert len(names) == len(expected)


def test_connect_client_preserves_existing_servers(tmp_path: Path) -> None:
    cfg = tmp_path / "claude_desktop_config.json"
    cfg.write_text(
        json.dumps({"mcpServers": {"other-tool": {"command": "echo", "args": ["hi"]}}}),
        encoding="utf-8",
    )
    res = connect_client("claude-desktop", apply=True, use_uvx=True, config_path_override=cfg)
    assert res["applied"] is True
    updated = json.loads(cfg.read_text(encoding="utf-8"))
    assert "other-tool" in updated["mcpServers"]
    assert updated["mcpServers"]["cityu-tronclass"] == {
        "command": "uvx",
        "args": ["cityu-tronclass-mcp", "serve"],
    }
