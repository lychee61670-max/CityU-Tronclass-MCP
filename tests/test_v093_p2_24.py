"""Regression tests for Issue #13 P2-24 timetable semester/week parsing and postbacks."""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest
from bs4 import BeautifulSoup

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import SEMESTER_LABELS, format_semester_code
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.urp_timetable import (
    UrpTimetableClient,
    normalize_semester_code,
    parse_week_list,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


class _AppTc:
    def __init__(self, urls: dict[str, str]) -> None:
        self.urls = urls

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.urls:
                return self.urls[keyword]
        return None


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp",
                    domain=config.URP_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _timetable_client(handler: object) -> UrpTimetableClient:
    return UrpTimetableClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        tronclass=_AppTc(
            {"課表": "https://urp.cityu.edu.mo/ClassManagement/Pages/OuterStudWeeklySchedule.aspx"}
        ),  # type: ignore[arg-type]
    )


def _schedule_page(
    *,
    year_name: str = "Main$Year",
    sem_name: str = "Main$Sem",
    year_value: str = "2026",
    sem_value: str = "10:10",
    viewstate: str = "vs1",
    weeks_rows: str | None = None,
    include_schedule: bool = True,
    schedule_first_date: str = "7/9/2026",
    schedule_body: str | None = None,
) -> str:
    if weeks_rows is None:
        weeks_rows = "<tr><td><a href=\"javascript:__doPostBack('wk1','')\">Week 1 7/9/2026</a></td></tr>"
    year_options = "".join(
        f'<option value="{value}" {"selected" if value == year_value else ""}>{value}</option>'
        for value in ("2026", "2027")
    )
    semester_options = (
        f'<option value="10:10" {"selected" if sem_value == "10:10" else ""}>第一學期</option>'
        f'<option value="10:20" {"selected" if sem_value == "10:20" else ""}>第二學期</option>'
        f'<option value="30" {"selected" if sem_value == "30" else ""}>第三學期</option>'
    )
    schedule = ""
    if include_schedule:
        if schedule_body is None:
            schedule_body = (
                "<tr><td>09:00 - 10:15</td>"
                '<td class="Used"><div><span>CourseA<br/>Prof<br/>RoomA</span></div></td></tr>'
            )
        schedule = f"""
        <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
          <tr><th></th><th>{schedule_first_date}<br/>星期一</th></tr>
          {schedule_body}
        </table>
        """
    return f"""
    <html><body><form action="./OuterStudWeeklySchedule.aspx">
      <input type="hidden" name="__VIEWSTATE" value="{viewstate}" />
      <select id="ContentPlaceHolder1_ddlOpenSemeYear" name="{year_name}">
        {year_options}
      </select>
      <select id="ContentPlaceHolder1_ddlOpenSemeSter" name="{sem_name}">
        {semester_options}
      </select>
      <table id="ContentPlaceHolder1_gvWeeks">{weeks_rows}</table>
      {schedule}
    </form></body></html>
    """


@pytest.mark.parametrize(
    "raw",
    [
        "3",
        "30",
        "10:30",
        "third",
        "THIRD",
        "sem3",
        "term3",
        "第三學期",
        "第三学期",
        "暑期",
        "暑期學期",
        "暑期学期",
        "夏季學期",
        "夏季学期",
        "summer",
        "Summer Term",
        " summer semester ",
    ],
)
def test_p2_24_normalize_third_and_summer_semester(raw: str) -> None:
    assert normalize_semester_code(raw) == "10:30"


def test_p2_24_normalize_third_matches_semester_labels_and_rejects_unknown() -> None:
    assert SEMESTER_LABELS["30"] == "第三學期"
    assert format_semester_code("30") == "第三學期"
    assert normalize_semester_code("第一學期") == "10:10"
    assert normalize_semester_code("第二學期") == "10:20"
    with pytest.raises(AppError) as err:
        normalize_semester_code("invalid")
    assert err.value.code == "invalid_semester"
    assert "10:30" in err.value.hint


def test_p2_24_parse_week_list_english_labels_and_header_safe_fallback() -> None:
    english = BeautifulSoup(
        """
        <table id="ContentPlaceHolder1_gvWeeks">
          <tr><th>Week</th><th>Date</th></tr>
          <tr><td><a href="javascript:__doPostBack('w1','')">Week 1 7/9/2026</a></td></tr>
          <tr><td><a href="javascript:__doPostBack('w2','')">week 2 14/9/2026</a></td></tr>
          <tr><td><a href="javascript:__doPostBack('w10','')">WEEK 10 16/11/2026</a></td></tr>
        </table>
        """,
        "html.parser",
    )
    weeks = parse_week_list(english)
    assert [(w.week_number, w.start_date, w.event_target) for w in weeks] == [
        (1, "2026-09-07", "w1"),
        (2, "2026-09-14", "w2"),
        (10, "2026-11-16", "w10"),
    ]

    fallback = BeautifulSoup(
        """
        <table id="ContentPlaceHolder1_gvWeeks">
          <tr><th>週次</th><th>日期</th></tr>
          <tr><td><a href="javascript:__doPostBack('w1','')">7/9/2026</a></td></tr>
          <tr><td><a href="javascript:__doPostBack('w2','')">14/9/2026</a></td></tr>
          <tr><td>沒有可點擊連結的提示列</td></tr>
          <tr><td><a href="javascript:__doPostBack('w3','')">21/9/2026</a></td></tr>
        </table>
        """,
        "html.parser",
    )
    fallback_weeks = parse_week_list(fallback)
    assert [(w.week_number, w.start_date) for w in fallback_weeks] == [
        (1, "2026-09-07"),
        (2, "2026-09-14"),
        (3, "2026-09-21"),
    ]


