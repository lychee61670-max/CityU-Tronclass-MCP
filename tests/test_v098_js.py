"""Regression tests for URP script comments and seminar room booking dates."""

from datetime import date

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import extract_js_json_assignment, parse_student_registration_html
from cityu_tronclass_mcp.urp_rooms import parse_room_booking_config, resolve_room_campus


@pytest.mark.parametrize(
    "prefix",
    [
        'const quote = /"/g;',
        r"str.replace(/['/]/g, '');",
        r"const escape = /\/`/;",
        "const ratio = total / count;",
    ],
)
def test_registration_skips_comments_after_regex_or_division(prefix):
    html = f"""<script>
        {prefix} // $scope.registerData = [];
        /* $scope.registerData = [1]; */
        $scope.registerData = [{{"term": 2, "note": "a//b"}}];
    </script>"""
    assert extract_js_json_assignment(html, "registerData") == [{"term": 2, "note": "a//b"}]


def test_commented_registration_is_not_an_empty_result():
    with pytest.raises(AppError) as exc:
        parse_student_registration_html('const re = /"/g; // $scope.registerData = [];')
    assert exc.value.code == "urp_parse_error"


@pytest.mark.parametrize("active", [True, False])
def test_room_booking_dates_ignore_commented_settings(monkeypatch, active):
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_today", lambda: date(2026, 12, 30))
    script = """
        $scope.openTimes = [{"DayOfWeeks":[1], "StartTime":{"Hour":8,"Minute":0},
                             "EndTime":{"Hour":18,"Minute":0}}];
        // $scope.startMinDate = new Date(2020,0,1);
        /* $scope.dateLimitRange = 1; */
    """
    if active:
        script += """
            $scope.startMinDate = new Date(2027,2-1,3);
            $scope.dateLimitRange = 4;
        """
    config = parse_room_booking_config(f"<script>{script}</script>", resolve_room_campus("taipa"))
    assert config.booking_start == (date(2027, 2, 3) if active else date(2026, 12, 30))
    assert config.date_limit_days == (4 if active else 6)
