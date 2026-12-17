"""Tests for MCP server registration, tool annotations, error flags, and client configs."""

from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path

from cityu_tronclass_mcp.clients import connect_client
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionVault


def test_build_server_lists_expected_tools_and_annotations(isolated_env: Path) -> None:
    server = build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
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
    assert expected.issubset(by_name.keys())
    assert len(by_name) == len(expected)

    for export_tool in ("export_my_timetable_to_ics", "export_todos_to_ics", "export_timetable_to_ics"):
        ann = by_name[export_tool].annotations
        assert ann is not None
        assert ann.destructive_hint is True
        assert ann.read_only_hint is False

    # Unauthenticated tool call must set is_error=True while preserving structured_content
    res = asyncio.run(server.call_tool("list_semesters", {}))
    assert res.is_error is True
    assert res.structured_content is not None
    assert res.structured_content["ok"] is False
    assert res.structured_content["error"]["code"] == "not_authenticated"

    # get_capabilities must not leak local filesystem paths
    cap = asyncio.run(server.call_tool("get_capabilities", {}))
    assert cap.is_error is False
    assert "session_file" not in (cap.structured_content or {}).get("auth", {})


def test_connect_client_preserves_existing_servers_and_codex_toml(tmp_path: Path) -> None:
    cfg = tmp_path / "claude_desktop_config.json"
    cfg.write_text(
        json.dumps({"mcpServers": {"other-tool": {"command": "echo", "args": ["hi"]}}}),
        encoding="utf-8",
    )
    res = connect_client("claude-desktop", apply=True, config_path_override=cfg)
    assert res["applied"] is True
    updated = json.loads(cfg.read_text(encoding="utf-8"))
    assert "other-tool" in updated["mcpServers"]
    assert "cityu-tronclass" in updated["mcpServers"]

    codex_cfg = tmp_path / "config.toml"
    codex_cfg.write_text('[model]\nname = "gpt-5"\n', encoding="utf-8")
    codex_res = connect_client("codex", apply=True, config_path_override=codex_cfg)
    assert codex_res["applied"] is True
    parsed = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    assert parsed["model"]["name"] == "gpt-5"
    assert "cityu-tronclass" in parsed["mcp_servers"]
