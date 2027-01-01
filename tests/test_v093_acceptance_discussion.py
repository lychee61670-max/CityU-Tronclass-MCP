"""Retained parameter validation and pagination with no externally registered topic reader."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from retained.fixtures import AdapterFixture

from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.vault import SessionVault


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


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
    live = server_mod.build_server(paths=paths, vault=SessionVault(paths), tronclass=fake_tronclass)
    assert "get_discussion_topic" not in {t.name for t in asyncio.run(live.list_tools())}
    server = AdapterFixture(vault=SessionVault(paths), tronclass=fake_tronclass)
    return server, fake_tronclass


def test_retained_discussion_topic_schema_exposes_offset() -> None:
    server, _fake_tronclass = _build_server()
    tool = server.adapters["get_discussion_topic"]
    schema = tool.parameters
    offset_schema = schema["properties"]["offset"]

    assert offset_schema["type"] == "integer"
    assert offset_schema["minimum"] == 0
    assert offset_schema["default"] == 0
    assert offset_schema["description"]
    assert "offset" not in schema.get("required", [])
    assert schema["properties"]["limit"]["maximum"] == 200
    assert "offset" in (tool.description or "")
    assert "has_more" in (tool.description or "")


def test_retained_discussion_topic_call_tool_forwards_offset() -> None:
    server, fake_tronclass = _build_server()

    first = asyncio.run(server.invoke("get_discussion_topic", {"topic_id": 77}))
    assert first.is_error is False
    first_payload = _tool_payload(first)
    assert first_payload["offset"] == 0
    assert first_payload["limit"] == 100
    assert first_payload["has_more"] is True

    second = asyncio.run(
        server.invoke(
            "get_discussion_topic",
            {"topic_id": 77, "limit": 2, "offset": 4},
        )
    )
    assert second.is_error is False
    second_payload = _tool_payload(second)
    assert second_payload["offset"] == 4
    assert second_payload["limit"] == 2
    assert second_payload["has_more"] is False
    assert second_payload["replies"] == [{"id": 5, "content": "reply-5"}]

    assert fake_tronclass.calls == [
        {"topic_id": 77, "limit": 100, "offset": 0},
        {"topic_id": 77, "limit": 2, "offset": 4},
    ]


def test_retained_discussion_topic_call_tool_rejects_negative_offset() -> None:
    server, fake_tronclass = _build_server()

    with pytest.raises(ToolError, match="greater than or equal to 0"):
        asyncio.run(
            server.invoke(
                "get_discussion_topic",
                {"topic_id": 77, "offset": -1},
            )
        )

    assert fake_tronclass.calls == []
