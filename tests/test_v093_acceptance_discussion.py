"""Acceptance regression tests for MCP discussion-topic pagination."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.vault import SessionVault


class _FakeTronClass:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def get_discussion_topic(
        self,
        topic_id: int,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> dict[str, Any]:
        call = {
            "topic_id": topic_id,
            "limit": limit,
            "offset": offset,
        }
        self.calls.append(call)
        return {
            "ok": True,
            "topic": {"id": topic_id, "title": "Pagination topic"},
            "offset": offset,
            "limit": limit,
            "has_more": offset == 0,
            "reply_count": 1,
            "replies": [{"id": offset + 1, "content": f"reply-{offset + 1}"}],
        }


def _build_server() -> tuple[Any, _FakeTronClass]:
    paths = resolve_paths()
    fake_tronclass = _FakeTronClass()
    server = server_mod.build_server(
        paths=paths,
        vault=SessionVault(paths),
        tronclass=fake_tronclass,  # type: ignore[arg-type]
        allow_local_download_server=False,
    )
    return server, fake_tronclass


def test_acceptance_discussion_topic_schema_exposes_offset() -> None:
    server, _fake_tronclass = _build_server()
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    tool = tools["get_discussion_topic"]
    schema = tool.input_schema
    offset_schema = schema["properties"]["offset"]

    assert offset_schema["type"] == "integer"
    assert offset_schema["minimum"] == 0
    assert offset_schema["default"] == 0
    assert offset_schema["description"]
    assert "offset" not in schema.get("required", [])
    assert schema["properties"]["limit"]["maximum"] == 200
    assert "offset" in (tool.description or "")
    assert "has_more" in (tool.description or "")


def test_acceptance_discussion_topic_call_tool_forwards_offset() -> None:
    server, fake_tronclass = _build_server()

    first = asyncio.run(server.call_tool("get_discussion_topic", {"topic_id": 77}))
    assert first.is_error is False
    assert first.structured_content is not None
    assert first.structured_content["offset"] == 0
    assert first.structured_content["limit"] == 100
    assert first.structured_content["has_more"] is True

    second = asyncio.run(
        server.call_tool(
            "get_discussion_topic",
            {"topic_id": 77, "limit": 2, "offset": 4},
        )
    )
    assert second.is_error is False
    assert second.structured_content is not None
    assert second.structured_content["offset"] == 4
    assert second.structured_content["limit"] == 2
    assert second.structured_content["has_more"] is False
    assert second.structured_content["replies"] == [{"id": 5, "content": "reply-5"}]

    assert fake_tronclass.calls == [
        {"topic_id": 77, "limit": 100, "offset": 0},
        {"topic_id": 77, "limit": 2, "offset": 4},
    ]


def test_acceptance_discussion_topic_call_tool_rejects_negative_offset() -> None:
    server, fake_tronclass = _build_server()

    with pytest.raises(ToolError, match="greater than or equal to 0"):
        asyncio.run(
            server.call_tool(
                "get_discussion_topic",
                {"topic_id": 77, "offset": -1},
            )
        )

    assert fake_tronclass.calls == []
