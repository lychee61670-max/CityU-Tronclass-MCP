"""BUG-15: unknown non-empty survey envelopes must not silently mean no plans."""

from __future__ import annotations

from typing import Any

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import parse_survey_plans


def _assert_survey_parse_error(payload: Any) -> None:
    with pytest.raises(AppError) as err:
        parse_survey_plans(payload)
    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "payload",
    [
        {"msg": "Token expired"},
        {"errmsg": "系統異常", "result": "fail"},
        {"reason": "session timeout"},
        {"result": "error"},
        {"err": "unauthorized"},
        {"retMsg": "登入逾時"},
        {"message": "service unavailable"},
        {"status": "ok"},
        {"code": 200},
        {"foo": "bar"},
        {"msg": "Token expired", "code": 200},
        {"result": "fail", "data": None},
    ],
)
def test_bug15_unknown_nonempty_dict_raises_parse_error(payload: Any) -> None:
    _assert_survey_parse_error(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"success": False, "data": []},
        {"ok": 0, "plans": []},
        {"success": "false", "items": []},
        {"data": None},
        {"items": None},
        {"ProblemDetails": {"title": "Server error", "status": 500}},
        {
            "type": "https://tools.ietf.org/html/rfc7231#section-6.5.1",
            "title": "An error occurred",
        },
        {"code": 500, "data": []},
    ],
)
def test_bug15_existing_failure_envelopes_still_raise(payload: Any) -> None:
    _assert_survey_parse_error(payload)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({}, []),
        ({"data": []}, []),
        ({"code": 200, "data": []}, []),
        ({"code": "200", "items": []}, []),
        ({"status": "ok", "plans": []}, []),
    ],
)
def test_bug15_valid_envelopes_and_empty_dict_still_return(
    payload: Any, expected: list[dict[str, Any]]
) -> None:
    assert parse_survey_plans(payload) == expected


def test_bug15_bare_list_and_valid_data_still_return() -> None:
    assert parse_survey_plans([]) == []
    assert parse_survey_plans([{"id": "p1", "name": "課程評價"}]) == [
        {"plan_id": "p1", "name": "課程評價"}
    ]
    plans = parse_survey_plans(
        {"code": 200, "data": [{"id": "p2", "name": "Teaching evaluation"}]}
    )
    assert len(plans) == 1
    assert plans[0]["plan_id"] == "p2"
