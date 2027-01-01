"""Synthetic course evidence, access boundaries and adverse source conditions."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import Mock

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.learning_progress import protect_unpublished_scores, with_activity_evidence
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.tronclass import TronClassClient


def client() -> Mock:
    tc = Mock(spec=TronClassClient)
    tc.get_course_learning_analytics.return_value = {
        "ok": True,
        "course_id": 1,
        "study_completeness": 100,
        "video_visits": [{"video_id": 2, "watched": True}],
    }
    tc.list_course_materials.return_value = {
        "activities": [
            {
                "type": "homework",
                "id": 1,
                "can_show_score": True,
                "completion_criterion_key": "submitted",
                "title": "Essay",
                "module_id": None,
                "data": {"reference_answer": "forbidden example"},
            },
            {
                "type": "video",
                "id": 2,
                "completion_criterion_key": "view",
                "title": "Viewing",
                "module_id": 12,
            },
            {"type": "material", "id": 3, "completion_criterion_key": "none", "module_id": 13},
        ],
    }
    tc.get_course_modules.return_value = {
        "modules": [
            {"id": 12, "name": "Unit 1"},
            {"id": 13, "name": "forbidden hidden", "is_hidden": True},
        ]
    }
    tc.list_course_assignments.return_value = {
        "homework_activities": [
            {
                "type": "homework",
                "id": 1,
                "title": "<i>Essay</i> https://example.org/forbidden",
                "submitted": True,
                "submit_by_group": False,
                "completion_criterion_key": "submitted",
                "score_published": True,
                "is_announce_score_time_passed": True,
                "score": "48.50",
                "inter_score_map": {"id": 0},
                "rubric_instance": {"id": 0, "rubric": {"comment": "forbidden"}},
            },
        ],
        "meta": {"page": 1, "page_size": 50, "pages": 1, "total": 1},
    }
    # Exam identifiers are not in the same namespace as material IDs.
    tc.list_course_exams.return_value = {
        "exams": [
            {"type": "exam", "id": 1, "title": "Exam", "submission_count": 1, "is_closed": True},
        ]
    }
    return tc


def evidence(tc, **kwargs):
    return with_activity_evidence(tc, tc.get_course_learning_analytics(1), **kwargs)["activity_evidence"]


def homework(tc, **kwargs):
    return next(item for item in evidence(tc, **kwargs)["items"] if item["type"] == "homework")


def test_aggregate_and_video_do_not_imply_individual_completion():
    tc = client()
    result = evidence(tc)
    assert result["count"] == 4 and result["coverage"]["source_call_count"] == 4
    assert result["coverage"]["personal_completion_coverage"] == "unknown"
    assert "forbidden" not in json.dumps(result)
    homework, video, exam, material = (
        next(item for item in result["items"] if item["type"] == kind)
        for kind in ("homework", "video", "exam", "material")
    )
    assert homework["module"] is None
    assert homework["state"]["submitted"] and homework["criterion_met"]
    assert homework["state"]["completed"] is None and homework["state"]["follow_up"] == []
    assert "feedback" not in homework
    assert video["module"]["name"] == "Unit 1"
    assert video["criterion_met"] is None and video["check_reason"] == "personal_evidence_missing"
    assert exam["is_closed"] and exam["state"]["status"] == "unknown"
    assert material["module"] is None and material["check_reason"] is None
    assert material["criterion_met"] is None
    tc.list_course_grades.assert_not_called()
    tc.get_assignment_detail.assert_not_called()


@pytest.mark.parametrize(
    ("updates", "reason", "met"),
    [
        ({"submitted": False, "is_closed": True}, "not_submitted", False),
        ({"submitted": True, "submit_by_group": True}, "group_submission", None),
        ({"submitted": True, "peer_review_pending": True}, "follow_up", None),
        ({"submitted": False, "completed": True}, "conflicting_evidence", None),
        ({"submitted": 0}, "personal_evidence_missing", None),
        ({"completion_criterion_key": "view"}, "conflicting_evidence", None),
    ],
)
def test_evidence_respects_group_and_follow_up(updates, reason, met):
    tc = client()
    tc.list_course_assignments.return_value["homework_activities"][0].update(updates)
    item = homework(tc)
    assert item["check_reason"] == reason
    assert item["criterion_met"] is met


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("score_published", False),
        ("score_published", 1),
        ("submitted", False),
        ("is_announce_score_time_passed", False),
        ("is_announce_score_time_passed", None),
        ("can_show_score", False),
        ("score", "http://example.org/secret"),
        ("score", True),
        ("score", {"data": "private"}),
        ("score", float("inf")),
    ],
)
def test_unpublished_or_malformed_scores_stay_private(field, value):
    tc = client()
    payload = tc.list_course_assignments.return_value
    payload["homework_activities"][0][field] = value
    cleaned = protect_unpublished_scores(payload, frozenset())
    assert cleaned["homework_activities"][0]["score"] is None
    feedback = homework(tc, include_assignment_scores=True)["feedback"]
    assert feedback["score"] is None and feedback["grading_status"] == "unknown"


def test_permission_and_feedback_scope():
    tc = client()
    payload = tc.list_course_assignments.return_value
    assignment = payload["homework_activities"][0]
    assignment.update({"submit_by_group": True, "score": 0, "nested": [{"personalScore": 1}]})
    item = homework(tc, include_assignment_scores=True)
    assert item["feedback"]["score"] == 0
    assert item["feedback"]["scope"] == "group_submission"
    assert item["check_reason"] == "group_submission"
    assert protect_unpublished_scores(payload, frozenset())["homework_activities"][0]["score"] == 0
    disabled = frozenset({"list_course_grades"})
    clean = protect_unpublished_scores(payload, disabled)["homework_activities"][0]
    assert clean["score"] is clean["nested"][0]["personalScore"] is None
    assert assignment["score"] == 0 and assignment["nested"][0]["personalScore"] == 1
    assert "feedback" not in homework(tc, disabled=disabled, include_assignment_scores=True)
    tc.list_course_materials.return_value["activities"][0]["can_show_score"] = False
    assert homework(tc, include_assignment_scores=True)["feedback"]["score"] is None


def test_disabled_sources_cannot_be_queried_or_reconstructed():
    tc = client()
    tc.list_course_materials.return_value["activities"].append({"id": 22, "type": "exam"})
    disabled = frozenset({"list_course_assignments", "list_course_exams", "get_course_modules"})
    result = evidence(tc, disabled=disabled, include_assignment_scores=True)
    assert {r["type"] for r in result["items"]} == {"material", "video"}
    assert {gap["source"] for gap in result["coverage"]["gaps"]} == disabled
    assert all(r["module"] is None for r in result["items"])
    for name in disabled:
        getattr(tc, name).assert_not_called()
    with pytest.raises(AppError, match="停用"):
        evidence(tc, disabled=frozenset({"get_course_learning_analytics"}))


def test_missing_materials_still_allow_independent_assignment_status():
    tc = client()
    tc.list_course_materials.side_effect = AppError("rate_limited", "private")
    result = evidence(tc, include_assignment_scores=True)
    assert not result["coverage"]["source_reads_complete"]
    assert {g["reason"] for g in result["coverage"]["gaps"]} == {"rate_limited"}
    assert "private" not in json.dumps(result)
    assert result["count"] == 2
    hw = next(r for r in result["items"] if r["type"] == "homework")
    assert hw["state"]["submitted"] is True and hw["feedback"]["score"] is None
    tc.get_course_modules.assert_not_called()


def test_pagination_budget_and_bad_records():
    tc = client()
    tc.list_course_materials.return_value["activities"] += [
        {"id": 11, "course_id": 2, "title": "private"},
        {"id": 12, "type": "forum", "published": False, "title": "private"},
        {"id": 2, "type": "video", "title": "private"},
        {"id": False, "type": "homework", "title": "private"},
    ]
    tc.list_course_assignments.side_effect = [
        {
            "homework_activities": [{"id": i + 100, "type": "homework", "submitted": False}],
            "meta": {"page": i, "page_size": 1, "pages": 5, "total": 5},
        }
        for i in range(1, 4)
    ]
    result = evidence(tc, offset=1, limit=1)
    assert "private" not in json.dumps(result)
    assert result["has_more"] and len(result["items"]) == 1
    assert tc.list_course_assignments.call_count == 3
    assert result["coverage"]["source_call_count"] == result["coverage"]["source_call_budget"]
    assert {g["reason"] for g in result["coverage"]["gaps"]} >= {
        "page_limit",
        "invalid_row",
        "invalid_activity_id",
        "ambiguous_activity_id",
    }


@pytest.mark.parametrize("options", [{"offset": -1}, {"limit": 0}, {"limit": 101}])
def test_bounds_before_any_supplementary_reads(options):
    tc = client()
    with pytest.raises(AppError):
        evidence(tc, **options)
    tc.list_course_materials.assert_not_called()


def test_mcp_no_opt_in_no_additional_reads():
    tc = client()
    app = build_server(tronclass=tc)

    def call(**args):
        response = asyncio.run(app.call_tool("get_course_learning_analytics", {"course_id": 1, **args}))
        assert not response.is_error
        return json.loads(response.content[0].text)

    assert call() == tc.get_course_learning_analytics.return_value
    tc.list_course_materials.assert_not_called()
    result = call(include_activity_evidence=True, activity_limit=2)
    assert result["activity_evidence"]["has_more"] is True
    assert len(result["activity_evidence"]["items"]) == 2


def test_activity_flags_alone_are_not_personal_evidence():
    tc = client()
    tc.list_course_assignments.side_effect = AppError("forbidden", "no personal feed")
    tc.list_course_materials.return_value["activities"][0].update(submitted=True, completed=True)
    item = homework(tc, include_assignment_scores=True)
    assert item["state"]["status"] == "unknown"
    assert item["criterion_met"] is None
    assert item["feedback"]["score"] is None


def test_id_mismatch_never_joins_personal_score_to_another_activity():
    tc = client()
    tc.list_course_assignments.return_value["homework_activities"][0].update(activity_id=1, id=7)
    result = evidence(tc, include_assignment_scores=True)
    assert result["coverage"]["gaps"][0]["reason"] == "unverified_activity"
    assert "48.50" not in json.dumps(result)


@pytest.mark.parametrize("disabled", [frozenset(), frozenset({"list_course_grades"})])
def test_opt_in_score_visibility_through_mcp(disabled):
    tc = client()
    app = build_server(tronclass=tc, disabled_tools=disabled)
    responses = []
    for tool, options in [
        ("list_course_assignments", {}),
        ("get_course_learning_analytics", {"include_assignment_scores": True}),
    ]:
        response = asyncio.run(app.call_tool(tool, {"course_id": 1, **options}))
        assert not response.is_error
        responses.append(json.loads(response.content[0].text))
    assert all(("48.50" in json.dumps(response)) == (not disabled) for response in responses)
    assert "activity_evidence" in responses[1]


@pytest.mark.parametrize(
    ("kind", "denied"),
    [
        ("exam_activity", "list_course_exams"),
        ("homework_activity", "list_course_assignments"),
        ("urp_pending_survey", "get_teaching_evaluations"),
        ("discussion", "list_course_discussions"),
    ],
)
def test_hidden_sources_and_activity_aliases(kind, denied):
    tc = client()
    tc.list_course_materials.return_value["activities"].extend(
        [
            {"id": 20, "type": kind, "title": "private"},
            {"id": 21, "type": "material", "title": "private", "is_hidden": True},
            {"id": 22, "type": "material", "title": "private", "deleted": True},
        ]
    )
    result = evidence(tc, disabled=frozenset({denied}))
    assert "private" not in json.dumps(result)
    gap_source = "list_course_materials" if denied == "get_teaching_evaluations" else denied
    assert any(gap["source"] == gap_source for gap in result["coverage"]["gaps"])
    assert "get_teaching_evaluations" not in json.dumps(result)


@pytest.mark.parametrize(
    ("visibility", "value"), [("is_hidden", True), ("deleted", True), ("published", False)]
)
def test_hidden_assignment_number_is_withheld(visibility, value):
    tc = client()
    raw = tc.list_course_assignments.return_value
    raw["homework_activities"][0][visibility] = value
    assert protect_unpublished_scores(raw, frozenset())["homework_activities"][0]["score"] is None
    assert homework(tc, include_assignment_scores=True)["feedback"]["score"] is None
