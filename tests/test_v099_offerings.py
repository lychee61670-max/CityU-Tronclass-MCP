"""Synthetic HTML and local-only fixtures. Public live checks are recorded separately."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from cityu_tronclass_mcp import offerings
from cityu_tronclass_mcp.campuses import describe_location, identify_campus
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.offerings import check_schedule_conflicts, search_course_offerings
from cityu_tronclass_mcp.server import build_server

_ZH = "|科目名稱|選科規定|學分|必選|容量|授課語言|教師姓名|起迄日期|上課時段|教室|選科說明"
_EN = (
    "|Course|Course selection regulations|Credit|Required|Class Capacity|Teaching language|"
    "Teacher|Start and end date|Time|Room|Description of course selection"
)
_TERM = '<div id="main_title">2026/2027學年度第二學期網絡選課</div>'
_RULES = """
<div class="degree_courseInfo">科目資訊</div>
<div class="degree_courseDetail">科目名稱：<b>示例</b><br>授課語言：中文</div>
<div class="degree_courseInfo">系級限制</div>
<div class="degree_courseDetail">1.(AAA)示例學位 3年級,4年級 [可選科]<br>2.(BBB)示例 [不可選科]</div>
<div class="degree_courseInfo">擋修規定</div>
<div class="degree_courseDetail">1.修過 科目：[(EX1)示例A] 需及格 可選科<br>
    2.修過 科目：[(EX2)示例B] 不限制分數 不可選科<br>3.未確認條件</div>
