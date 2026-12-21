"""Regression tests for Issue #15 V-12 weekday-first headers with dates."""

from __future__ import annotations

import pytest
from bs4 import BeautifulSoup

from cityu_tronclass_mcp.urp_timetable import parse_weekly_schedule_table


def _parse_single_day(header_html: str):
    html = f"""
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr><th></th><th>{header_html}</th></tr>
      <tr>
        <td>09:00 - 10:15</td>
        <td class="Used"><div><span>Finance<br/>Prof<br/>G101</span></div></td>
      </tr>
    </table>
    """
    return parse_weekly_schedule_table(BeautifulSoup(html, "html.parser"))


@pytest.mark.parametrize(
    ("header", "expected_date", "expected_weekday"),
    [
        ("Mon 14/09/2026", "2026-09-14", 1),
        ("Monday 14/09/2026", "2026-09-14", 1),
        ("Monday, 14/09/2026", "2026-09-14", 1),
        ("Mon. 14/09/2026", "2026-09-14", 1),
        ("Tuesday, 15/09/2026", "2026-09-15", 2),
        ("Tues 15/09/2026", "2026-09-15", 2),
        ("Wed 16/09/2026", "2026-09-16", 3),
        ("Thursday 17/09/2026", "2026-09-17", 4),
        ("Fri 18/09/2026", "2026-09-18", 5),
        ("Sat 19/09/2026", "2026-09-19", 6),
        ("Sunday 20/09/2026", "2026-09-20", 7),
        ("星期一 14/09/2026", "2026-09-14", 1),
        ("星期二，15/09/2026", "2026-09-15", 2),
        ("星期三 16/09/2026", "2026-09-16", 3),
        ("星期六 19/09/2026", "2026-09-19", 6),
        ("星期日 20/09/2026", "2026-09-20", 7),
        ("星期天 20/09/2026", "2026-09-20", 7),
    ],
)
def test_weekday_first_date_headers_are_not_holidays(
    header: str,
    expected_date: str,
    expected_weekday: int,
) -> None:
    sessions, holidays = _parse_single_day(header)

    assert holidays == []
    assert len(sessions) == 1
    assert sessions[0].date == expected_date
    assert sessions[0].weekday == expected_weekday
    assert sessions[0].holiday_note == ""


@pytest.mark.parametrize(
    ("header", "expected_date", "expected_label"),
    [
        ("Mon 14/09/2026 Mid-Autumn Festival", "2026-09-14", "Mid-Autumn Festival"),
        ("Monday, 14/09/2026, Mid-Autumn Festival", "2026-09-14", "Mid-Autumn Festival"),
        ("Tuesday, 15/09/2026 National Day", "2026-09-15", "National Day"),
        ("星期一 14/09/2026 中秋節翌日", "2026-09-14", "中秋節翌日"),
        ("星期一，14/09/2026，中秋節翌日", "2026-09-14", "中秋節翌日"),
        (
            "Saturday, 26/09/2026, Mid-Autumn Festival",
            "2026-09-26",
            "Mid-Autumn Festival",
        ),
    ],
)
def test_weekday_date_headers_keep_trailing_holiday_text(
    header: str,
    expected_date: str,
    expected_label: str,
) -> None:
    sessions, holidays = _parse_single_day(header)

    assert holidays == [{"date": expected_date, "label": expected_label}]
    assert len(sessions) == 1
    assert sessions[0].date == expected_date
    assert sessions[0].holiday_note == expected_label


@pytest.mark.parametrize(
    "token",
    [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
        "Mon",
        "Tue",
        "Tues",
        "Wed",
        "Weds",
        "Thu",
        "Thur",
        "Thurs",
        "Fri",
        "Sat",
        "Sun",
        "saturday",
        "SAT",
        "Sat.",
        "Thurs.",
    ],
)
def test_bug37_weekday_tail_with_holiday_note_is_preserved(token: str) -> None:
    sessions, holidays = _parse_single_day(f"26/9/2026<br/>{token} Mid-Autumn Festival")

    assert holidays == [{"date": "2026-09-26", "label": "Mid-Autumn Festival"}]
    assert len(sessions) == 1
    assert sessions[0].holiday_note == "Mid-Autumn Festival"


@pytest.mark.parametrize(
    ("header", "expected_date", "expected_label"),
    [
        ("26/9/2026<br/>Saturday, Mid-Autumn Festival", "2026-09-26", "Mid-Autumn Festival"),
        ("21/9/2026<br/>星期一 中秋節翌日", "2026-09-21", "中秋節翌日"),
        ("26/9/2026<br/>星期六 中秋節翌日", "2026-09-26", "中秋節翌日"),
    ],
)
def test_date_first_weekday_holiday_notes_are_preserved(
    header: str,
    expected_date: str,
    expected_label: str,
) -> None:
    sessions, holidays = _parse_single_day(header)

    assert holidays == [{"date": expected_date, "label": expected_label}]
    assert len(sessions) == 1
    assert sessions[0].date == expected_date
    assert sessions[0].holiday_note == expected_label


@pytest.mark.parametrize(
    "header",
    [
        "26/9/2026<br/>Sunshine Day",
        "26/9/2026<br/>Saturday",
        "26/9/2026<br/>Sat",
        "26/9/2026<br/>Sat.",
        "26/9/2026<br/>Sunday",
        "26/9/2026<br/>星期日",
        "20/9/2026<br/>星期一",
        "26/9/2026<br/>Sunshine Day, Sat",
    ],
)
def test_weekday_words_without_holiday_tail_do_not_create_holidays(header: str) -> None:
    sessions, holidays = _parse_single_day(header)

    assert holidays == []
    assert len(sessions) == 1
    assert sessions[0].holiday_note == ""


def test_weekday_date_header_keeps_date_parsing_for_sessions() -> None:
    sessions, holidays = _parse_single_day("Mon 14/09/2026")

    assert holidays == []
    assert [(item.date, item.weekday) for item in sessions] == [("2026-09-14", 1)]
    assert sessions[0].course_name == "Finance"
