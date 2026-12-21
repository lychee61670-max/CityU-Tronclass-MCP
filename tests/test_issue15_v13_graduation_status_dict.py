"""Regression tests for Issue #15 V-13 graduation status ProblemDetails heuristics."""

from __future__ import annotations

from typing import Any

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import parse_graduation_status


@pytest.mark.parametrize(
    ("payload", "expected_status", "expected_eligible"),
    [
        ({"type": "bachelor", "status": "graduated"}, "graduated", True),
        ({"type": "bachelor", "status": "notGraduated"}, "notGraduated", False),
        ({"type": "master", "status": "outOfThreshold"}, "outOfThreshold", False),
        (
            {
                "type": "bachelor",
                "status": "graduated",
                "title": "Bachelor Degree",
                "detail": "Graduation document eligibility",
                "traceId": "business-trace-1",
            },
            "graduated",
            True,
        ),
        (
            {"type": "https://example.test/problems/graduation", "status": "graduated"},
            "graduated",
            True,
        ),
    ],
)
def test_issue15_v13_type_with_non_error_status_parses_normally(
    payload: dict[str, Any],
    expected_status: str,
    expected_eligible: bool,
) -> None:
    parsed = parse_graduation_status(payload)

    assert parsed["status"] == expected_status
    assert parsed["eligible"] is expected_eligible


@pytest.mark.parametrize(
    "payload",
    [
        {"status": 500},
        {"status": "500"},
        {"type": "bachelor", "status": 500},
        {"type": "bachelor", "status": "500"},
        {"ProblemDetails": {"title": "Server error", "status": 500}},
        {"Problem": {"title": "Server error"}},
        {"RFC7807": {"title": "Server error"}},
        {
            "type": "https://tools.ietf.org/html/rfc7231#section-6.6.1",
            "title": "Internal Server Error",
            "status": 500,
        },
        {
            "type": "https://tools.ietf.org/html/rfc7231#section-6.6.1",
            "title": "Internal Server Error",
            "status": "500",
        },
        {"type": "about:blank", "detail": "Bad Request", "status": "graduated"},
        {"type": "ProblemDetails", "traceId": "trace-1", "status": "graduated"},
        {"success": False, "status": "graduated"},
        {"ok": False, "status": "graduated"},
        {"code": 500, "status": "graduated"},
        {"error": "session expired", "status": "graduated"},
    ],
)
def test_issue15_v13_error_envelopes_and_status_codes_remain_rejected(
    payload: dict[str, Any],
) -> None:
    with pytest.raises(AppError) as err:
        parse_graduation_status(payload)

    assert err.value.code == "urp_parse_error"
