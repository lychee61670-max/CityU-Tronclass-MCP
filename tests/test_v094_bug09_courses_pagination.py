"""Regression tests for Issue #14 BUG-09: list_courses pagination."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import (
    COURSES_PAGE_SIZE,
    MAX_COURSES_PAGES,
    TronClassClient,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="session",
                    value="tc-token",
                    domain="tronclass.cityu.edu.mo",
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _course(course_id: int) -> dict[str, Any]:
    return {"id": course_id, "name": f"Course {course_id}", "code": f"C{course_id:03d}"}


def _make_client(handler: httpx.MockTransport) -> TronClassClient:
    return TronClassClient(TronClassHttpClient(_seed_vault(), rpm=6000, transport=handler))


def test_bug09_list_courses_fetches_all_declared_pages_with_explicit_params(
    isolated_env: Path,
) -> None:
    calls: list[dict[str, str]] = []
    pages = {
        1: [_course(index) for index in range(1, 11)],
        2: [_course(index) for index in range(11, 21)],
        3: [_course(index) for index in range(21, 26)],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        params = dict(request.url.params)
        calls.append(params)
        page = int(params["page"])
        return httpx.Response(
            200,
            json={
                "page": page,
                "page_size": 10,
                "pages": 3,
                "total": 25,
                "courses": pages[page],
            },
        )

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses(status="ongoing", semester_id=2026)

    assert [call["page"] for call in calls] == ["1", "2", "3"]
    assert len(calls) == 3
    for call in calls:
        assert int(call["page_size"]) == COURSES_PAGE_SIZE
        assert 1 <= int(call["page_size"]) <= 100
        assert json.loads(call["conditions"]) == {
            "status": "ongoing",
            "semester_id": 2026,
        }
    assert list(result) == ["ok", "source_url", "fetched_at", "count", "complete", "courses"]
    assert result["complete"] is True
    assert result["ok"] is True
    assert result["count"] == 25
    assert [course["id"] for course in result["courses"]] == list(range(1, 26))


def test_bug09_list_courses_uses_total_pages_field_and_string_values(
    isolated_env: Path,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        page = int(request.url.params["page"])
        calls.append(str(page))
        if page == 1:
            return httpx.Response(
                200,
                json={"total_pages": "2", "total": "3", "courses": [_course(1), _course(2)]},
            )
        return httpx.Response(200, json={"total_pages": 2, "total": 3, "courses": [_course(3)]})

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses()

    assert calls == ["1", "2"]
    assert result["count"] == 3
    assert [course["id"] for course in result["courses"]] == [1, 2, 3]


def test_bug09_list_courses_uses_total_and_page_size_when_pages_missing(
    isolated_env: Path,
) -> None:
    calls: list[str] = []
    pages = {
        1: [_course(index) for index in range(1, 11)],
        2: [_course(index) for index in range(11, 21)],
        3: [_course(index) for index in range(21, 26)],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        page = int(request.url.params["page"])
        calls.append(str(page))
        return httpx.Response(
            200,
            json={"page": page, "page_size": 10, "total": 25, "courses": pages[page]},
        )

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses()

    assert calls == ["1", "2", "3"]
    assert result["count"] == 25
    assert [course["id"] for course in result["courses"]] == list(range(1, 26))


def test_bug09_list_courses_total_fallback_without_echoed_page_size(
    isolated_env: Path,
) -> None:
    calls: list[str] = []
    pages = {
        1: [_course(index) for index in range(1, 11)],
        2: [_course(index) for index in range(11, 21)],
        3: [_course(index) for index in range(21, 26)],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        page = int(request.url.params["page"])
        calls.append(str(page))
        return httpx.Response(200, json={"total": 25, "courses": pages[page]})

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses()

    assert calls == ["1", "2", "3"]
    assert result["count"] == 25


@pytest.mark.parametrize(
    "payload",
    [
        {"courses": [_course(1), _course(2)]},
        {"pages": 1, "total": 2, "page_size": 100, "courses": [_course(1), _course(2)]},
        {"total": 2, "page_size": 100, "courses": [_course(1), _course(2)]},
        {"total": 2, "courses": [_course(1), _course(2)]},
        {"pages": 0, "courses": [_course(1)]},
        {"pages": True, "courses": [_course(1)]},
    ],
)
def test_bug09_list_courses_single_page_or_unpaginated_makes_one_request(
    isolated_env: Path,
    payload: dict[str, Any],
) -> None:
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        request_count += 1
        return httpx.Response(200, json=payload)

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses()

    assert request_count == 1
    assert result["count"] == len(payload["courses"])


def test_bug09_list_courses_dedupes_by_id_preserving_order(
    isolated_env: Path,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        page = int(request.url.params["page"])
        if page == 1:
            return httpx.Response(
                200,
                json={"pages": 3, "courses": [_course(3), _course(1), _course(3), _course(2)]},
            )
        if page == 2:
            return httpx.Response(
                200,
                json={"pages": 3, "courses": [_course(2), _course(4), _course(1)]},
            )
        return httpx.Response(
            200,
            json={"pages": 3, "courses": [_course(5), _course(4), _course(6)]},
        )

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses()

    assert [course["id"] for course in result["courses"]] == [3, 1, 2, 4, 5, 6]
    assert result["count"] == 6


def test_bug09_list_courses_stops_when_upstream_ignores_page(
    isolated_env: Path,
) -> None:
    calls: list[str] = []
    page_one = [_course(1), _course(2), _course(3)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        page = request.url.params["page"]
        calls.append(page)
        return httpx.Response(
            200,
            json={"page": 1, "pages": 5, "total": 15, "courses": page_one},
        )

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses()

    assert calls == ["1", "2"]
    assert result["count"] == 3
    assert [course["id"] for course in result["courses"]] == [1, 2, 3]


def test_bug09_list_courses_stops_when_repeated_page_has_modified_payload(
    isolated_env: Path,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        page = request.url.params["page"]
        calls.append(page)
        return httpx.Response(
            200,
            json={
                "pages": 4,
                "courses": [{"id": 1, "name": "Course 1", "generated": page}],
            },
        )

    tc = _make_client(httpx.MockTransport(handler))
    result = tc.list_courses()

    assert calls == ["1", "2"]
    assert result["count"] == 1


def test_bug09_list_courses_rejects_absurd_declared_page_count(
    isolated_env: Path,
) -> None:
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        request_count += 1
        return httpx.Response(
            200,
            json={"pages": MAX_COURSES_PAGES + 1, "courses": [_course(1)]},
        )

    tc = _make_client(httpx.MockTransport(handler))
    with pytest.raises(AppError) as err:
        tc.list_courses()

    assert err.value.code == "unexpected_upstream_schema"
    assert request_count == 1


def test_bug09_list_courses_rejects_declared_total_over_item_cap(
    isolated_env: Path,
) -> None:
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        request_count += 1
        return httpx.Response(
            200,
            json={"total": 5001, "page_size": 100, "courses": [_course(1)]},
        )

    tc = _make_client(httpx.MockTransport(handler))
    with pytest.raises(AppError) as err:
        tc.list_courses()

    assert err.value.code == "unexpected_upstream_schema"
    assert request_count == 1


def test_bug09_list_courses_bounds_requested_page_size(isolated_env: Path) -> None:
    requested_sizes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        requested_sizes.append(request.url.params["page_size"])
        return httpx.Response(200, json={"courses": [_course(1)]})

    tc = _make_client(httpx.MockTransport(handler))
    tc.list_courses(page_size=9999)
    tc.list_courses(page_size=0)
    tc.list_courses(page_size=-5)

    assert requested_sizes == ["100", "1", "1"]


def test_bug09_list_courses_preserves_schema_error(isolated_env: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        return httpx.Response(200, json={"courses": "not-a-list"})

    tc = _make_client(httpx.MockTransport(handler))
    with pytest.raises(AppError) as err:
        tc.list_courses()

    assert err.value.code == "unexpected_upstream_schema"
