"""Offline only. Verify discussion identity, access boundaries and reply coverage."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from retained.clients import TronClassClient
from retained.fixtures import AdapterFixture

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import build_server


def client_for(payload):
    def get_json(path, *, params):
        return payload, path

    return TronClassClient(SimpleNamespace(get_json=get_json))


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({}, "unexpected_upstream_schema"),
        ({"message": "denied"}, "unexpected_upstream_schema"),
        ({"ok": False, "id": 7}, "upstream_error"),
        ({"error": "denied", "id": 7}, "upstream_error"),
        ({"success": False, "replies": []}, "upstream_error"),
        ({"id": True}, "unexpected_upstream_schema"),
        ({"id": "7" * 5000}, "unexpected_upstream_schema"),
        ({"id": 0}, "unexpected_upstream_schema"),
        ({"id": 8}, "topic_mismatch"),
        ({"id": "7", "topic_id": 8}, "topic_mismatch"),
        ({"id": 7, "replies": [{"topic_id": 8}]}, "topic_mismatch"),
        ({"id": 7, "replies": [{"comments": [{"topic_id": "8"}]}]}, "topic_mismatch"),
        ({"id": 7, "is_deleted": True}, "not_found"),
    ],
)
def test_detail_does_not_pass_through_an_unrelated_or_denied_response(payload, error):
    with pytest.raises(AppError) as exc:
        client_for(payload).get_discussion_topic(7)
    assert exc.value.code == error


@pytest.mark.parametrize(
    ("payload", "expected_gap", "available"),
    [
        ({"reply_count": 8}, "missing_topic_id", False),
        ({"id": 7, "reply_count": 8}, "missing_replies", False),
        ({"id": 7, "reply_count": 0, "replies": {}}, "missing_replies", False),
        ({"id": 7, "reply_count": 1, "replies": []}, "total_mismatch", True),
        ({"id": 7, "reply_count": 1, "replies": [None]}, "invalid_reply", True),
        ({"id": 7, "has_more": True, "replies": []}, "empty_continuation", True),
        ({"id": 7, "replies": []}, "unknown_reply_total", True),
    ],
)
def test_missing_rows_or_evidence_never_imply_a_complete_empty_topic(payload, expected_gap, available):
    response = client_for(payload).get_discussion_topic(7)
    assert response["topic_identity_verified"] is ("id" in payload)
    assert response["replies_available"] is available
    assert expected_gap in response["gaps"]
    assert response["complete"] is False
    assert response["has_more"] is False
    assert response["next_offset"] is None
    assert response["reply_count"] == 0


@pytest.mark.parametrize("identity", [{"id": 7}, {"id": "7"}, {"topic_id": "7"}])
def test_explicit_empty_topic_with_a_matching_identity(identity):
    response = client_for({**identity, "reply_count": 0, "replies": []}).get_discussion_topic(7)
    assert response["topic"]["topic_id"] == 7
    assert response["source_total"] == response["reply_count"] == 0
    assert response["complete"] and response["topic_identity_verified"] and response["replies_available"]
    assert response["gaps"] == []


def test_pagination_does_not_invent_rows_or_restart_when_past_the_end():
    topic = {"id": 7, "reply_count": 3, "replies": [{"id": 10}, None, {"id": 12}]}
    tc = client_for(topic)
    first = tc.get_discussion_topic(7, limit=2)
    assert first["next_offset"] == 2 and first["reply_count"] == 1
    assert first["gaps"] == ["invalid_reply"]
    second = tc.get_discussion_topic(7, limit=2, offset=first["next_offset"])
    assert second["source_total"] == 3 and second["gaps"] == []
    assert second["replies"] == [{"reply_id": 12}]
    assert second["complete"] is False and second["next_offset"] is None
    after = tc.get_discussion_topic(7, limit=2, offset=3)
    assert after["reply_count"] == 0 and after["gaps"] == []
    assert not after["has_more"] and not after["complete"]


@pytest.mark.parametrize("deleted", [True, "true", 1])
def test_deleted_reply_and_nested_comment_return_tombstones_only(deleted):
    removed = {
        "id": 81,
        "is_deleted": deleted,
        "content": "withdrawn text",
        "uploads": [{"filename": "withdrawn file"}],
        "comments": [{"id": 82, "content": "withdrawn descendant"}],
    }
    topic = {
        "id": 7,
        "reply_count": 2,
        "replies": [removed, {"id": 83, "topic_id": 7, "comments": [removed]}],
    }
    result = client_for(topic).get_discussion_topic(7)
    assert result["reply_count"] == 2 and result["complete"]
    assert result["replies"][0] == {"is_deleted": True, "reply_id": 81}
    assert result["replies"][1]["comments"] == [result["replies"][0]]
    assert "withdrawn" not in json.dumps(result)


def test_listing_only_does_not_probe_any_group_or_open_a_topic():
    http = Mock()
    http.get_json.return_value = {"topic_categories": [{"id": 8, "referrer_type": "group"}]}, "/groups"
    tc = TronClassClient(http)
    response = tc.list_course_discussions(2)
    assert response["access_verified"] is False
    assert http.get_json.call_count == 1
    assert http.get_json.call_args.args == ("/api/courses/2/topic-categories",)


def test_invalid_course_or_topic_id_never_resolves_to_a_request():
    http = Mock()
    tc = TronClassClient(http)
    for method in (tc.list_course_discussions, tc.get_discussion_topic):
        with pytest.raises(AppError):
            method(0)
    http.get_json.assert_not_called()


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"topics": [], "category_id": 5}, "category_mismatch"),
        ({"result": {"topics": [], "category_id": 5}}, "category_mismatch"),
        ({"result": {"topics": [], "ok": False}}, "upstream_error"),
        ({"topics": [{"id": 8, "topic_id": 10}]}, "topic_mismatch"),
    ],
)
def test_unrelated_or_denied_listing_never_supplies_a_topic_id(payload, error):
    with pytest.raises(AppError) as exc:
        client_for(payload).list_discussion_topics(2, 4)
    assert exc.value.code == error


def test_ignored_page_and_malformed_entries_are_reported():
    payload = {"result": {"topics": [{"id": "7"}, {"title": "unknown"}, None], "page": 1}}
    result = client_for(payload).list_discussion_topics(2, 4, page=2)
    assert result["topics"][0]["topic_id"] == 7
    assert result["page"] == 2 and not result["page_complete"]
    assert result["gaps"] == ["invalid_topic", "page_mismatch"]


def test_retained_handler_returns_safe_error_on_mismatched_detail():
    tc = client_for({"id": 8, "title": "DO_NOT_EMIT", "replies": []})
    server = build_server(
        tronclass=tc,
        allow_local_download_server=False,
    )

    async def check():
        caps = await server.call_tool("get_capabilities", {})
        assert not caps.is_error
        assert "get_discussion_topic" not in caps.content[0].text
        result = await AdapterFixture(tronclass=tc).invoke("get_discussion_topic", {"topic_id": 7, "limit": 1})
        assert result.is_error
        assert json.loads(result.content[0].text)["error"]["code"] == "topic_mismatch"
        assert "DO_NOT_EMIT" not in result.content[0].text

    asyncio.run(check())


def test_repeated_ids_do_not_prove_complete_pages():
    entries = [{"id": 9}, {"id": "9"}]
    listed = client_for({"topics": entries}).list_discussion_topics(2, 4)
    assert listed["gaps"] == ["duplicate_topic"] and not listed["page_complete"]
    detail = client_for({"id": 7, "replies": entries, "reply_count": 2}).get_discussion_topic(7)
    assert detail["gaps"] == ["duplicate_reply"] and not detail["complete"]


def test_inconsistent_terminal_marker_retains_both_facts_without_retrying():
    http = Mock()
    http.get_json.return_value = (
        {"id": 7, "reply_count": 2, "has_more": False, "replies": [{"id": 20}]},
        "/topic",
    )
    detail = TronClassClient(http).get_discussion_topic(7)
    assert detail["has_more"] is False and detail["next_offset"] is None
    assert detail["source_total"] == 2 and detail["reply_count"] == 1
    assert detail["gaps"] == ["total_mismatch"] and not detail["complete"]
    assert http.get_json.call_count == 1


def test_course_identity_checked_on_discussion_list():
    tc = client_for({"course_id": 6, "topic_categories": []})
    with pytest.raises(AppError) as exc:
        tc.list_course_discussions(3)
    assert exc.value.code == "course_mismatch"


def test_safe_single_call_with_nested_reply_id_and_withdrawal():
    msg = {"id": 23, "topic_id": 7, "is_deleted": True, "content": "HIDDEN"}
    row = {"id": 22, "topic_id": "7", "comments": [msg], "created_by": {"id": 3, "name": "HIDDEN"}}
    http = Mock()
    http.get_json.return_value = (
        {"id": 7, "title": "Title", "reply_count": 1, "replies": [row]},
        "/api/topics/7",
    )
    detail = TronClassClient(http).get_discussion_topic(7)
    assert detail["replies"][0]["comments"] == [{"reply_id": 23, "is_deleted": True}]
    assert "HIDDEN" not in json.dumps(detail)
    assert http.get_json.call_count == 1
    assert http.get_json.call_args.args == ("/api/topics/7",)


@pytest.mark.parametrize(
    ("row", "expected_error"),
    [
        ({"course_id": 9, "category_id": 5}, "course_mismatch"),
        ({"course_id": 9, "category_id": 4}, "course_mismatch"),
        ({"course_id": "2", "category_id": "5"}, "category_mismatch"),
    ],
)
def test_review_topic_row_conflicts_beat_matching_outer_ids(row, expected_error):
    payload = {
        "course_id": 2,
        "category_id": 4,
        "result": {"topics": [{"id": 11}, {"id": 12, **row, "title": "FOREIGN_TITLE"}]},
    }
    with pytest.raises(AppError) as exc:
        client_for(payload).list_discussion_topics(2, 4)
    assert exc.value.code == expected_error
    assert "FOREIGN_TITLE" not in str(exc.value)


@pytest.mark.parametrize(
    ("metadata", "rows", "page", "complete"),
    [
        ({"total": 9, "pages": 2}, [], 1, False),
        ({"total": 9, "pages": 2}, [], 2, False),
        ({"total": 9, "pages": 2}, [], 3, True),
        ({"pages": 2}, [], 1, False),
        ({"has_more": True}, [], 1, False),
        ({"total": 0, "pages": 0}, [], 1, True),
        ({"total": 0, "pages": 1}, [], 1, True),
        ({"pages": 1}, [], 1, True),
        ({"total": 0, "pages": 1}, [{"id": 7}], 1, False),
        ({"total": 2, "pages": 1}, [{"id": 7}], 1, False),
        ({"total": 2, "pages": 2}, [{"id": 7}], 1, True),
        ({"total": 2, "pages": 2}, [{"id": 8}], 2, True),
    ],
)
def test_review_list_page_completeness(metadata, rows, page, complete):
    payload = {"result": {"topics": rows, "page": page, **metadata}}
    response = client_for(payload).list_discussion_topics(2, 4, page=page)
    assert response["page_complete"] is complete
    assert bool(response["gaps"]) is not complete


def test_review_outer_declared_topics_cannot_disappear_in_nested_empty_page():
    response = client_for({"total": 9, "pages": 2, "result": {"topics": []}}).list_discussion_topics(2, 4)
    assert not response["page_complete"] and response["gaps"]


def test_review_multiple_reply_counters_preserve_conflicts():
    payload = {"id": 7, "reply_count": 1, "total_replies": 3, "replies": [{"id": 5}]}
    response = client_for(payload).get_discussion_topic(7)
    assert not response["complete"] and "conflicting_reply_totals" in response["gaps"]
    assert response["source_total"] is None and response["reply_count"] == 1


def test_review_equal_total_aliases_retain_completeness():
    payload = {"id": 7, "reply_count": 1, "total_replies": "1", "replies": [{"id": 5}]}
    response = client_for(payload).get_discussion_topic(7)
    assert response["complete"] and not response["gaps"] and response["source_total"] == 1


def test_review_deleted_alias_respected_at_all_levels():
    removed = {"id": 6, "is_deleted": False, "deleted": True, "title": "WITHDRAWN", "content": "WITHDRAWN"}
    with pytest.raises(AppError) as exc:
        client_for(removed).get_discussion_topic(6)
    assert exc.value.code == "not_found"
    listed = client_for({"topics": [removed]}).list_discussion_topics(2, 4)
    assert listed["topics"][0] == {"topic_id": 6, "is_deleted": True}
    detail = client_for(
        {"id": 7, "replies": [removed, {"id": 8, "comments": [removed]}]}
    ).get_discussion_topic(7)
    assert "WITHDRAWN" not in json.dumps(detail)
    assert detail["replies"][0] == {"reply_id": 6, "is_deleted": True}


def test_review_discussion_privacy_across_content_title_reply_and_comment():
    text = "<p>Keep A + B — alpha&#64;example.test /downloads/private-link token=private-key end</p>"
    payload = {
        "id": 7,
        "title": text,
        "content": text,
        "reply_count": 1,
        "deleted": False,
        "replies": [{"id": 2, "content": text, "comments": [{"id": 3, "content": text}]}],
    }
    data = client_for(payload).get_discussion_topic(7)
    for row in (data["topic"], data["replies"][0], data["replies"][0]["comments"][0]):
        assert "Keep A + B" in row["content"] and "end" in row["content"]
    listed = client_for({"topics": [payload]}).list_discussion_topics(2, 4)
    assert "Keep A + B" in listed["topics"][0]["title"]
    for secret in ("example.test", "private-link", "private-key", "&#64;"):
        assert secret not in json.dumps([data, listed])


def test_review_numeric_metadata_cannot_forward_arbitrary_objects():
    invalid = {"name": "DO_NOT_COPY"}
    payload = {"pages": invalid, "activity_id": [invalid], "topics": [{"id": 7, "activity_id": invalid}]}
    response = client_for(payload).list_discussion_topics(2, 4)
    assert response["activity_id"] is None and response["pages"] is None
    assert not response["page_complete"]
    assert "DO_NOT_COPY" not in json.dumps(response)


def test_review_scalar_metadata_and_normal_text_preserved():
    payload = {
        "pages": "1",
        "activity_id": "84",
        "topics": [{"id": 7, "title": "C++ A < B", "like_count": 0}],
    }
    response = client_for(payload).list_discussion_topics(2, 4)
    assert response["activity_id"] == 84 and response["pages"] == 1
    assert response["page_complete"]
    assert response["topics"][0] == {"topic_id": 7, "title": "C++ A < B", "like_count": 0}


def test_category_title_redacted_without_changing_an_ordinary_course_label():
    categories = [
        {
            "id": 4,
            "course_id": 2,
            "title": "BASIC Research /downloads/private-link",
            "activity_id": ["hidden"],
        },
        {"id": 5, "title": "小組 2A", "activity_id": 0},
    ]
    data = client_for({"topic_categories": categories}).list_course_discussions(2)
    shown = data["topic_categories"]
    assert "BASIC Research" in shown[0]["title"]
    assert shown[0]["activity_id"] is None
    assert shown[1] == categories[1]
    assert "private-link" not in json.dumps(shown)


def test_search_text_reaches_service_but_is_not_echoed_in_source_location():
    http = Mock()
    http.get_json.return_value = ({"topics": []}, "/api/forum/categories/4?conditions=private-query")
    data = TronClassClient(http).list_discussion_topics(2, 4, keyword="private-query")
    sent = json.loads(http.get_json.call_args.kwargs["params"]["conditions"])
    assert sent["keyword"] == "private-query"
    assert data["source_url"] == "/api/forum/categories/4"
    assert "private-query" not in json.dumps(data)


def test_false_deletion_markers_do_not_hide_normal_text_or_code():
    fixture = "BASIC Research — 分組 A + B, std::vector&lt;link&gt; 2026/27"
    data = client_for(
        {"id": 7, "deleted": "false", "is_deleted": 0, "title": fixture, "content": fixture}
    ).get_discussion_topic(7)
    visible = "BASIC Research — 分組 A + B, std::vector<link> 2026/27"
    assert data["topic"]["title"] == data["topic"]["content"] == visible


@pytest.mark.parametrize(
    ("metadata", "complete"),
    [
        ({"offset": 1}, False),
        ({"page": 2}, False),
        ({"pages": 2}, False),
        ({"has_more": "true"}, False),
        ({"offset": 1, "pages": 2, "has_more": "true"}, False),
        ({"has_more": "unknown"}, False),
        ({"has_more": False, "hasMore": "1"}, False),
        ({"offset": 0, "page": 1, "pages": 1, "has_more": "false"}, True),
        ({"offset": "0", "pages": "1", "has_more": False}, True),
    ],
)
def test_final_reply_paging_metadata_cannot_hide_a_conflict(metadata, complete):
    data = client_for({"id": 7, "reply_count": 1, "replies": [{"id": 31}], **metadata}).get_discussion_topic(
        7
    )
    assert data["replies"] == [{"reply_id": 31}]
    assert data["complete"] is complete
    assert bool(data["gaps"]) is not complete


@pytest.mark.parametrize(
    ("pages", "more", "complete"),
    [
        (1, True, False),
        (2, False, False),
        (1, "1", False),
        (2, "false", False),
        (1, False, True),
        (2, "true", True),
    ],
)
def test_final_topic_list_continuation_and_pages(pages, more, complete):
    data = client_for(
        {"pages": pages, "result": {"topics": [{"id": 7}], "has_more": more}}
    ).list_discussion_topics(2, 4)
    assert data["page_complete"] is complete
    assert bool(data["gaps"]) is not complete


def test_final_nested_truncation_and_malformed_comments_are_visible():
    for child, issue in (
        ([{"id": 54, "content": "BEYOND_LIMIT"}], "truncated_comments"),
        ({"other": "BEYOND_LIMIT"}, "invalid_comment"),
    ):
        replies = [{"id": 51, "comments": [{"id": 52, "comments": [{"id": 53, "comments": child}]}]}]
        data = client_for({"id": 7, "reply_count": 1, "replies": replies}).get_discussion_topic(7)
        assert not data["complete"] and issue in data["gaps"]
        assert "BEYOND_LIMIT" not in json.dumps(data)
        assert data["replies"][0]["comments"][0]["comments"][0]["reply_id"] == 53


def test_final_exact_depth_has_no_truncation_warning():
    replies = [{"id": 51, "comments": [{"id": 52, "comments": [{"id": 53, "comments": []}]}]}]
    data = client_for({"id": 7, "reply_count": 1, "replies": replies}).get_discussion_topic(7)
    assert data["complete"] and not data["gaps"]


def test_final_explicit_false_and_local_truncation_are_compatible():
    data = client_for(
        {"id": 7, "reply_count": 2, "pages": 1, "has_more": False, "replies": [{"id": 2}, {"id": 3}]}
    ).get_discussion_topic(7, limit=1)
    assert not data["gaps"] and data["has_more"] and data["next_offset"] == 1
    assert not data["complete"]