<div class="degree_courseInfo">選科權重</div>
<div class="degree_courseDetail">1.年級</div>
"""


def _table(headings: str, rows: list[list[str]]) -> str:
    header = "".join(f"<th>{col}</th>" for col in headings.split("|"))
    body = "".join("<tr>" + "".join(f"<td>{col}</td>" for col in row) + "</tr>" for row in rows)
    return f'<div class="main_table"><table><tr>{header}</tr>{body}</table></div>'


def _catalogue(ids: list[str], english: bool = False) -> str:
    rows = []
    for i, key in enumerate(ids):
        rows.append(
            [
                str(i),
                f"Example {key}" if english else "數學示例",
                '<a href="https://example.invalid/ignore">View</a>',
                "3.0",
                "Elective Courses" if english else ("課程選修" if key == "A" else "跨課程選修"),
                "20",
                "" if english else "英語",
                "老師甲",
                "2027/01/01 00:00:00 ~ 2027/04/23 00:00:00",
                f"星期三 01/09:00-10:15 - 02/10:30-11:45 ;<a data-clasid='{key}'></a>",
                "TC-S202課室",
                "示例說明<span hidden>hidden content</span>",
            ]
        )
    return _table(_EN if english else _ZH, rows)


def _schedule(
    when: str = "6/1/2027(星期三)",
    start: str = "01/09:00-10:15",
    end: str = "",
    location: str = "TC-S202",
    english: bool = False,
) -> str:
    labels = "Date|Start Time|End Time|Teacher|Room" if english else "日期|開始節次|結束節次|老師姓名|教室ID"
    return _table(labels, [[when, start, end or start, "老師", location]])


def _transport(
    ids=("A", "B"),
    *,
    term=_TERM,
    pages=None,
    rules=_RULES,
    schedules=None,
    seen=None,
):
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "urp.cityu.edu.mo" and request.url.scheme == "https"
        assert "Cookie" not in request.headers
        assert set(request.url.params).issubset({"random"})
        if seen is not None:
            seen.append(str(request.url))
        path = request.url.path
        if path == "/ClassSelectPresent/":
            body = term
        elif path.endswith("/ShowClassMCU"):
            english = request.headers["Accept-Language"].startswith("en")
            body = (
                pages[int(english)] if pages else _catalogue(list(reversed(ids)) if english else ids, english)
            )
        elif "/ClassDetail/" in path:
            body = rules
        else:
            assert "/ShowClopTimeTable/" in path
            key = path.rsplit("/", 1)[1]
            assert key in ids
            body = schedules[key]
        if isinstance(body, int):
            return httpx.Response(body, headers={"Location": "https://example.invalid/"})
        return httpx.Response(200, text=body, headers={"Set-Cookie": "publicdemo=ignored; Path=/"})

    return httpx.MockTransport(handle)


def test_bilingual_search_joins_by_id_and_preserves_periods_and_limits() -> None:
    seen = []
    r = search_course_offerings(
        keyword="EXAMPLE a",
        category="课程选修",
        location="氹仔",
        instructor="老师甲",
        weekday=3,
        start_time="09:00",
        end_time="11:45",
        semester="10:20",
        academic_year="2026/2027",
        language="English",
        include_rules=True,
        transport=_transport(seen=seen),
    )
    assert r["total"] == 1 and r["coverage"]["listing_count"] == 2
    item = r["offerings"][0]
    assert item["offering_id"] == "A" and item["course_name_en"] == "Example A"
    assert [slot["period"] for slot in item["periods"]] == ["01", "02"]
    assert item["capacity"] == 20 and "available_seats" not in item
    assert item["start_date"] == "2027-01-01" and item["end_date"] == "2027-04-23"
    assert item["language"] == "英語" and "hidden content" not in item["notes"]
    assert r["announced_term"]["semester"] == "2" and r["coverage"]["complete"]
    assert len(seen) == 4 and seen[1] != seen[2] and not any("EXAMPLE" in url for url in seen)
    rules = item["rules"]
    assert [entry["kind"] for entry in rules["course_restrictions"]] == [
        "must_pass",
        "excluded_if_taken",
        "unclassified",
    ]
    assert rules["course_restrictions"][0]["course_code"] == "EX1"
    assert rules["programme_restrictions"][0]["grades"] == ["3", "4"]
    assert rules["programme_restrictions"][1]["restriction"] == "不可選科"
    assert rules["course_information"] == ["科目名稱： 示例", "授課語言：中文"]
    # A period matching the time filter cannot hide the rest of the course.
    assert search_course_offerings(end_time="10:20", transport=_transport())["total"] == 0
    assert search_course_offerings(category="课程选修", transport=_transport())["total"] == 1
    assert search_course_offerings(keyword="数学", transport=_transport())["total"] == 2


def test_rules_budget_and_pagination_do_not_claim_complete_coverage() -> None:
    seen = []
    result = search_course_offerings(
        include_rules=True, limit=6, offset=1, transport=_transport(list("ABCDEFGH"), seen=seen)
    )
    assert result["total"] == 8 and result["has_more"] and not result["coverage"]["complete"]
    assert result["offerings"][0]["offering_id"] == "B"
    assert sum("rules" in item for item in result["offerings"]) == 5
    assert result["coverage"]["gaps"] == [{"source": "rules", "reason": "budget", "count": 1}]
    assert len(seen) == 8


def test_language_error_and_rule_failures_never_disappear() -> None:
    seen = []
    result = search_course_offerings(
        include_rules=True,
        transport=_transport(pages=(302, _catalogue(["A"], True)), term="", rules="", seen=seen),
    )
    assert not result["coverage"]["complete"] and not result["announced_term"]
    assert result["offerings"][0]["language"] == ""
    assert {gap["reason"] for gap in result["coverage"]["gaps"]} == {
        "offering_term_unknown",
        "offerings_fetch_failed",
        "offering_rules_unknown",
    }
    assert len(seen) == 4


def test_duplicate_ids_and_malformed_or_changed_rows_are_visible() -> None:
    page_zh = _catalogue(["A", "B", "B", "../bad", "C"])
    page_en = _catalogue(["A", "D"], True).replace("20</td>", "10</td>")
    result = search_course_offerings(transport=_transport(pages=(page_zh, page_en)))
    assert {row["offering_id"] for row in result["offerings"]} == {"A", "C", "D"}
    assert {gap["reason"] for gap in result["coverage"]["gaps"]} == {
        "invalid_or_duplicate_rows",
        "locale_id_mismatch",
        "locale_conflict",
    }
    assert result["offerings"][0]["alternate_values"] == {"capacity": 10}
    with pytest.raises(AppError) as unexpected:
        search_course_offerings(transport=_transport(pages=("<form>login</form>", "error")))
    assert unexpected.value.code == "offering_schema_unknown"


@pytest.mark.parametrize(
    "query,code",
    [
        ({"semester": "1"}, "semester_not_available"),
        ({"academic_year": "2019"}, "semester_not_available"),
        ({"academic_year": "2026/2029"}, "invalid_academic_year"),
        ({"semester": "4"}, "invalid_semester"),
        ({"weekday": 8}, "invalid_offering_filter"),
        ({"limit": 0}, "invalid_offering_filter"),
        ({"offset": -1}, "invalid_offering_filter"),
        ({"start_time": "13:60"}, "invalid_time"),
        ({"start_time": "12:00", "end_time": "11:59"}, "invalid_time"),
    ],
)
def test_invalid_queries_and_unpublished_terms(query, code) -> None:
    with pytest.raises(AppError) as exc:
        search_course_offerings(**query, transport=_transport())
    assert exc.value.code == code


def test_mismatched_or_missing_semester_does_not_fall_back_to_current_year() -> None:
    with pytest.raises(AppError) as exc:
        search_course_offerings(semester="2", transport=_transport(term="<div>2026</div>"))
    assert exc.value.code == "offering_term_unknown"


def test_real_calendar_shape_checks_both_date_formats_and_the_break() -> None:
    mock = _transport(
        schedules={
            "A": _schedule(end="02/10:30-11:45"),
            "B": _schedule("1/6/2027(Wednesday)", "03/12:00-13:15", location="GDC-G405", english=True),
        }
    )
    rows = [
        {"date": "2027-01-06", "start_time": "10:15", "end_time": "10:30", "location": "TC-L101"},
        {"date": "2027-01-06", "start_time": "10:20", "end_time": "11:30", "is_cancelled": True},
        {"date": "2027-01-13", "start_time": "10:00", "end_time": "11:30", "location": "GDC-G405"},
    ]
    result = check_schedule_conflicts(
        offering_ids=["A", "B"], sessions=rows, transfer_minutes=30, transport=mock
    )
    assert result["coverage"]["complete"]
    assert result["coverage"]["schedules"]["A"]["period_count"] == 2
    periods = result["coverage"]["schedules"]["A"]["periods"]
    assert [(p["period"], p["dates"]) for p in periods] == [("01", ["2027-01-06"]), ("02", ["2027-01-06"])]
    assert result["coverage"]["cancelled_sessions_skipped"] == 1
    assert result["plans"][0]["overlaps"] == 0
    assert result["plans"][0]["transfer_risks"] == 1
    assert result["conflicts"][0]["gap_minutes"] == 15
    assert result["conflicts"][0]["dates"] == ["2027-01-06"]
    # Equal to the threshold is not a risk.
    assert (
        check_schedule_conflicts(offering_ids=["A", "B"], sessions=rows, transfer_minutes=15, transport=mock)[
            "conflicts"
        ]
        == []
    )


def test_choices_use_actual_dates_and_reuse_each_approved_id_once() -> None:
    seen = []
    mock = _transport(
        ids=list("ABCD"),
        seen=seen,
        schedules={
            "A": _schedule(),
            "B": _schedule(start="01/09:15-09:40", location="GDC-G2114"),
            "C": _schedule(when="13/1/2027(星期三)"),
            "D": _schedule(start="02/10:30-11:45", location="Unknown"),
        },
    )
    r = check_schedule_conflicts(
        offering_ids=["A"], choice_groups=[["B", "C", "D"]], transfer_minutes=30, transport=mock
    )
    assert [row["offering_ids"] for row in r["plans"]] == [["A", "C"], ["A", "D"], ["A", "B"]]
    assert not r["plans"][0]["needs_verification"]
    assert r["plans"][1]["unknown_transfers"] == 1 and r["plans"][1]["needs_verification"]
    assert r["plans"][2]["overlaps"] == 1
    assert r["conflicts"][r["plans"][2]["conflict_indices"][0]]["overlap_minutes"] == 25
    assert len(seen) == 5


def test_unknown_ids_bad_weekdays_and_broken_personal_rows_stay_unknown() -> None:
    seen = []
    result = check_schedule_conflicts(
        offering_ids=["A", "B", "NOT_IN_CATALOGUE"],
        sessions=[{"date": "invalid"}, {"is_cancelled": "true"}],
        transport=_transport(schedules={"A": _schedule(), "B": _schedule("6/1/2027(星期五)")}, seen=seen),
    )
    assert result["plans"][0]["needs_verification"]
    assert not result["coverage"]["complete"]
    assert {gap["reason"] for gap in result["coverage"]["gaps"]} == {
        "offering_not_listed",
        "offering_schedule_unknown",
        "invalid_sessions",
    }
    assert not any("NOT_IN_CATALOGUE" in url for url in seen)
    with pytest.raises(AppError) as exc:
        check_schedule_conflicts(
            offering_ids=["A"], transport=_transport(schedules={"A": _schedule(end="04/13:30-14:45")})
        )
    assert exc.value.code == "no_offering_schedules"


def test_no_fake_transfer_during_overlap_and_no_multiplication_of_breaks() -> None:
    slots = {
        "A": _schedule(end="02/10:30-11:45"),
        "B": _schedule(end="02/10:30-11:45", location="GDC-G405"),
    }
    result = check_schedule_conflicts(
        offering_ids=["A", "B"], transfer_minutes=240, transport=_transport(schedules=slots)
    )
    assert result["plans"][0]["overlaps"] == 2 and result["plans"][0]["transfer_risks"] == 0
    slots["B"] = _schedule(start="03/12:00-13:15", end="04/13:30-14:45", location="GDC-G405")
    result = check_schedule_conflicts(
        offering_ids=["A", "B"], transfer_minutes=240, transport=_transport(schedules=slots)
    )
    assert result["plans"][0]["transfer_risks"] == 1 and result["conflicts"][0]["gap_minutes"] == 15


def test_personal_sessions_stay_local_and_alternatives_do_not_collide_with_each_other() -> None:
    seen = []
    result = check_schedule_conflicts(
        offering_ids=["A", "B"],
        alternatives=True,
        sessions=[
            {
                "date": "2027-01-06",
                "start_time": "09:05",
                "end_time": "09:15",
                "course_name": "private example",
            }
        ],
        transport=_transport(schedules={"A": _schedule(), "B": _schedule()}, seen=seen),
    )
    assert len(result["plans"]) == 2 and all(plan["overlaps"] == 1 for plan in result["plans"])
    assert all(row["second"]["source"] == "sessions[0]" for row in result["conflicts"])
    assert "private" not in json.dumps(result) and not any("private" in url for url in seen)


@pytest.mark.parametrize(
    "query",
    [
        {"offering_ids": ["A", "A"]},
        {"offering_ids": ["A"], "choice_groups": [["B", "C"], ["C", "D"]]},
        {"offering_ids": [f"ID{i}" for i in range(11)]},
        {"offering_ids": ["../bad"]},
        {"offering_ids": ["A"], "transfer_minutes": -1},
        {"offering_ids": ["A"], "choice_groups": [[]]},
        {"offering_ids": ["A"], "choice_groups": [["B"]], "alternatives": True},
        {"offering_ids": ["A"], "sessions": [{}] * 501},
    ],
)
def test_bad_inputs_are_rejected_before_any_request(query) -> None:
    seen = []
    with pytest.raises(AppError):
        check_schedule_conflicts(**query, transport=_transport(seen=seen))
    assert not seen


@pytest.mark.parametrize(
    "location,campus",
    [
        ("TC-WLG103A", "taipa"),
        ("TC-NLG101", "taipa"),
        ("S202課室Classroom", "taipa"),
        ("金龙中心校区 GDC-G405", "golden_dragon"),
        ("Golden Dragon Center Campus", "golden_dragon"),
        ("VH-VH121 多功能室", "city_viva"),
        ("保怡中心3樓", "royal"),
        ("R301", "royal"),
        ("TBA", "unknown"),
        ("X-S202", "unknown"),
        ("405", "unknown"),
        ("氹仔 GDC-G405", "unknown"),
        ("TC-N102 / GDC-G402", "unknown"),
    ],
)
def test_location_evidence(location, campus) -> None:
    assert identify_campus(location) == campus
    assert describe_location(location)["location"] == location


def test_no_floor_guess_and_explicit_service_point() -> None:
    assert describe_location("TC-S202")["floor"] == ""
    office = describe_location("教務處 澳門城市大學行政樓一樓A104室")
    assert (office["campus"], office["building"], office["floor"], office["service_point"]) == (
        "taipa",
        "行政樓",
        "一樓",
        "教務處",
    )


def test_disabling_search_blocks_dependent_checks(monkeypatch) -> None:
    monkeypatch.setattr(offerings, "check_schedule_conflicts", lambda **_kwargs: pytest.fail("disabled"))
    server = build_server(disabled_tools={"search_course_offerings"})
    names = [tool.name for tool in asyncio.run(server.list_tools())]
    assert "search_course_offerings" not in names
    if "check_schedule_conflicts" in names:
        response = asyncio.run(server.call_tool("check_schedule_conflicts", {"offering_ids": ["A", "B"]}))
        assert response.is_error and json.loads(response.content[0].text)["error"]["code"] == "tool_disabled"


def test_retry_remains_anonymous_and_hides_private_search_text() -> None:
    attempts = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert "cookie" not in request.headers and "private-keyword" not in str(request.url)
        attempts.append(request.url.path)
        if len(attempts) == 1:
            return httpx.Response(503, headers={"Set-Cookie": "demo=ignored; Path=/"})
        if request.url.path.endswith("ClassSelectPresent/"):
            return httpx.Response(200, text=_TERM)
        return httpx.Response(
            200, text=_catalogue(["A"], request.headers["Accept-Language"].startswith("en"))
        )

    result = search_course_offerings(keyword="private-keyword", transport=httpx.MockTransport(handle))
    assert result["total"] == 0 and result["coverage"]["complete"]
    assert len(attempts) == 4


def test_missing_fields_and_empty_catalogue_are_distinct_from_no_match() -> None:
    missing = _catalogue(["A"]).replace("英語", "").replace("TC-S202", "TBA")
    result = search_course_offerings(
        language="English", location="Taipa", transport=_transport(pages=(missing, _catalogue(["A"], True)))
    )
    assert not result["coverage"]["complete"] and result["total"] == 0
    assert {gap.get("field") for gap in result["coverage"]["gaps"]} >= {"language", "campus"}
    empty = search_course_offerings(transport=_transport(ids=[]))
    assert not empty["coverage"]["complete"]
    assert empty["coverage"]["gaps"] == [{"source": "list", "reason": "no_public_rows"}]


def test_new_rule_wording_is_not_treated_as_a_positive_requirement() -> None:
    r = search_course_offerings(
        include_rules=True, transport=_transport(ids=["A"], rules=_RULES.replace("需及格", "不需及格"))
    )
    assert r["offerings"][0]["rules"]["course_restrictions"][0]["kind"] == "unclassified"


def test_group_output_has_a_bound_and_keeps_total_counts() -> None:
    rows = [{"date": "2027-01-06", "start_time": "09:00", "end_time": "09:15"} for _ in range(101)]
    result = check_schedule_conflicts(
        offering_ids=["A"],
        sessions=rows,
        transport=_transport(schedules={"A": _schedule()}),
    )
    assert not result["coverage"]["complete"] and result["coverage"]["conflicts_truncated"]
    assert len(result["conflicts"]) == 100
    assert result["plans"][0]["overlaps"] == 101 and result["plans"][0]["omitted_groups"] == 1
    assert result["plans"][0]["needs_verification"]


def test_two_candidate_groups_and_a_fixed_class_keep_tie_order_and_reuse_reads() -> None:
    ids = ["A", "B", "C", "D", "E"]
    seen = []
    result = check_schedule_conflicts(
        offering_ids=["A"],
        choice_groups=[["B", "C"], ["D", "E"]],
        transport=_transport(ids=ids, seen=seen, schedules={key: _schedule() for key in ids}),
    )
    assert [plan["offering_ids"] for plan in result["plans"]] == [
        ["A", "B", "D"],
        ["A", "B", "E"],
        ["A", "C", "D"],
        ["A", "C", "E"],
    ]
    assert len(seen) == 6 and all(plan["overlaps"] == 3 for plan in result["plans"])
    assert len(result["conflicts"]) == 8


def _programme_transport(seen, *, ignored=False, grades=None):
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and "Cookie" not in request.headers
        params = request.url.params
        seen.append(dict(params))
        if request.url.path.endswith("/ClassSelectPresent/"):
            return httpx.Response(200, text=_TERM)
        if request.url.path.endswith("/GetGradeByCollId"):
            assert dict(params) == {"CollId": "AAA"}
            return httpx.Response(200, json=[1, 3] if grades is None else grades)
        assert request.url.path.endswith("/ShowClassMCU")
        selectors = '<select id="CollId"><option value="AAA" selected>Example</option></select>'
        if not params.get("CollId"):
            return httpx.Response(200, text=selectors)
        assert params["CollId"] == "AAA" and params["Grade"] == "3"
        choice = "1" if ignored else "3"
        selectors += f'<select id="Grade"><option value="{choice}" selected>{choice}</option></select>'
        return httpx.Response(
            200, text=selectors + _catalogue(["A"], request.headers["Accept-Language"].startswith("en"))
        )

    return httpx.MockTransport(handle)


def test_programme_checks_public_choices_and_both_response_languages() -> None:
    seen = []
    result = search_course_offerings(
        programme="aaa", grade=3, keyword="数学", transport=_programme_transport(seen)
    )
    assert result["programme_filter"] == {"programme": "AAA", "label": "Example", "grade": 3}
    assert len(seen) == 5 and all(set(row) <= {"CollId", "Grade", "random"} for row in seen)
    assert result["total"] == 1
    assert "eligible" not in result["offerings"][0]


@pytest.mark.parametrize(
    "programme,grade,reason,sent",
    [
        ("", 1, "invalid_programme_filter", 0),
        ("AAA", 0, "invalid_programme_filter", 0),
        ("unknown", 1, "invalid_programme", 2),
        ("AAA", 2, "invalid_grade", 3),
        ("AAA", 3, "offering_filter_ignored", 5),
    ],
)
def test_programme_rejects_invalid_or_ignored_filters(programme, grade, reason, sent) -> None:
    seen = []
    with pytest.raises(AppError) as exc:
        search_course_offerings(
            programme=programme, grade=grade, transport=_programme_transport(seen, ignored=True)
        )
    assert exc.value.code == reason and len(seen) == sent
    assert all("unknown" not in str(row).lower() and row.get("Grade") != "2" for row in seen)


def test_malformed_programme_response_stops_before_filtering() -> None:
    seen = []
    with pytest.raises(AppError) as exc:
        search_course_offerings(programme="AAA", grade=1, transport=_programme_transport(seen, grades=[True]))
    assert exc.value.code == "offering_grades_unavailable" and len(seen) == 3


def test_per_date_room_changes_are_preserved_without_filling_missing_weeks() -> None:
    def class_dates(time, rooms):
        rows = [
            [f"{day}/1/2027(星期三)", time, time, "老師", room]
            for day, room in zip((6, 20, 27), rooms, strict=True)
        ]
        return _table("日期|開始節次|結束節次|老師姓名|教室ID", rows)

    result = check_schedule_conflicts(
        offering_ids=["A", "B"],
        transport=_transport(
            schedules={
                "A": class_dates("01/09:00-10:15", ["TC-S201", "GDC-G401", "TC-S201"]),
                "B": class_dates("02/10:30-11:45", ["GDC-G402"] * 3),
            }
        ),
    )
    periods = result["coverage"]["schedules"]["A"]["periods"]
    assert [(p["location"], p["dates"]) for p in periods] == [
        ("TC-S201", ["2027-01-06", "2027-01-27"]),
        ("GDC-G401", ["2027-01-20"]),
    ]
    assert result["conflicts"][0]["dates"] == ["2027-01-06", "2027-01-27"]
