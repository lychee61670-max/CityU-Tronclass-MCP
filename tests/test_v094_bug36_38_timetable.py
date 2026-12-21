"""Regression tests for Issue #14 P2 BUG-36/37/38 in URP timetable parsing."""

from __future__ import annotations

import httpx
import pytest
from bs4 import BeautifulSoup

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_timetable import (
    TimetableSession,
    UrpTimetableClient,
    _match_option_value,
    _safe_semester_key,
    _safe_year_key,
    _selected_option_of,
    extract_aspnet_form_state,
    merge_adjacent_sessions,
    option_value,
    parse_weekly_schedule_table,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _session(start_time: str, end_time: str, *, course_name: str = "Finance") -> TimetableSession:
    return TimetableSession(
        date="2026-09-07",
        weekday=1,
        start_time=start_time,
        end_time=end_time,
        course_name=course_name,
    )


def test_bug36_merge_overlapping_same_course_sessions() -> None:
    merged = merge_adjacent_sessions(
        [_session("09:00", "11:00"), _session("10:00", "11:45")],
        max_gap_minutes=15,
    )
    assert len(merged) == 1
    assert (merged[0].start_time, merged[0].end_time) == ("09:00", "11:45")

    # A contained overlapping session must not shorten the merged end time.
    contained = merge_adjacent_sessions(
        [_session("09:00", "11:00"), _session("10:00", "10:30")],
        max_gap_minutes=15,
    )
    assert len(contained) == 1
    assert (contained[0].start_time, contained[0].end_time) == ("09:00", "11:00")

    # Gaps above the threshold still stay separate, regardless of input order.
    separated = merge_adjacent_sessions(
        [_session("10:20", "11:45"), _session("09:00", "10:00")],
        max_gap_minutes=15,
    )
    assert [(item.start_time, item.end_time) for item in separated] == [
        ("09:00", "10:00"),
        ("10:20", "11:45"),
    ]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("09:00", "bad"), ("10:00", "11:00")),
        (("09:00", "10:00"), ("10:05", "bad")),
        (("bad", "bad"), ("worse", "worse")),
        (("09:00", "10:00"), ("bad", "11:00")),
    ],
)
def test_bug36_merge_guards_sentinel_time_keys(
    first: tuple[str, str], second: tuple[str, str]
) -> None:
    merged = merge_adjacent_sessions(
        [_session(*first), _session(*second)],
        max_gap_minutes=10**6,
    )
    assert len(merged) == 2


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
def test_bug37_weekday_tail_parses_english_full_and_abbreviated_tokens(token: str) -> None:
    html = f"""
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr><th></th><th>26/9/2026<br/>{token} Mid-Autumn Festival</th></tr>
      <tr><td>09:00 - 10:15</td><td></td></tr>
    </table>
    """
    _, holidays = parse_weekly_schedule_table(BeautifulSoup(html, "html.parser"))
    assert holidays == [{"date": "2026-09-26", "label": "Mid-Autumn Festival"}]


def test_bug37_english_holiday_notes_attach_to_sessions_and_keep_chinese() -> None:
    html = """
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr>
        <th></th>
        <th>26/9/2026<br/>Saturday, Mid-Autumn Festival</th>
        <th>27/9/2026<br/>Sun</th>
        <th>28/9/2026<br/>Monday</th>
        <th>20/9/2026<br/>星期日</th>
        <th>21/9/2026<br/>星期一 中秋節翌日</th>
      </tr>
      <tr>
        <td>09:00 - 10:15</td>
        <td class="Used"><div><span>Finance<br/>Prof<br/>G101</span></div></td>
        <td></td>
        <td></td>
        <td></td>
        <td></td>
      </tr>
    </table>
    """
    sessions, holidays = parse_weekly_schedule_table(BeautifulSoup(html, "html.parser"))
    assert holidays == [
        {"date": "2026-09-26", "label": "Mid-Autumn Festival"},
        {"date": "2026-09-21", "label": "中秋節翌日"},
    ]
    assert len(sessions) == 1
    assert sessions[0].holiday_note == "Mid-Autumn Festival"


def test_bug37_weekday_abbreviations_do_not_match_inside_words() -> None:
    html = """
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr><th></th><th>26/9/2026<br/>Sunshine Day</th><th>27/9/2026<br/>Saturday</th></tr>
      <tr><td>09:00 - 10:15</td><td></td><td></td></tr>
    </table>
    """
    _, holidays = parse_weekly_schedule_table(BeautifulSoup(html, "html.parser"))
    assert holidays == []


def test_bug38_extract_aspnet_form_state_skips_disabled_options_and_optgroups() -> None:
    soup = BeautifulSoup(
        """
        <form>
          <select name="year">
            <option value="" selected disabled>請選擇</option>
            <optgroup label="舊學年" disabled>
              <option value="2024" selected>2024</option>
            </optgroup>
            <option value="2026">2026</option>
          </select>
          <select name="semester">
            <option value="30" selected disabled>第三學期</option>
            <optgroup label="停開" disabled>
              <option value="10:30" selected>暑期</option>
            </optgroup>
            <option value="10:10">第一學期</option>
            <option value="10:20" selected>第二學期</option>
          </select>
          <select name="label_only">
            <option disabled>請選擇</option>
            <option>第一學期</option>
          </select>
          <select name="all_disabled">
            <option value="" disabled selected>請選擇</option>
            <optgroup label="舊" disabled><option value="2024">2024</option></optgroup>
          </select>
          <select name="disabled_select" disabled>
            <option value="x" selected>x</option>
          </select>
        </form>
        """,
        "html.parser",
    )
    assert extract_aspnet_form_state(soup) == {
        "year": "2026",
        "semester": "10:20",
        "label_only": "第一學期",
    }


