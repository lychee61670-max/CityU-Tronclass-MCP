"""Regression tests for Issue #13 P2-02 MCP vs backend limit alignment."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from retained.clients import TronClassClient
from retained.fixtures import AdapterFixture

from cityu_tronclass_mcp import config, library_public, registry_public
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.vault import SessionVault


class _FakeTronClass:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def list_announcements(
        self,
        *,
        course_id: int = 0,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        call = {
            "tool": "list_announcements",
            "course_id": course_id,
            "page": page,
            "page_size": page_size,
        }
        self.calls.append(call)
        return {"ok": True, **call}

    def list_discussion_topics(
        self,
        course_id: int,
        category_id: int,
        *,
        page: int = 1,
        page_size: int = 20,
        keyword: str = "",
    ) -> dict[str, Any]:
        call = {
            "tool": "list_discussion_topics",
            "course_id": course_id,
            "category_id": category_id,
            "page": page,
            "page_size": page_size,
            "keyword": keyword,
        }
        self.calls.append(call)
        return {"ok": True, **call}


class _StubTronClassHttp:
    def __init__(self, payloads: dict[str, dict[str, Any]]) -> None:
        self.payloads = payloads
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], str]:
        self.calls.append((path, dict(params or {})))
        return self.payloads[path], f"https://tronclass.cityu.edu.mo{path}"


def test_p2_02_mcp_tool_schema_limits_match_backend_caps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool_limits = {
        ("list_announcements", "page_size"): (50, 51),
        ("list_discussion_topics", "page_size"): (50, 51),
        ("search_library_catalog", "limit"): (30, 31),
        ("list_registry_notices", "page_size"): (30, 31),
    }
    aligned_limits = {
        ("list_course_assignments", "page_size"): 100,
        ("get_discussion_topic", "limit"): 200,
        ("list_library_announcements", "limit"): 50,
        ("search_thesis_base", "limit"): 50,
    }

    library_calls: list[dict[str, Any]] = []
    registry_calls: list[dict[str, Any]] = []

    def fake_search_library_catalog(
        query: str,
        *,
        scope: str = "all",
        limit: int = 10,
        offset: int = 0,
    ) -> dict[str, Any]:
        call = {"query": query, "scope": scope, "limit": limit, "offset": offset}
        library_calls.append(call)
        return {"ok": True, **call}

    def fake_list_registry_notices(
        *,
        keyword: str = "",
        language: str = "zh",
        page: int = 1,
        page_size: int = 10,
    ) -> dict[str, Any]:
        call = {
            "keyword": keyword,
            "language": language,
            "page": page,
            "page_size": page_size,
        }
        registry_calls.append(call)
        return {"ok": True, **call}

    monkeypatch.setattr(
        server_mod._library,
        "search_library_catalog",
        fake_search_library_catalog,
    )
    monkeypatch.setattr(
        server_mod._registry,
        "list_registry_notices",
        fake_list_registry_notices,
    )

    fake_tronclass = _FakeTronClass()
    paths = config.resolve_paths()
    server = server_mod.build_server(
        paths=paths,
        vault=SessionVault(paths),
        tronclass=fake_tronclass,  # type: ignore[arg-type]
        allow_local_download_server=False,
    )
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}

    for (tool_name, property_name), (maximum, _over_maximum) in tool_limits.items():
        prop = tools[tool_name].input_schema["properties"][property_name]
        assert prop["maximum"] == maximum
        assert prop["minimum"] == 1
        assert prop["description"]

    offline = AdapterFixture(tronclass=fake_tronclass)
    for (tool_name, property_name), maximum in aligned_limits.items():
        if tool_name in {"get_discussion_topic", "search_thesis_base"}:
            assert tool_name not in tools
            prop = offline.adapters[tool_name].parameters["properties"][property_name]
        else:
            prop = tools[tool_name].input_schema["properties"][property_name]
        assert prop["maximum"] == maximum

    max_calls = [
        ("list_announcements", {"course_id": 0, "page_size": 50}),
        (
            "list_discussion_topics",
            {"course_id": 49190, "category_id": 42, "page_size": 50},
        ),
        ("search_library_catalog", {"query": "python", "limit": 30}),
        ("list_registry_notices", {"page_size": 30}),
    ]
    for tool_name, arguments in max_calls:
        result = asyncio.run(server.call_tool(tool_name, arguments))
        assert result.is_error is False

    assert fake_tronclass.calls == [
        {
            "tool": "list_announcements",
            "course_id": 0,
            "page": 1,
            "page_size": 50,
        },
        {
            "tool": "list_discussion_topics",
            "course_id": 49190,
            "category_id": 42,
            "page": 1,
            "page_size": 50,
            "keyword": "",
        },
    ]
    assert library_calls == [{"query": "python", "scope": "all", "limit": 30, "offset": 0}]
    assert registry_calls == [
        {
            "keyword": "",
            "language": "zh",
            "page": 1,
            "page_size": 30,
        }
    ]

    for (tool_name, property_name), (_maximum, over_maximum) in tool_limits.items():
        arguments: dict[str, Any] = {property_name: over_maximum}
        if tool_name == "list_discussion_topics":
            arguments.update({"course_id": 49190, "category_id": 42})
        if tool_name == "search_library_catalog":
            arguments["query"] = "python"
        with pytest.raises(ToolError, match=f"less than or equal to {over_maximum - 1}"):
            asyncio.run(server.call_tool(tool_name, arguments))


@pytest.mark.parametrize(
    ("requested_limit", "expected_limit"),
    [
        (0, 1),
        (7, 7),
        (30, 30),
        (50, 30),
        (999, 30),
    ],
)
def test_p2_02_search_library_catalog_reports_effective_limit(
    requested_limit: int,
    expected_limit: int,
) -> None:
    seen_limits: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_limits.append(request.url.params.get("limit"))
        return httpx.Response(
            200,
            json={"info": {"total": 0}, "docs": []},
        )

    result = library_public.search_library_catalog(
        "python",
        limit=requested_limit,
        offset=12,
        transport=httpx.MockTransport(handler),
    )

    assert seen_limits == [str(expected_limit)]
    assert result["limit"] == expected_limit
    assert result["offset"] == 12
    assert result["count"] == 0
    assert result["items"] == []


def test_p2_02_tronclass_backends_match_schema_hard_caps() -> None:
    stub_http = _StubTronClassHttp(
        {
            "/api/org-bulletin/bulletins": {"bulletins": [], "total": 0},
            "/api/forum/categories/42": {"result": {"topics": [], "pages": 1}},
            "/api/courses/49190/homework-activities": {"homework_activities": []},
            "/api/topics/77": {
                "id": 77,
                "title": "Topic",
                "reply_count": 0,
                "replies": [],
            },
        }
    )
    tc = TronClassClient(stub_http)  # type: ignore[arg-type]

    announcements = tc.list_announcements(course_id=0, page=1, page_size=100)
    assert announcements["page_size"] == 50
    assert stub_http.calls[-1] == (
        "/api/org-bulletin/bulletins",
        {"page": 1, "page_size": 50, "conditions": "{}"},
    )

    topics = tc.list_discussion_topics(49190, 42, page=1, page_size=100)
    assert topics["page_size"] == 50
    topics_path, topics_params = stub_http.calls[-1]
    assert topics_path == "/api/forum/categories/42"
    assert topics_params["page"] == 1
    assert topics_params["pageSize"] == 50
    assert topics_params["conditions"] == '{"topic_type": 0}'

    tc.list_course_assignments(49190, page=1, page_size=150)
    assert stub_http.calls[-1] == (
        "/api/courses/49190/homework-activities",
        {"page": 1, "page_size": 100},
    )

    detail = tc.get_discussion_topic(77, limit=999)
    assert detail["limit"] == 200
    assert stub_http.calls[-1][1]["limit"] == 200


@pytest.mark.parametrize(
    ("requested_page_size", "expected_page_size"),
    [
        (5, 5),
        (30, 30),
        (50, 30),
        (999, 30),
    ],
)
def test_p2_02_registry_backend_reports_clamped_page_size(
    requested_page_size: int,
    expected_page_size: int,
) -> None:
    seen_page_sizes: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_page_sizes.append(request.url.params.get("per_page"))
        return httpx.Response(
            200,
            json=[],
            headers={"X-WP-Total": "0", "X-WP-TotalPages": "0"},
        )

    result = registry_public.list_registry_notices(
        page=1,
        page_size=requested_page_size,
        transport=httpx.MockTransport(handler),
    )

    assert seen_page_sizes == [str(expected_page_size)]
    assert result["page_size"] == expected_page_size
    assert result["count"] == 0
