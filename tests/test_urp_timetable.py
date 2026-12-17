"""Offline tests for CityU URP timetable HTML parsing, merging, and .ics export."""

from __future__ import annotations

from bs4 import BeautifulSoup
from icalendar import Calendar

from cityu_tronclass_mcp.ics_export import build_sessions_ics
from cityu_tronclass_mcp.urp_timetable import (
    merge_adjacent_sessions,
    normalize_academic_year,
    normalize_semester_code,
    parse_week_list,
    parse_weekly_schedule_table,
)

SAMPLE_URP_HTML = """
<html><body>
<form action="./OuterStudWeeklySchedule.aspx">
  <input type="hidden" name="__VIEWSTATE" value="vs123" />
  <select name="ctl00$ContentPlaceHolder1$ddlOpenSemeYear" id="ContentPlaceHolder1_ddlOpenSemeYear">
    <option value="2026" selected="selected">2026</option>
  </select>
  <select name="ctl00$ContentPlaceHolder1$ddlOpenSemeSter" id="ContentPlaceHolder1_ddlOpenSemeSter">
    <option value="10:10" selected="selected">第一學期</option>
    <option value="10:20">第二學期</option>
  </select>

  <table id="ContentPlaceHolder1_gvWeeks">
    <tr><td><a href="javascript:__doPostBack('ctl00$ContentPlaceHolder1$gvWeeks$ctl02$lbDayRange','')">第1周 16/8/2026</a></td></tr>
    <tr><td><a href="javascript:__doPostBack('ctl00$ContentPlaceHolder1$gvWeeks$ctl07$lbDayRange','')">第6周 20/9/2026</a></td></tr>
  </table>

  <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule" class="WeekOfTimetable">
    <tr>
      <th></th>
      <th>20/9/2026<br/>星期日</th>
      <th>21/9/2026<br/>星期一</th>
      <th>26/9/2026<br/>星期六 中秋節翌日</th>
    </tr>
    <tr>
      <td>09:00 - 10:15</td>
      <td></td>
      <td class="Used" rowspan="1"><div><span class="highlight">投資學<br/>陳老師<br/>GDC-G402</span></div></td>
      <td class="Used" rowspan="2"><div><span class="highlight">計量經濟學<br/>李老師<br/>GDC-G2216</span></div></td>
    </tr>
    <tr>
      <td>10:30 - 11:45</td>
      <td></td>
      <td class="Used" rowspan="1"><div><span class="highlight">投資學<br/>陳老師<br/>GDC-G402</span></div></td>
    </tr>
  </table>
</form>
</body></html>
"""


def test_normalize_year_and_semester() -> None:
    assert normalize_academic_year("2026-2027") == "2026"
    assert normalize_academic_year("") == ""
    assert normalize_semester_code("1") == "10:10"
    assert normalize_semester_code("第二學期") == "10:20"
    assert normalize_semester_code("") == ""


def test_parse_urp_weeks_schedule_merge_and_ics() -> None:
    soup = BeautifulSoup(SAMPLE_URP_HTML, "html.parser")
    weeks = parse_week_list(soup)
    assert [(w.week_number, w.start_date) for w in weeks] == [(1, "2026-08-16"), (6, "2026-09-20")]

    sessions, holidays = parse_weekly_schedule_table(soup, week_label="第6周")
    assert holidays == [{"date": "2026-09-26", "label": "中秋節翌日"}]
    assert len(sessions) == 3

    # Verify rowspan=2 spanned both 09:00-10:15 and 10:30-11:45 -> 09:00 to 11:45
    sat_session = [s for s in sessions if s.date == "2026-09-26"][0]
    assert (sat_session.start_time, sat_session.end_time) == ("09:00", "11:45")
    assert sat_session.holiday_note == "中秋節翌日"

    # Merge adjacent Monday slots (10:15 -> 10:30 = 15 min gap)
    merged = merge_adjacent_sessions(sessions, max_gap_minutes=15)
    assert len(merged) == 2
    mon_session = [s for s in merged if s.date == "2026-09-21"][0]
    assert (mon_session.start_time, mon_session.end_time) == ("09:00", "11:45")
    assert mon_session.course_name == "投資學"

    ics_text, summary = build_sessions_ics(merged, reminder_minutes=15)
    assert summary["events_created"] == 2
    cal = Calendar.from_ical(ics_text)
    events = [comp for comp in cal.walk() if comp.name == "VEVENT"]
    assert len(events) == 2
    assert str(events[0].get("SUMMARY")) == "投資學"
    assert str(events[0].get("LOCATION")) == "GDC-G402"


def test_parse_collision_and_cancelled_makeup_cells() -> None:
    collision_html = """
    <html><body>
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr><th></th><th>5/11/2026<br/>星期四</th></tr>
      <tr>
        <td>15:00 - 16:15</td>
        <td class="Collision" rowspan="1">
          <div style="background-color:#cccccc;"><span>15:00 - 16:15</span><br/>
            <div style="background-color:#cccccc;"><span>中西哲學比較<br/>施養正<br/>TC-WLG102<br/><span style="color:red;">停課</span></span></div>
          </div>
          <div><span class="highlight">15:00 - 16:15</span><br/>
            <div><span class="highlight">金融經濟學導論<br/>唐樂文<br/>GDC-G402</span></div>
          </div>
          <div><span class="highlight">15:00 - 16:15</span><br/>
            <div><span class="highlight">中西哲學比較<br/>施養正<br/>GDC-G404<br/><span style="color:#009933;">補課</span></span></div>
          </div>
        </td>
      </tr>
    </table>
    </body></html>
    """
    soup = BeautifulSoup(collision_html, "html.parser")
    sessions, _ = parse_weekly_schedule_table(soup, week_label="第12周")
    assert len(sessions) == 3
    assert all(not s.course_name.startswith("15:00") for s in sessions)
    cancelled = [s for s in sessions if s.is_cancelled]
    makeup = [s for s in sessions if s.session_tag == "補課"]
    assert len(cancelled) == 1 and cancelled[0].location == "TC-WLG102"
    assert len(makeup) == 1 and makeup[0].location == "GDC-G404"

    ics_text, summary = build_sessions_ics(sessions, reminder_minutes=15)
    assert summary["events_created"] == 2
    assert summary["skipped_cancelled_count"] == 1
    assert "[補課] 中西哲學比較" in ics_text
