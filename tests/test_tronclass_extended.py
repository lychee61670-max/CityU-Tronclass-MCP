"""Offline tests for TronClass discussions and learning analytics."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

HOME_HTML = "<html><body><script>globalData = { user: { id: 85584 } };</script></body></html>"


def _seed_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    return vault


def test_learning_analytics_sanitizes_and_exposes_metrics(isolated_env: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=HOME_HTML)
        if request.url.path == "/api/stat/students/85584/courses/49190":
            return httpx.Response(
                200,
                json={
                    "avg_study_completeness": 42.26,
                    "course_avg": {"attendance": 93.4, "homework_percentage": 100},
                    "student_count": 42,
                    "student_stats": {
                        "attendance": 86.7,
                        "rollcall": {"on_call": 26, "absent": 4},
                        "complete_homework_count": 2,
                        "should_submitted_homework_count": 2,
                        "student_id": "F24090125182",
                        "email": "private@example.test",
                    },
                    "study_completeness": 23.5,
                    "study_completeness_surpassed_percentage": 26.2,
                },
            )
        if request.url.path == "/api/stat/courses/49190/video-visit":
            return httpx.Response(
                200,
                json=[
                    {
                        "user_id": 85584,
                        "video_id": 9,
                        "duration": 300,
                        "watched": 120,
                    }
                ],
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    res = tc.get_course_learning_analytics(49190)
    assert res["study_completeness"] == 23.5
    assert res["class_average_study_completeness"] == 42.26
    assert res["student_metrics"]["attendance"] == 86.7
    assert res["student_metrics"]["rollcall"] == {"on_call": 26, "absent": 4}
    assert res["video_visits"][0]["video_id"] == 9
    dumped = json.dumps(res, ensure_ascii=False)
    assert "85584" not in dumped
    assert "F24090125182" not in dumped
    assert "private@example.test" not in dumped
    assert "student_id" not in res["student_metrics"]
    assert "user_id" not in res["video_visits"][0]


def test_discussion_topics_and_detail_sanitize_content(isolated_env: Path) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/api/courses/49190/topic-categories":
            return httpx.Response(
                200,
                json={
                    "topic_categories": [
                        {
                            "id": 42,
                            "title": "",
                            "activity_id": 0,
                            "created_user": {"name": "Teacher Private"},
                        }
                    ]
                },
            )
        if request.url.path == "/api/forum/categories/42":
            return httpx.Response(
                200,
                json={
                    "activity_id": 88,
                    "result": {
                        "page": 1,
                        "pages": 2,
                        "topics": [
                            {
                                "id": 77,
                                "title": "Week 1 question",
                                "content": "<p>Hello <strong>world</strong>!</p>",
                                "created_at": "2026-09-01T00:00:00Z",
                                "updated_at": "2026-09-02T00:00:00Z",
                                "reply_count": 2,
                                "unread_reply_count": 1,
                                "like_count": 3,
                                "has_matched_replies": True,
                                "created_by": {
                                    "id": 9,
                                    "name": "Private Student",
                                    "nickname": "Nick",
                                },
                                "email": "private@example.test",
                                "uploads": [{"id": 1}, {"id": 2}],
                            }
                        ],
                    },
                },
            )
        if request.url.path == "/api/topics/77":
            return httpx.Response(
                200,
                json={
                    "id": 77,
                    "title": "Week 1 question",
                    "content": "<div>Topic body</div>",
                    "category_id": 42,
                    "created_at": "2026-09-01T00:00:00Z",
                    "reply_count": 1,
                    "created_by": {"id": 9, "name": "Private Student"},
                    "replies": [
                        {
                            "id": 101,
                            "content": "<p>Reply body</p>",
                            "created_at": "2026-09-02T00:00:00Z",
                            "created_by": {"id": 9, "name": "Private Student"},
                            "like_count": 1,
                            "comments": [
                                {
                                    "id": 201,
                                    "content": "Nested comment",
                                    "created_by": {"id": 10, "name": "Another Name"},
                                }
                            ],
                        }
                    ],
                },
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(_seed_vault(), rpm=6000, transport=httpx.MockTransport(handler))
    )
    categories = tc.list_course_discussions(49190)
    assert categories["count"] == 1
    assert calls[0][1].get("include_group_topic_categories") == "True"
    assert calls[0][1].get("fields")
    assert "Teacher Private" not in json.dumps(categories, ensure_ascii=False)

    listed = tc.list_discussion_topics(49190, 42, keyword="week 1", page=2, page_size=10)
    assert listed["activity_id"] == 88
    assert listed["page"] == 2
    assert listed["pages"] == 2
    assert listed["topics"][0]["topic_id"] == 77
    assert listed["topics"][0]["content"] == "Hello world !"
    assert listed["topics"][0]["attachment_count"] == 2
    cat_call = next(c for c in calls if c[0] == "/api/forum/categories/42")
    assert cat_call[1]["page"] == "2"
    assert cat_call[1]["pageSize"] == "10"
    assert json.loads(cat_call[1]["conditions"]) == {
        "topic_type": 0,
        "keyword": "week 1",
    }

    detail = tc.get_discussion_topic(77)
    assert detail["topic"]["topic_id"] == 77
    assert detail["topic"]["content"] == "Topic body"
    assert detail["reply_count"] == 1
    reply = detail["replies"][0]
    assert reply["reply_id"] == 101
    assert reply["content"] == "Reply body"
    assert reply["comments"][0]["reply_id"] == 201
    assert reply["comments"][0]["content"] == "Nested comment"
    dumped = json.dumps(detail, ensure_ascii=False)
    for secret in ("Private Student", "Another Name", "private@example.test"):
        assert secret not in dumped
