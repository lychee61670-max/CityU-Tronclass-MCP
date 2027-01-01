"""Tests for MCP server registration, tool annotations, error flags, and client configs."""

from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path
from typing import Any

from cityu_tronclass_mcp.clients import connect_client
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionVault


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def test_build_server_lists_expected_tools_and_annotations(isolated_env: Path) -> None:
    server = build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
    expected = {
        "get_capabilities",
        "get_learning_tasks",
        "search_course_content",
        "match_courses",
        "get_changes",
        "plan_study_slots",
        "search_course_offerings",
        "check_schedule_conflicts",
        "search_library_resources",
        "search_registry_guides",
        "search_campus_notices",
        "list_academic_calendars",
        "read_academic_calendar",
        "search_library_catalog",
        "get_library_hours",
        "list_library_announcements",
        "read_library_announcement",
        "list_registry_notices",
        "get_registry_notice_detail",
        "list_registry_forms",
        "list_semesters",
        "list_courses",
        "get_course_detail",
        "list_course_instructors",
        "list_course_discussions",
        "list_discussion_topics",
        "get_discussion_topic",
        "list_course_classrooms",
        "get_course_modules",
        "list_course_materials",
        "list_course_files",
        "get_course_file_download_link",
        "list_todos",
        "list_course_assignments",
        "get_assignment_detail",
        "list_announcements",
        "list_notifications",
        "list_active_rollcalls",
        "get_course_attendance",
        "get_course_learning_analytics",
        "list_course_grades",
        "list_course_exams",
        "list_campus_apps",
        "get_my_timetable",
        "export_my_timetable_to_ics",
        "get_academic_records",
        "get_course_selection_list",
        "get_course_selection_announcement",
        "search_teacher_tutoring",
        "get_study_map",
        "get_tuition_bills",
        "get_student_status",
        "get_thesis_plan",
        "list_thesis_categories",
        "search_thesis_base",
        "get_thesis_detail",
        "get_graduation_documents",
        "get_graduation_document_download_link",
        "get_teaching_evaluations",
        "get_seminar_room_availability",
        "preview_seminar_room_booking",
        "book_seminar_room",
        "list_service_application_templates",
        "get_service_application_template",
        "list_my_service_applications",
        "export_todos_to_ics",
        "export_timetable_to_ics",
    }
    withdrawn = {
        "get_discussion_topic", "get_graduation_document_download_link",
        "book_seminar_room", "get_teaching_evaluations", "search_thesis_base",
    }
    assert len(expected) == 67
    assert expected - withdrawn == set(by_name.keys())
    assert len(by_name) == 62

    for export_tool in ("export_my_timetable_to_ics", "export_todos_to_ics", "export_timetable_to_ics"):
        ann = by_name[export_tool].annotations
        assert ann is not None
        assert ann.destructive_hint is True
        assert ann.read_only_hint is False

    for destructive_tool in ("get_changes",):
        ann = by_name[destructive_tool].annotations
        assert ann is not None
        assert ann.read_only_hint is False
        assert ann.destructive_hint is True
    for read_tool in (
        "get_course_attendance",
        "get_seminar_room_availability",
        "get_course_learning_analytics",
        "list_discussion_topics",
        "get_thesis_detail",
    ):
        ann = by_name[read_tool].annotations
        assert ann is not None
        assert ann.read_only_hint is True
        assert ann.destructive_hint is False

    # Unauthenticated tool call must set is_error=True and omit structured_content.
    res = asyncio.run(server.call_tool("list_semesters", {}))
    assert res.is_error is True
    assert res.structured_content is None
    res_payload = _tool_payload(res)
    assert res_payload["ok"] is False
    assert res_payload["error"]["code"] == "not_authenticated"

    # get_capabilities must list all registered tools cleanly and must not leak local filesystem paths
    cap = asyncio.run(server.call_tool("get_capabilities", {}))
    assert cap.is_error is False
    cap_data = _tool_payload(cap)
    assert "session_file" not in cap_data.get("auth", {})
    enumerated = (
        {"get_capabilities"}
        | set(cap_data.get("public_tools", []))
        | set(cap_data.get("authenticated_tools", []))
    )
    assert enumerated == expected - withdrawn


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
