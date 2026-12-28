"""Offline regressions for #24, including cold-cache pagination."""

from unittest.mock import Mock

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.tronclass import TronClassClient


@pytest.mark.parametrize("total", [0, 1, 2])
def test_attendance_respects_pages_when_total_is_below_score_count(total):
    pages = []

    def get_json(path, *, params=None):
        if path.endswith("/rollcall-score"):
            return {"rollcall_count": 2}, path
        if path.endswith("/rollcall/setting"):
            return {}, path
        assert path.endswith("/rollcalls")
        page = params["page"]
        pages.append(page)
        record = {
            "rollcall_id": page,
            "scored": True,
            "status": "on_call_fine" if page == 1 else "absent",
            "student_status": "on_call" if page == 1 else "absent",
        }
        return {"total": total, "pages": 2, "page_size": 1, "rollcalls": [record]}, path

    tc = TronClassClient(Mock(vault=None, get_json=get_json))
    tc._get_internal_user_id = Mock(return_value="1")
    result = tc.get_course_attendance(1)
    assert pages == [1, 2]
    assert result["attendance_rate"] == 50.0
    assert result["absent_count"] == 1


@pytest.mark.parametrize(
    ("requested", "flags", "calls"),
    [
        ([2, 1, 2, 3], [True, True, True, False], [2, 1, 1, 2, 3]),
        ([3, 2], [False, True], [3, 1, 2]),
    ],
)
@pytest.mark.parametrize("size", [{"page_size": 50}, {"page_size": 40}, {}])
def test_direct_announcement_page_checks_actual_size_once(requested, flags, calls, size):
    pages = []
    bulletins = [{"id": i} for i in range(45)]

    def get_json(path, *, params):
        assert path == "/api/org-bulletin/bulletins"
        assert params["page_size"] == 50
        page = params["page"]
        pages.append(page)
        offset = (page - 1) * 20
        return {
            **size,
            "total": 45,
            "bulletins": bulletins[offset : offset + 20],
        }, f"{path}?page={page}"

    tc = TronClassClient(Mock(vault=None, get_json=get_json))
    results = [tc.list_announcements(page=p, page_size=50) for p in requested]
    assert [r["has_more"] for r in results] == flags
    assert pages == calls
    for page, result in zip(requested, results, strict=True):
        assert result["source_url"].endswith(f"?page={page}")
        assert result["bulletins"][0]["id"] == (page - 1) * 20


@pytest.mark.parametrize(
    "payload",
    [
        {"course_id": 1, "topics": [{"id": 100}]},
        {"course_id": 2, "result": {"course_id": "1", "topics": []}},
    ],
)
def test_discussion_rejects_conflicting_course(payload):
    http = Mock()
    http.get_json.return_value = payload, "/api/forum/categories/42"
    with pytest.raises(AppError, match="課程") as exc:
        TronClassClient(http).list_discussion_topics(2, 42)
    assert exc.value.code == "course_mismatch"


@pytest.mark.parametrize("fallback", [True, False])
def test_assignment_rejects_conflicting_course(fallback):
    http = Mock()
    http.get_json.side_effect = ([AppError("not_found", "")] if fallback else []) + [
        ({"id": 9, "course_id": 1}, "/api/activities/9")
    ]
    with pytest.raises(AppError, match="課程") as exc:
        TronClassClient(http).get_assignment_detail(2, 9)
    assert exc.value.code == "course_mismatch"


@pytest.mark.parametrize(("fields", "verified_id"), [({}, None), ({"course_id": "2"}, 2)])
def test_course_attribution_requires_evidence(fields, verified_id):
    http = Mock()
    http.get_json.side_effect = [
        ({"result": {**fields, "topics": [{"id": 100}]}}, "/api/forum/categories/42"),
        AppError("not_found", ""),
        ({"id": 9, **fields}, "/api/activities/9"),
    ]
    tc = TronClassClient(http)
    discussion = tc.list_discussion_topics(2, 42)
    assignment = tc.get_assignment_detail(2, 9)
    assert discussion["topics"][0]["topic_id"] == 100
    assert assignment["assignment"]["id"] == 9
    for result in (discussion, assignment):
        assert result["course_id"] == verified_id
