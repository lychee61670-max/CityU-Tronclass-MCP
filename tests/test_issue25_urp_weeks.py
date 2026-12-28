"""Issue #25: date selection must agree with the reported URP week."""

import httpx
import pytest
from test_urp_services import SAMPLE_SIR_HTML
from test_v093_p2_21 import _tutoring_client
from test_v093_p2_24 import _schedule_page, _timetable_client

from cityu_tronclass_mcp.errors import AppError


@pytest.mark.parametrize(
    ("monday", "friday"),
    [("21/12/2026", "25/12/2026"), ("21/12/2026", ""), ("", "25/12/2026")],
)
def test_tutoring_requested_week_matches_query(monday: str, friday: str) -> None:
    captured = {}
    payload = {"Sirs": [], "TimePeriods": []}
    client = _tutoring_client(SAMPLE_SIR_HTML, payload, captured=captured)
    result = client.search_teacher_tutoring(monday_date=monday, friday_date=friday)
    assert captured["mondayDate"] == "21/12/2026"
    assert captured["fridayDate"] == "25/12/2026"
    days = result["week_days"]
    assert [day["Date"] for day in days] == [f"{day}/12/2026" for day in range(21, 26)]
    assert days[0]["WeekDayName"] == "星期一"
    assert days[-1]["WeekDayName"] == "星期五"
    assert result["teachers"] == result["time_periods"] == []


def test_tutoring_preserves_weekday_names_and_derives_dates_across_years() -> None:
    html = SAMPLE_SIR_HTML.replace('"星期五",', '"星期五","WeekDayEName":"Friday",')
    captured = {}
    client = _tutoring_client(html, {"Sirs": []}, captured=captured)
    result = client.search_teacher_tutoring(scope="all_teachers", monday_date="28/12/2026")
    assert captured["fridayDate"] == "1/1/2027"
    assert result["week_days"][-1] == {
        "WeekDayName": "星期五",
        "WeekDayEName": "Friday",
        "Date": "1/1/2027",
    }
    result = client.search_teacher_tutoring(friday_date="01/01/2027")
    assert result["week_days"][0]["Date"] == captured["mondayDate"] == "28/12/2026"
    assert result["week_days"][-1]["Date"] == captured["fridayDate"] == "01/01/2027"


@pytest.mark.parametrize(
    ("monday", "friday", "code"),
    [
        ("21/12/2026", "18/12/2026", "invalid_date_range"),
        ("21/12/2026", "01/01/2027", "invalid_date_range"),
        ("22/12/2026", "", "invalid_date_range"),
        ("", "31/02/2026", "invalid_date"),
    ],
)
def test_invalid_tutoring_week_skips_query(monday: str, friday: str, code: str) -> None:
    captured = {}
    client = _tutoring_client(SAMPLE_SIR_HTML, {"Sirs": []}, captured=captured)
    with pytest.raises(AppError) as error:
        client.search_teacher_tutoring(monday_date=monday, friday_date=friday)
    assert error.value.code == code
    assert not captured


def _two_week_timetable(second_start: str):
    page = _schedule_page(
        weeks_rows=f"""
        <tr><td><a href="javascript:__doPostBack('wk1','')">Week 1 7/9/2026</a></td></tr>
        <tr><td><a href="javascript:__doPostBack('wk2','')">Week 2 {second_start}</a></td></tr>
    """
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(200, text=page)

    return _timetable_client(handler)


@pytest.mark.parametrize("second_start", ["", "31/9/2026"])
def test_timetable_filter_cannot_skip_undated_week(second_start: str) -> None:
    client = _two_week_timetable(second_start)
    with pytest.raises(AppError) as error:
        client.fetch_semester_timetable(scope="semester", start_date="2026-09-07", end_date="2026-09-20")
    assert error.value.code == "urp_parse_error"
    assert "第 2 週" in error.value.message


def test_timetable_filter_excludes_known_later_week() -> None:
    client = _two_week_timetable("14/9/2026")
    result = client.fetch_semester_timetable(scope="semester", end_date="2026-09-13")
    assert result["total_weeks_in_semester"] == 2
    assert result["weeks_scanned"] == result["session_count"] == 1