def test_p2_24_fetch_uses_dynamic_event_target_refreshes_sem_field_and_supports_third() -> None:
    posted: list[dict[str, list[str]]] = []
    initial = _schedule_page(year_name="Main$Year", sem_name="Main$SemOld", viewstate="vs1")
    after_year = _schedule_page(
        year_name="Main$Year",
        sem_name="Main$SemNew",
        year_value="2027",
        sem_value="10:10",
        viewstate="vs2",
    )
    after_semester = _schedule_page(
        year_name="Main$Year",
        sem_name="Main$SemFinal",
        year_value="2027",
        sem_value="30",
        viewstate="vs3",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            form = parse_qs(request.content.decode())
            posted.append(form)
            event = form.get("__EVENTTARGET", [""])[0]
            if event == "Main$Year":
                assert form["Main$Year"] == ["2027"]
                assert form["__VIEWSTATE"] == ["vs1"]
                return httpx.Response(200, text=after_year)
            if event == "Main$SemNew":
                assert form["Main$SemNew"] == ["30"]
                assert form["__VIEWSTATE"] == ["vs2"]
                assert "Main$SemOld" not in form
                return httpx.Response(200, text=after_semester)
            raise AssertionError(f"unexpected postback target: {event}")
        return httpx.Response(200, text=initial)

    client = _timetable_client(handler)
    result = client.fetch_semester_timetable(academic_year="2027", semester="3", scope="week", week_number=1)
    assert [form["__EVENTTARGET"][0] for form in posted] == ["Main$Year", "Main$SemNew"]
    assert result["ok"] is True
    assert result["academic_year"] == "2027"
    assert result["semester_code"] == "10:30"
    assert result["semester_label"] == "第三學期"
    assert result["session_count"] == 1
    assert result["sessions"][0]["course_name"] == "CourseA"


def test_p2_24_tuition_accepts_third_semester_and_posts_30() -> None:
    posted: list[dict[str, list[str]]] = []
    get_html = """
    <html><body><form>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears" name="Main$Year">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme" name="Main$Seme">
        <option value="10" selected>第一學期</option>
        <option value="30">第三學期</option>
      </select>
    </form></body></html>
    """
    post_html = """
    <html><body>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears" name="Main$Year">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme" name="Main$Seme">
        <option value="30" selected>第三學期</option>
      </select>
      <table id="ContentPlaceHolder1_gvwBillItemList">
        <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
      </table>
      <table id="ContentPlaceHolder1_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
      </table>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            form = parse_qs(request.content.decode())
            posted.append(form)
            return httpx.Response(200, text=post_html)
        return httpx.Response(200, text=get_html)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_AppTc({"繳費專區": "https://urp.cityu.edu.mo/PaymentUpload.aspx"}),  # type: ignore[arg-type]
    )
    result = client.get_tuition_bills(semester="3")
    assert posted and posted[0]["Main$Seme"] == ["30"]
    assert result["semester_code"] == "30"
    assert result["semester_label"] == "第三學期"


@pytest.mark.parametrize(
    "page",
    [
        _schedule_page(
            weeks_rows=("<tr><td><a href=\"javascript:__doPostBack('wk1','')\">Week 1</a></td></tr>"),
            include_schedule=False,
        ),
        _schedule_page(
            weeks_rows=("<tr><td><a href=\"javascript:__doPostBack('wk1','')\">Week 1</a></td></tr>"),
            include_schedule=True,
            schedule_first_date="",
        ),
    ],
)
def test_p2_24_empty_week_start_date_raises_instead_of_silent_zero(page: str) -> None:
    post_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.method == "POST":
            post_count += 1
        return httpx.Response(200, text=page)

    client = _timetable_client(handler)
    with pytest.raises(AppError) as err:
        client.fetch_semester_timetable(scope="semester")
    assert err.value.code == "urp_parse_error"
    assert "缺少開始日期" in err.value.message
    assert post_count == 0


def test_p2_24_missing_schedule_table_after_postback_raises_instead_of_silent_zero() -> None:
    page = _schedule_page(include_schedule=False)
    post_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.method == "POST":
            post_count += 1
        return httpx.Response(200, text=page)

    client = _timetable_client(handler)
    with pytest.raises(AppError) as err:
        client.fetch_semester_timetable(scope="week", week_number=1)
    assert err.value.code == "urp_postback_failed"
    assert "缺少課表" in err.value.message
    assert post_count == 1


def test_p2_24_legitimate_empty_timetable_still_succeeds() -> None:
    page = _schedule_page(schedule_body="")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page)

    client = _timetable_client(handler)
    result = client.fetch_semester_timetable(scope="week", week_number=1)
    assert result["ok"] is True
    assert result["weeks_scanned"] == 1
    assert result["session_count"] == 0
    assert result["sessions"] == []
