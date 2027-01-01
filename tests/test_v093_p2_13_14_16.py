"""Regression tests for Issue #13 P2-13, P2-14, and P2-16."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from retained.clients import TronClassClient

from cityu_tronclass_mcp.attendance import build_course_attendance
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import _extract_global_user_id
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

_OMIT = object()

HOMEPAGE_HTML = """
<html><body><script>
globalData = { user: { id: 85584 }, dept: { id: 11 } };
</script></body></html>
"""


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


def _record(
    rollcall_id: int,
    status: str,
    student_status: Any = _OMIT,
    *,
    scored: bool = True,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "rollcall_id": rollcall_id,
        "student_rollcall_id": rollcall_id + 1000,
        "title": f"Session {rollcall_id}",
        "rollcall_time": f"2026-09-{rollcall_id:02d}T02:00:00Z",
        "status": status,
        "scored": scored,
    }
    if student_status is not _OMIT:
        record["student_status"] = student_status
    return record


def test_p2_13_attendance_paginates_all_declared_pages_and_dedupes(
    isolated_env: Path,
) -> None:
    requests: list[tuple[str | None, str | None]] = []
    page_one = [
        _record(1, "on_call_fine", "on_call"),
        _record(2, "absent", "absent"),
    ]
    page_two = [
        _record(2, "absent", "absent"),
        _record(3, "on_call_fine", "on_call"),
        _record(4, "on_call_fine", "on_call"),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/":
            return httpx.Response(200, text=HOMEPAGE_HTML)
        if path == "/api/course/49190/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 0})
        if path == "/api/course/49190/rollcall/setting":
            return httpx.Response(200, json={})
        if path == "/api/course/49190/student/85584/rollcalls":
            page = request.url.params.get("page")
            requests.append((page, request.url.params.get("page_size")))
            if page == "1":
                return httpx.Response(200, json={"pages": 2, "rollcalls": page_one})
            if page == "2":
                return httpx.Response(200, json={"pages": 2, "rollcalls": page_two})
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    result = tc.get_course_attendance(49190)

    assert requests == [("1", "100"), ("2", "100")]
    assert result["total_record_count"] == 4
    assert result["scored_record_count"] == 4
    assert result["absent_count"] == 1
    assert result["attendance_rate"] == 75.0


def test_p2_13_attendance_page_size_is_bounded(isolated_env: Path) -> None:
    requested_sizes: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/":
            return httpx.Response(200, text=HOMEPAGE_HTML)
        if path == "/api/course/1/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 0})
        if path == "/api/course/1/rollcall/setting":
            return httpx.Response(200, json={})
        if path == "/api/course/1/student/85584/rollcalls":
            requested_sizes.append(request.url.params.get("page_size"))
            return httpx.Response(
                200,
                json={
                    "pages": "1",
                    "rollcalls": [_record(1, "on_call_fine", "on_call")],
                },
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    tc.get_course_attendance(1, page_size=9999)
    tc.get_course_attendance(1, page_size=0)
    assert requested_sizes == ["100", "1"]


def test_p2_13_attendance_rejects_absurd_page_count(isolated_env: Path) -> None:
    record_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal record_requests
        path = request.url.path
        if path == "/":
            return httpx.Response(200, text=HOMEPAGE_HTML)
        if path == "/api/course/2/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 0})
        if path == "/api/course/2/rollcall/setting":
            return httpx.Response(200, json={})
        if path == "/api/course/2/student/85584/rollcalls":
            record_requests += 1
            return httpx.Response(200, json={"pages": 1001, "rollcalls": []})
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    with pytest.raises(AppError) as err:
        tc.get_course_attendance(2)
    assert err.value.code == "unexpected_upstream_schema"
    assert record_requests == 1


def test_p2_13_discussion_topic_offset_and_has_more(isolated_env: Path) -> None:
    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/topics/77":
            return httpx.Response(404)
        params = dict(request.url.params)
        calls.append(params)
        offset = int(params.get("offset", "0"))
        limit = int(params.get("limit", "100"))
        if offset == 2:
            payload = {
                "id": 77,
                "title": "Topic",
                "reply_count": 3,
                "replies": [{"id": 103, "content": "third"}],
            }
        elif limit == 200:
            payload = {"id": 77, "title": "Topic", "reply_count": 0, "replies": []}
        else:
            payload = {
                "id": 77,
                "title": "Topic",
                "reply_count": 3,
                "replies": [{"id": 101, "content": "first"}],
            }
        return httpx.Response(200, json=payload)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )

    first = tc.get_discussion_topic(77)
    assert first["offset"] == 0
    assert first["limit"] == 100
    assert first["has_more"] is True
    assert first["reply_count"] == 1

    second = tc.get_discussion_topic(77, offset=2, limit=1)
    assert second["offset"] == 2
    assert second["limit"] == 1
    assert second["has_more"] is False
    assert second["reply_count"] == 1

    clamped = tc.get_discussion_topic(77, offset=-5, limit=999)
    assert clamped["offset"] == 0
    assert clamped["limit"] == 200
    assert clamped["has_more"] is False

    assert calls[0]["offset"] == "0"
    assert calls[0]["limit"] == "100"
    assert calls[1]["offset"] == "2"
    assert calls[1]["limit"] == "1"
    assert calls[2]["offset"] == "0"
    assert calls[2]["limit"] == "200"


@pytest.mark.parametrize(
    ("topic_id", "limit", "payload", "expected_has_more"),
    [
        (
            1,
            1,
            {
                "id": 1,
                "title": "Explicit false",
                "reply_count": 5,
                "has_more": False,
                "replies": [{"id": 11, "content": "one"}],
            },
            False,
        ),
        (
            2,
            100,
            {
                "id": 2,
                "title": "Explicit true",
                "reply_count": 1,
                "has_more": True,
                "replies": [{"id": 21, "content": "one"}],
            },
            True,
        ),
        (
            3,
            2,
            {
                "id": 3,
                "title": "Fallback full page",
                "replies": [
                    {"id": 31, "content": "one"},
                    {"id": 32, "content": "two"},
                ],
            },
            True,
        ),
        (
            4,
            2,
            {
                "id": 4,
                "title": "Fallback short page",
                "replies": [{"id": 41, "content": "one"}],
            },
            False,
        ),
        (
            5,
            2,
            {
                "id": 5,
                "title": "Invalid count fallback",
                "reply_count": "unknown",
                "replies": [{"id": 51, "content": "one"}],
            },
            False,
        ),
    ],
)
def test_p2_13_discussion_has_more_variants(
    isolated_env: Path,
    topic_id: int,
    limit: int,
    payload: dict[str, Any],
    expected_has_more: bool,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/topics/{topic_id}":
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    result = tc.get_discussion_topic(topic_id, limit=limit)
    assert result["has_more"] is expected_has_more


def test_p2_14_mixed_student_status_and_status_records_are_counted_per_record() -> None:
    records = [
        _record(1, "absent", "absent"),
        _record(2, "absent", ""),
        _record(3, "absent"),
        _record(4, "on_call_fine", "on_call"),
        _record(5, "on_call_fine", "on_call"),
    ]
    result = build_course_attendance({}, {}, records)

    assert result["denominator"] == 5
    assert result["absent_count"] == 3
    assert result["attendance_rate"] == 40.0
    assert result["attendance_rate_display"] == "40.0%"
    assert result["counts"]["by_student_status"] == {
        "on_call": 2,
        "on_leave": 0,
        "absent": 3,
    }
    assert result["counts"]["by_status"]["absent"] == 3


def test_p2_14_status_only_groups_and_explicit_student_status_precedence() -> None:
    records = [
        _record(1, "on_personal_leave"),
        _record(2, "on_call_arrive_late", None),
        _record(3, "on_call_fine", "   "),
        _record(4, "on_call_fine", "absent"),
        _record(5, "on_call_fine", "on_call"),
    ]
    result = build_course_attendance({}, {}, records)

    assert result["counts"]["by_student_status"] == {
        "on_call": 3,
        "on_leave": 1,
        "absent": 1,
    }
    assert result["absent_count"] == 1
    assert result["attendance_rate"] == 80.0


def test_p2_14_absent_bonus_still_uses_status_counts_when_groups_mixed() -> None:
    records = [
        _record(1, "on_sick_leave"),
        _record(2, "on_sick_leave", ""),
        _record(3, "on_call_fine"),
        _record(4, "absent"),
        _record(5, "absent", "absent"),
    ]
    result = build_course_attendance(
        {"rollcall_count": 5},
        {"on_sick_leave_as_absence": 2},
        records,
    )

    assert result["counts"]["by_student_status"] == {
        "on_call": 1,
        "on_leave": 2,
        "absent": 2,
    }
    assert result["absent_count"] == 2
    assert result["absent_bonus"] == 1
    assert result["effective_absent_count"] == 3
    assert result["attendance_rate"] == 40.0


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<script>// globalData = { user: { id: 999 } };</script>", (False, None)),
        (
            '<script>/* } "globalData = { user: { id: 999 } }"; */</script>',
            (False, None),
        ),
        (
            '<script>const marker = "globalData = { user: { id: 999 } }";</script>',
            (False, None),
        ),
        (
            "<script>// fake\n/* fake } */\nglobalData = { user: { id: 123 } };</script>",
            (True, "123"),
        ),
        (
            '<script>globalData = { // fake }\n user: { /* "}" */ id: 123 } };</script>',
            (True, "123"),
        ),
        (
            "<script>globalData = { user: { id: 123 // trailing }\n } };</script>",
            (True, "123"),
        ),
    ],
)
def test_p2_16_comments_and_strings_do_not_create_fake_assignments(
    html: str,
    expected: tuple[bool, str | None],
) -> None:
    assert _extract_global_user_id(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (
            "<script>my_globalData = { user: { id: 999 } };</script>",
            (False, None),
        ),
        (
            "<script>globalData2 = { user: { id: 999 } };</script>",
            (False, None),
        ),
        (
            "<script>window.globalData2 = { user: { id: 999 } };</script>",
            (False, None),
        ),
        (
            "<script>const other = { globalData: { user: { id: 999 } } };</script>",
            (False, None),
        ),
        (
            "<script>window.globalData = { user: { id: 321 } };</script>",
            (True, "321"),
        ),
    ],
)
def test_p2_16_identifier_boundaries_are_respected(
    html: str,
    expected: tuple[bool, str | None],
) -> None:
    assert _extract_global_user_id(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        (
            """
            <script>
            globalData = {
              helper: build({ nested: { a: 1, b: [2, 3] }, other: 4 }),
              state: condition ? { left: 1 } : { right: 2 },
              user: { id: 123 }
            };
            </script>
            """,
            (True, "123"),
        ),
        (
            """
            <script>
            globalData = {
              ...(condition ? { a: 1, b: { c: 2 } } : {}),
              user: { meta: { id: 999 }, id: 456 }
            };
            </script>
            """,
            (True, "456"),
        ),
        (
            """
            <script>
            globalData = Object.assign({}, window.defaults, {
              user: Object.assign({}, baseUser, { id: "789" })
            });
            </script>
            """,
            (True, "789"),
        ),
        (
            """
            <script>
            globalData = { user: (condition ? { id: 741 } : { id: 852 }) };
            </script>
            """,
            (True, "741"),
        ),
        (
            """
            <script>
            globalData = {
              user: {
                profile: { id: 999 },
                id: 654
              },
              trailing: { id: 888 }
            };
            </script>
            """,
            (True, "654"),
        ),
    ],
)
def test_p2_16_nested_braces_and_composite_expressions(
    html: str,
    expected: tuple[bool, str | None],
) -> None:
    assert _extract_global_user_id(html) == expected


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ("<script>globalData = { user: {} };</script>", (True, None)),
        ("<script>globalData = { user: null };</script>", (True, None)),
        ("<script>globalData = { user: { id: 0 } };</script>", (True, None)),
        ("<script>globalData = { user: { id: 'abc' } };</script>", (True, None)),
        (
            "<script>globalData = { user: { profile: { id: 999 } } };</script>",
            (True, None),
        ),
    ],
)
def test_p2_16_present_user_without_valid_id_stays_distinguishable(
    html: str,
    expected: tuple[bool, str | None],
) -> None:
    assert _extract_global_user_id(html) == expected


def test_p2_16_client_does_not_clear_cache_on_commented_fake_assignment(
    isolated_env: Path,
) -> None:
    fake_html = "<html><script>// globalData = { user: {} };</script></html>"

    def fake_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=fake_html)
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(fake_handler))
    )
    tc._cached_internal_uid = (
        "85584",
        time.monotonic(),
        tc._session_cache_key(),
    )
    with pytest.raises(AppError) as err:
        tc._get_internal_user_id(refresh=True)
    assert err.value.code == "internal_user_id_not_found"
    assert tc._cached_internal_uid is not None

    compound_html = """
    <html><script>
    globalData = {
      helper: build({ nested: { a: 1, b: 2 } }),
      user: { id: 85584 }
    };
    </script></html>
    """

    def compound_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=compound_html)
        return httpx.Response(404)

    tc2 = TronClassClient(
        TronClassHttpClient(
            _seed_vault(),
            rpm=6000,
            transport=httpx.MockTransport(compound_handler),
        )
    )
    assert tc2._get_internal_user_id(refresh=True) == "85584"
