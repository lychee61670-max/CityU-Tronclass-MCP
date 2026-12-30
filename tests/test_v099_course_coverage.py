"""Exercise the actual course pagination reader before cross-system matching."""

from __future__ import annotations

import pytest
from test_v099_matching import Sources

from cityu_tronclass_mcp.course_matching import match_courses
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.tronclass import TronClassClient


def _compare(first, second=None, *, conflict=False):
    source = Sources()
    course = source.tc["courses"][0]
    rows = [course]
    if conflict:
        rows.append({**course, "name": "Other"})
    calls = []

    class Pages:
        def get_json(self, path, params):
            assert path == "/api/my-courses"
            page = params["page"]
            calls.append(page)
            if page == 1:
                return {"courses": rows, **first}, "fixture"
            assert page == 2 and second
            return {"courses": [{**course, "id": 102, "course_code": "OTHER"}], **second}, "fixture"

    result = match_courses(TronClassClient(Pages()), source, source)
    assert calls == ([1, 2] if second else [1])
    return result


@pytest.mark.parametrize(
    "metadata",
    [
        {"has_more": True},
        {"hasMore": "true"},
        {"page": 2, "pages": 1},
        {"page": False},
        {"pages": 0},
        {"pages": 1, "total_pages": 2},
        {"pages": 1, "pagination": {"totalPages": 2}},
        {"total_count": 2},
        {"totalCount": 2},
        {"total": 1, "meta": {"total": 4}},
        {"meta": "unreadable"},
        {"pagination": {"nextPage": 2}},
        {"truncated": True},
        {"pages": "9" * 4800},
        {"total": "9" * 4800},
        {"total": None},
        {"page_size": 1},
    ],
)
def test_incomplete_course_metadata_disallows_confirmation(metadata):
    result = _compare(metadata)
    assert result["partial"]
    assert result["sources"]["list_courses"]["status"] == "partial"
    assert result["selection_rows"][0]["status"] == "candidate"
    assert result["without_selection_link"] is None
    assert result["without_week_session_link"] is None


@pytest.mark.parametrize(
    "second",
    [
        {"page": 1},
        {"pages": 3, "total": 3},
        {"pages": 2, "total": 3},
        {"total_pages": 1},
        {"meta": {"page": 1}},
        {"has_more": True},
    ],
)
def test_changed_course_metadata_on_later_page_does_not_confirm(second):
    result = _compare({"page": 1, "pages": 2, "total": 2}, second)
    assert result["partial"]
    assert result["selection_rows"][0]["status"] == "candidate"


def test_conflicting_duplicate_course_is_retained_once_but_not_confirmed():
    result = _compare({"pages": 1}, conflict=True)
    assert result["partial"] and result["course_count"] == 1
    assert result["selection_rows"][0]["status"] == "candidate"


@pytest.mark.parametrize("error", [{"success": False}, {"error": "denied"}, {"ok": "false"}])
def test_rejected_course_listing_does_not_expose_stale_rows(error):
    with pytest.raises(AppError) as raised:
        _compare(error)
    assert raised.value.code == "upstream_error"
    assert raised.value.details["source"] == "list_courses"


@pytest.mark.parametrize(
    "metadata",
    [{}, {"page": "1", "total": 1}, {"totalCount": 1}, {"pages": 1, "has_more": "false"}],
)
def test_complete_listing_preserves_exact_match(metadata):
    result = _compare(metadata)
    assert not result["partial"]
    assert result["selection_rows"][0]["status"] == "confirmed"


def test_consistent_continuation_and_final_page():
    result = _compare(
        {"page": "1", "pages": "2", "total": "2", "has_more": True, "next_page": 2},
        {"page": 2, "pages": 2, "total": 2, "has_more": False, "next_page": None},
    )
    assert not result["partial"]
    assert result["selection_rows"][0]["status"] == "confirmed"
