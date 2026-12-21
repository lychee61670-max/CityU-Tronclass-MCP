"""P2-22 residual: survey envelopes must accept success error-code tokens."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import parse_survey_plans


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("errorCode", "0"),
        ("ErrorCode", "0"),
        ("error_code", "0"),
        ("errCode", "0"),
        ("ErrCode", "00"),
        ("errorCode", "0000"),
        ("errorCode", "+0"),
        ("errorCode", "-0"),
        ("errorCode", "OK"),
        ("errorCode", "Success"),
        ("errCode", " 0 "),
        ("errorCode", 0),
        ("errorCode", False),
        ("errorCode", None),
        ("errorCode", ""),
    ],
)
def test_p2_22_survey_success_error_code_tokens_are_not_errors(
    key: str,
    value: object,
) -> None:
    assert parse_survey_plans({key: value, "data": []}) == []
    plans = parse_survey_plans(
        {
            key: value,
            "data": [{"id": "PLAN1", "name": "課程評價", "academicYear": 2026}],
        }
    )
    assert len(plans) == 1
    assert plans[0]["plan_id"] == "PLAN1"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("errorCode", "E42"),
        ("ErrorCode", "500"),
        ("error_code", "1"),
        ("errCode", "0x1"),
        ("errorCode", 500),
        ("errorCode", True),
        ("errorCode", ["E42"]),
        ("error", "boom"),
        ("Errors", ["invalid user"]),
    ],
)
def test_p2_22_survey_real_error_codes_and_errors_still_raise(
    key: str,
    value: object,
) -> None:
    with pytest.raises(AppError) as err:
        parse_survey_plans({key: value, "data": []})
    assert err.value.code == "urp_parse_error"


def test_p2_22_survey_success_error_code_with_non_list_data_still_raises() -> None:
    with pytest.raises(AppError) as err:
        parse_survey_plans({"errorCode": "0", "data": "not-a-list"})
    assert err.value.code == "urp_parse_error"
