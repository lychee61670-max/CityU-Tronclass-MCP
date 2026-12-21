"""Regression tests for Issue #14 BUG-27, BUG-28, and BUG-29."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import (
    TronClassClient,
    _declared_page_count,
    _extract_global_user_id,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

HOME_HTML = (
    "<html><body><script>"
    "globalData = { user: { id: 85584 } };"
    "</script></body></html>"
)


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


def _make_client(handler: Any) -> TronClassClient:
    return TronClassClient(
        TronClassHttpClient(
            _seed_vault(),
            rpm=6000,
            transport=httpx.MockTransport(handler),
        )
    )


def _bulletins(count: int, offset: int = 0) -> list[dict[str, Any]]:
    return [
        {"id": index, "title": f"Bulletin {index}"}
        for index in range(offset, offset + count)
    ]


def _announcements_client(payloads: dict[int, dict[str, Any]]) -> tuple[TronClassClient, list[dict[str, str]]]:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/org-bulletin/bulletins":
            return httpx.Response(404)
        params = dict(request.url.params)
        calls.append(params)
        page = int(params["page"])
        return httpx.Response(200, json=payloads.get(page, {"bulletins": []}))

    return _make_client(handler), calls


def test_bug27_announcements_prefers_pages_over_requested_page_size() -> None:
    tc, calls = _announcements_client(
        {
            1: {
                "page": 1,
                "page_size": 20,
                "pages": 2,
                "total": 35,
                "bulletins": _bulletins(20),
            },
        }
    )
    result = tc.list_announcements(course_id=0, page=1, page_size=50)

    assert calls[0]["page_size"] == "50"
    assert result["count"] == 20
    assert result["has_more"] is True


def test_bug27_announcements_prefers_total_pages_and_handles_last_page() -> None:
    tc, _ = _announcements_client(
        {
            1: {
                "total_pages": "2",
                "total": "35",
                "page_size": "20",
                "bulletins": _bulletins(20),
            },
            2: {
                "total_pages": "2",
                "total": "35",
                "page_size": "20",
                "bulletins": _bulletins(15, offset=20),
            },
        }
    )

    first = tc.list_announcements(course_id=0, page=1, page_size=50)
    second = tc.list_announcements(course_id=0, page=2, page_size=50)

    assert first["has_more"] is True
    assert second["has_more"] is False


@pytest.mark.parametrize(
    ("payload", "expected_has_more"),
    [
        (
            {
                "page_size": 20,
                "total": 35,
                "bulletins": _bulletins(20),
            },
            True,
        ),
        (
            {
                "page_size": "20",
                "total": "35",
                "bulletins": _bulletins(15, offset=20),
            },
            False,
        ),
        (
            {
                "total": "35",
                "bulletins": _bulletins(20),
            },
            True,
        ),
        (
            {
                "total": True,
                "bulletins": _bulletins(2),
            },
            True,
        ),
        (
            {
                "total": False,
                "bulletins": _bulletins(2),
            },
            True,
        ),
    ],
)
def test_bug27_announcements_uses_effective_page_size_and_parses_total(
    payload: dict[str, Any],
    expected_has_more: bool,
) -> None:
    page = 2 if payload.get("bulletins", [{}])[0].get("id") == 20 else 1
    tc, _ = _announcements_client({page: payload})
    result = tc.list_announcements(
        course_id=0,
        page=page,
        page_size=1 if isinstance(payload.get("total"), bool) else 50,
    )

    assert result["has_more"] is expected_has_more


def test_bug27_announcements_without_total_uses_echoed_page_size() -> None:
    tc, _ = _announcements_client(
        {
            1: {
                "page_size": 20,
                "bulletins": _bulletins(20),
            }
        }
    )
    result = tc.list_announcements(course_id=0, page=1, page_size=50)

    assert result["has_more"] is True


@pytest.mark.parametrize(
    ("payload", "kwargs", "expected"),
    [
        ({"total": 4, "page_size": 2}, {}, 2),
        ({"total": "4", "page_size": "2"}, {}, 2),
        ({"total": "4", "pageSize": 2}, {}, 2),
        ({"pages": 1, "total": 4, "page_size": 2}, {}, 1),
        ({"total_pages": "3", "total": 4, "page_size": 2}, {}, 3),
        ({"pages": 0, "total": 4, "page_size": 2}, {}, 1),
        ({"pages": True, "total": 4, "page_size": 2}, {}, 1),
        ({"total": 4}, {"requested_page_size": 2}, 2),
        ({"total": 4}, {"requested_page_size": 100, "page_records": [{}, {}]}, 2),
        ({"total": True, "page_size": 2}, {}, 1),
        ({"total": "abc", "page_size": 2}, {}, 1),
        ({"total": 0, "page_size": 2}, {}, 1),
        ({}, {}, 1),
    ],
)
def test_bug28_declared_page_count_falls_back_to_total_and_page_size(
    payload: dict[str, Any],
    kwargs: dict[str, Any],
    expected: int,
) -> None:
    assert _declared_page_count(payload, **kwargs) == expected


def _record(rollcall_id: int, status: str, student_status: str) -> dict[str, Any]:
    return {
        "rollcall_id": rollcall_id,
        "student_rollcall_id": rollcall_id + 1000,
        "title": f"Session {rollcall_id}",
        "rollcall_time": f"2026-09-{rollcall_id:02d}T02:00:00Z",
        "status": status,
        "student_status": student_status,
        "scored": True,
    }


def test_bug28_attendance_paginates_total_page_size_without_pages() -> None:
    requests: list[tuple[str | None, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/":
            return httpx.Response(200, text=HOME_HTML)
        if path == "/api/course/49190/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 4})
        if path == "/api/course/49190/rollcall/setting":
            return httpx.Response(200, json={})
        if path == "/api/course/49190/student/85584/rollcalls":
            page = request.url.params.get("page")
            requests.append((page, request.url.params.get("page_size")))
            if page == "1":
                return httpx.Response(
                    200,
                    json={
                        "total": "4",
                        "page_size": "2",
                        "rollcalls": [
                            _record(1, "on_call_fine", "on_call"),
                            _record(2, "on_call_fine", "on_call"),
                        ],
                    },
                )
            if page == "2":
                return httpx.Response(
                    200,
                    json={
                        "total": "4",
                        "page_size": "2",
                        "rollcalls": [
                            _record(3, "absent", "absent"),
                            _record(4, "absent", "absent"),
                        ],
                    },
                )
        return httpx.Response(404)

    tc = _make_client(handler)
    result = tc.get_course_attendance(49190)

    assert requests == [("1", "100"), ("2", "100")]
    assert result["total_record_count"] == 4
    assert result["absent_count"] == 2
    assert result["attendance_rate"] == 50.0


def test_bug28_attendance_infers_effective_page_size_from_returned_records() -> None:
    requests: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/":
            return httpx.Response(200, text=HOME_HTML)
        if path == "/api/course/49190/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 4})
        if path == "/api/course/49190/rollcall/setting":
            return httpx.Response(200, json={})
        if path == "/api/course/49190/student/85584/rollcalls":
            page = request.url.params.get("page")
            requests.append(page)
            if page == "1":
                return httpx.Response(
                    200,
                    json={
                        "total": 4,
                        "rollcalls": [
                            _record(1, "on_call_fine", "on_call"),
                            _record(2, "on_call_fine", "on_call"),
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "total": 4,
                    "rollcalls": [
                        _record(3, "absent", "absent"),
                        _record(4, "absent", "absent"),
                    ],
                },
            )
        return httpx.Response(404)

    tc = _make_client(handler)
    result = tc.get_course_attendance(49190)

    assert requests == ["1", "2"]
    assert result["total_record_count"] == 4
    assert result["attendance_rate"] == 50.0


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (
            "<script>globalData = { user: {} };</script>"
            "<script>globalData = { user: { id: 123 } };</script>",
            (True, "123"),
        ),
        (
            "<script>globalData = { user: null };</script>"
            "<script>globalData = { user: { id: '456' } };</script>",
            (True, "456"),
        ),
        (
            "<script>globalData = { user: { id: 0 } };</script>"
            "<script>globalData = { user: { id: 789 } };</script>",
            (True, "789"),
        ),
        (
            "<script>globalData = { user: {} };</script>"
            "<script>globalData = { user: { id: 'abc' } };</script>",
            (True, None),
        ),
        (
            "<script>globalData = { user: {} };</script>"
            "<script>var other = { user: { id: 999 } };</script>",
            (True, None),
        ),
    ],
)
def test_bug29_extract_global_user_id_continues_past_placeholder(
    html: str,
    expected: tuple[bool, str | None],
) -> None:
    assert _extract_global_user_id(html) == expected


def test_bug29_internal_user_id_uses_later_real_global_data() -> None:
    html = (
        "<html><body>"
        "<script>globalData = { user: {} };</script>"
        "<script>globalData = { user: { id: 85584 } };</script>"
        "</body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=html)
        return httpx.Response(404)

    tc = _make_client(handler)
    assert tc._get_internal_user_id(refresh=True) == "85584"


def test_bug29_placeholder_only_still_reports_not_authenticated() -> None:
    html = "<html><body><script>globalData = { user: {} };</script></body></html>"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=html)
        return httpx.Response(404)

    tc = _make_client(handler)
    with pytest.raises(AppError) as err:
        tc._get_internal_user_id(refresh=True)
    assert err.value.code == "not_authenticated"
