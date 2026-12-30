"""Read the MCP output, through the actual parsers and a strictly in-memory HTTP transport."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from test_issue16_tronclass_materials import _make_client
from test_urp_services import SAMPLE_COURSE_LIST_HTML, SAMPLE_GRADES_HTML, SAMPLE_STUDY_MAP_HTML
from test_v098_urp import _client

from cityu_tronclass_mcp.config import TRONCLASS_HOST, URP_HOST
from cityu_tronclass_mcp.server import build_server


def _read(server, name, args, *, error=None):
    result = asyncio.run(server.call_tool(name, args))
    assert result.is_error is (error is not None)
    data = json.loads(result.content[0].text)
    assert data["ok"] is (error is None)
    for private in ("S00000000", "測試同學", "PRIVATE_IDENTIFIER", "PRIVATE_ACCESS"):
        assert private not in json.dumps(data, ensure_ascii=False)
    if error:
        assert data["error"]["code"] == error
    return data


def _course_read(name, payload, suffix, *, error=None, course=True):
    paths = []

    def respond(request):
        assert request.method == "GET" and request.url.host == TRONCLASS_HOST
        paths.append(request.url.path)
        return httpx.Response(200, json=payload)

    tc = _make_client(respond)
    mcp = build_server(vault=tc.http.vault, tronclass=tc, allow_local_download_server=False)
    out = _read(mcp, name, {"course_id": 17} if course else {}, error=error)
    assert paths == ["/api/courses/17" + suffix if course else suffix]
    return out


def test_course_detail_preserves_a_numeric_catalog_code_and_redacts_identity():
    result = _course_read(
        "get_course_detail",
        {"id": 17, "code": "404", "name": "Example", "student_id": "PRIVATE_IDENTIFIER"},
        "",
    )
    assert result["course"]["id"] == 17 and result["course"]["code"] == "404"
    assert result["course"]["name"] == "Example"


def test_course_grades_preserve_both_zero_and_unreleased_scores():
    scores = [{"score": 0, "student_no": "PRIVATE_IDENTIFIER"}, {"score": None}]
    result = _course_read("list_course_grades", {"course_id": 17, "exam_scores": scores}, "/exam-scores")
    assert [row["score"] for row in result["grades"]["exam_scores"]] == [0, None]


@pytest.mark.parametrize(
    "name,suffix,key",
    [
        ("get_course_modules", "/modules", "modules"),
        ("list_course_instructors", "/instructors", "instructors"),
        ("list_course_classrooms", "/classroom-list", "classrooms"),
        ("list_course_discussions", "/topic-categories", "topic_categories"),
        ("list_notifications", "/api/alert/messages", "messages"),
        ("list_active_rollcalls", "/api/radar/rollcalls", "rollcalls"),
    ],
)
def test_collection_reads_route_to_their_own_endpoint(name, suffix, key):
    result = _course_read(
        name,
        {key: [{"id": 22, "student_no": "PRIVATE_IDENTIFIER", "access_token": "PRIVATE_ACCESS"}]},
        suffix,
        course=not suffix.startswith("/api/"),
    )
    assert result["count"] == 1 and result[key][0]["id"] == 22
    if name == "list_course_discussions":
        assert result["access_verified"] is False
    if name == "list_notifications":
        assert result["coverage"]["read_status_verified"] is False
        assert result["coverage"]["history_complete"] is None


@pytest.mark.parametrize(
    ("name", "suffix", "payload", "error"),
    [
        ("get_course_detail", "", {"success": False, "id": 17}, "upstream_error"),
        ("get_course_detail", "", {"id": 18}, "course_mismatch"),
        ("get_course_detail", "", {"id": 17, "course_id": 18}, "course_mismatch"),
        ("list_course_grades", "/exam-scores", {"success": False, "exam_scores": []}, "upstream_error"),
        ("list_course_grades", "/exam-scores", {"course_id": 18, "exam_scores": []}, "course_mismatch"),
        ("get_course_modules", "/modules", {"success": False, "modules": []}, "upstream_error"),
        ("list_course_materials", "/activities", {"success": False, "activities": []}, "upstream_error"),
        ("list_course_exams", "/exam-list", {"success": False, "exams": []}, "upstream_error"),
        (
            "list_course_assignments",
            "/homework-activities",
            {"ok": False, "homework_activities": []},
            "upstream_error",
        ),
        ("list_course_instructors", "/instructors", {"ok": False, "instructors": []}, "upstream_error"),
        ("list_course_classrooms", "/classroom-list", {"ok": False, "classrooms": []}, "upstream_error"),
    ],
)
def test_wrong_course_or_explicitly_failed_payload_is_never_a_success(name, suffix, payload, error):
    _course_read(name, payload, suffix, error=error)


@pytest.mark.parametrize(
    "name,html",
    [
        (
            "get_course_selection_list",
            SAMPLE_COURSE_LIST_HTML.replace("列印日期：", "2026/2027 學年度第二學期</td><td>列印日期："),
        ),
        ("get_academic_records", SAMPLE_GRADES_HTML),
        ("get_study_map", SAMPLE_STUDY_MAP_HTML),
        ("get_thesis_plan", "<html><body>目前暫無計畫</body></html>"),
    ],
)
def test_urp_headers_and_empty_states_survive_mcp_serialization(name, html):
    methods = []

    def respond(request):
        assert request.url.host == URP_HOST
        methods.append(request.method)
        return httpx.Response(200, text=html)

    service = _client(respond)
    mcp = build_server(vault=service.vault, urp_services=service, allow_local_download_server=False)
    result = _read(mcp, name, {})
    assert methods == ["GET"]
    if name == "get_course_selection_list":
        assert result["academic_year"] == "2026" and result["semester_code"] == "10:20"
        assert result["courses"][0]["course_code"] == "FIN201-A" and result["total_credits"] == 3
    elif name == "get_academic_records":
        assert result["course_count"] == 3 and result["pending_count"] == 1
        assert result["computed_cumulative_gpa"] == result["official_cumulative_gpa"] == 3.5
    elif name == "get_study_map":
        assert result["publication_state"] == "unpublished" and not result["published"]
    else:
        assert result["has_plan"] is False


def test_http_partial_content_is_not_a_complete_course_response():
    def partial(request):
        assert request.method == "GET" and request.url.path == "/api/my-courses"
        return httpx.Response(206, json={"courses": [{"id": 17}], "pages": 1, "total": 1})

    tc = _make_client(partial)
    mcp = build_server(vault=tc.http.vault, tronclass=tc, allow_local_download_server=False)
    result = _read(mcp, "list_courses", {"status": "all"}, error="upstream_error")
    assert "courses" not in result