def test_bug38_selected_option_of_skips_disabled_options_and_optgroups() -> None:
    assert _selected_option_of(None) is None

    fallback_select = BeautifulSoup(
        """
        <select>
          <option value="" selected disabled>請選擇</option>
          <optgroup label="舊" disabled><option value="2024" selected>2024</option></optgroup>
          <option value="2026">2026</option>
        </select>
        """,
        "html.parser",
    ).find("select")
    assert fallback_select is not None
    assert option_value(_selected_option_of(fallback_select)) == "2026"

    explicit_select = BeautifulSoup(
        """
        <select>
          <option value="" disabled>請選擇</option>
          <optgroup label="舊" disabled><option value="2024" selected>2024</option></optgroup>
          <option value="2025">2025</option>
          <option value="2026" selected>2026</option>
        </select>
        """,
        "html.parser",
    ).find("select")
    assert explicit_select is not None
    assert option_value(_selected_option_of(explicit_select)) == "2026"

    all_disabled = BeautifulSoup(
        """
        <select>
          <option value="" disabled selected>請選擇</option>
          <optgroup label="舊" disabled><option value="2024" selected>2024</option></optgroup>
        </select>
        """,
        "html.parser",
    ).find("select")
    assert all_disabled is not None
    assert _selected_option_of(all_disabled) is None


def test_bug38_match_option_value_skips_disabled_options_and_optgroups() -> None:
    soup = BeautifulSoup(
        """
        <select>
          <option value="" disabled selected>請選擇</option>
          <option value="2027" disabled>2027</option>
          <option value="2027-2028">2027-2028</option>
          <optgroup label="舊" disabled><option value="2024">2024</option></optgroup>
          <option value="2026">2026</option>
        </select>
        """,
        "html.parser",
    )
    options = soup.find("select").find_all("option")
    assert _match_option_value(options, "2027", exact_value="2027", key_fn=_safe_year_key) == "2027-2028"
    assert _match_option_value(options, "2024", key_fn=_safe_year_key) == ""
    assert _match_option_value(options, "9999", exact_value="2027", key_fn=_safe_year_key) == ""
    assert _match_option_value(options, "2026", exact_value="2026", key_fn=_safe_year_key) == "2026"

    semester_soup = BeautifulSoup(
        """
        <select>
          <option value="10:20" disabled selected>第二學期</option>
          <option value="20">第二學期</option>
        </select>
        """,
        "html.parser",
    )
    semester_options = semester_soup.find("select").find_all("option")
    assert _match_option_value(semester_options, "10:20", key_fn=_safe_semester_key) == "20"


class _AppTc:
    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        if "課表" in keywords:
            return "https://urp.cityu.edu.mo/ClassManagement/Pages/OuterStudWeeklySchedule.aspx"
        return None


def _seed_urp_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST)],
            auth_method="browser_sso",
        )
    )
    return vault


def test_bug38_fetch_semester_timetable_ignores_disabled_schedule_options() -> None:
    page_html = """
    <html><body><form action="./OuterStudWeeklySchedule.aspx">
      <input type="hidden" name="__VIEWSTATE" value="vs1" />
      <select id="ContentPlaceHolder1_ddlOpenSemeYear" name="Main$Year">
        <option value="" disabled selected>請選擇</option>
        <option value="2026">2026</option>
        <option value="2027" disabled>2027</option>
        <optgroup label="舊學年" disabled><option value="2024">2024</option></optgroup>
      </select>
      <select id="ContentPlaceHolder1_ddlOpenSemeSter" name="Main$Sem">
        <option value="" disabled selected>請選擇</option>
        <option value="10:10">第一學期</option>
        <option value="10:20" disabled>第二學期</option>
        <optgroup label="停開" disabled><option value="10:30">第三學期</option></optgroup>
      </select>
      <table id="ContentPlaceHolder1_gvWeeks">
        <tr><td><a href="javascript:__doPostBack('wk1','')">第1周 7/9/2026</a></td></tr>
      </table>
      <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
        <tr><th></th><th>7/9/2026<br/>Monday Mid-Autumn Festival</th></tr>
        <tr>
          <td>09:00 - 10:15</td>
          <td class="Used"><div><span>Finance<br/>Prof<br/>G101</span></div></td>
        </tr>
      </table>
    </form></body></html>
    """
    posted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posted.append(request.content.decode())
        return httpx.Response(200, text=page_html)

    client = UrpTimetableClient(
        _seed_urp_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_AppTc(),  # type: ignore[arg-type]
    )
    for kwargs in (
        {"academic_year": "2027"},
        {"academic_year": "2024"},
        {"semester": "10:20"},
        {"semester": "2"},
    ):
        with pytest.raises(AppError) as unavailable:
            client.fetch_semester_timetable(**kwargs)
        assert unavailable.value.code == "semester_not_available"
    assert posted == []

    result = client.fetch_semester_timetable(academic_year="2026", semester="1", scope="semester")
    assert result["ok"] is True
    assert result["academic_year"] == "2026"
    assert result["semester_code"] == "10:10"
    assert result["holidays"] == [{"date": "2026-09-07", "label": "Mid-Autumn Festival"}]
    assert result["sessions"][0]["holiday_note"] == "Mid-Autumn Festival"
    assert posted == []
