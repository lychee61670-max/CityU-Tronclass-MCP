"""Synthetic grids, captions, partial reads and RFC 5545 checks. No live access."""

from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest
from icalendar import Calendar

from cityu_tronclass_mcp import server
from cityu_tronclass_mcp.calendar_events import build_academic_ics, calendar_timeline, with_calendar_context
from cityu_tronclass_mcp.errors import AppError


def document(text: str, *, year: int = 2026, evening: bool = False) -> dict:
    return {
        "ok": True,
        "calendar": {
            "academic_year": f"{year}-{year + 1}",
            "track": "evening_4_term" if evening else "regular",
            "pdf_url": "https://www.cityu.edu.mo/academic.pdf",
            "title": "校曆",
        },
        "total_pages": 1,
        "extracted_pages": 1,
        "pages": [{"page": 1, "text": text}],
    }


MONTHLY = """日 一 二 三 四 五 六
15 1 2 3 4 5
6 7 8 9 10 11 12
13 14 15 16 17 18 19
20 21 22 23 24 25 26
27 28 29 30 31
日 一 二 三 四 五 六
1 2
1 3 4 5 6 7 8 9
2 10 11 12 13 14 15 16
3 17 18 19 20 21 22 23
4 24 25 26 27 28 29 30
31
12月31日(四) 除夕(下午)
二零二七年一月
1月4日(一) 第一學期成績公佈及第二學期開學日
2026/2027學年 校曆
二零二六年十二月
重要事項及假期
12月18日-1月17日: 第一學期教學評價網絡調查1月1日(五) 元旦
1 最終修改日期: 2026/4/22"""

WEEKLY = """2025-2026學年 校曆
星期 日 ㇐ 二 三 四 五 六
週次
八月
1 2
3 4 5 6 7 8 9 4-8/8重修申請期；15/4-4/8新生線上註冊
10 11 12 13 14 15 16
17 18 19 20 21 22 23
一 24 25 26 27 28 29 30 25/8第一學期開學日
二 31
九月
1 2 3 4 5 6
三 7 8 9 10 11 12 13
四 14 15 16 17 18 19 20
五 21 22 23 24 25 26 27 23/9第一學期教學評
價網絡調查
六 28 29 30"""


def test_column_join_and_shared_date_stay_distinct() -> None:
    out = calendar_timeline(document(MONTHLY))
    assert out["coverage"]["issues"] == []
    assert out["printed_revision"] == "2026/4/22"
    assert [item["event_type"] for item in out["events"]] == [
        "evaluation",
        "holiday",
        "holiday",
        "grades",
        "semester_start",
    ]
    assert out["events"][1]["precision"] == "afternoon"
    assert out["events"][-2]["phase"] == "第一學期"
    assert out["events"][-1]["phase"] == "第二學期"
    assert out["events"][-1]["source_date"] == "1月4日(一)"
    assert out["events"][-1]["source_page"] == 1
    assert "ics_content" not in out
    ambiguous = document(MONTHLY + "\n1月6日(三) 課節調整\n1月7日(四) 請假說明")
    assert calendar_timeline(ambiguous, event_type="holiday")["count"] == 2


def test_query_by_one_day_inclusive_and_no_event_date_clipping() -> None:
    day = "2027-01-17"
    result = calendar_timeline(document(MONTHLY), start_date=day, end_date=day)
    assert result["count"] == 1
    assert result["events"][0]["start_date"] == "2026-12-18"
    assert result["teaching_weeks"] == [
        {"source_page": 1, "week": 3, "start_date": day, "end_date": "2027-01-23"}
    ]
    assert calendar_timeline(document(MONTHLY), start_date="2027-01-18")["count"] == 0
    assert calendar_timeline(document(MONTHLY), start_date="2027-01-31")["teaching_weeks"] == []
    grades = calendar_timeline(document(MONTHLY), event_type="grades")
    assert grades["count"] == 1
    assert grades["events"][0]["start_date"] == "2027-01-04"


def test_old_style_combined_captions_and_split_week() -> None:
    result = calendar_timeline(document(WEEKLY, year=2025))
    assert result["coverage"]["issues"] == []
    assert result["events"][0]["start_date"] == "2025-04-15"
    assert result["events"][0]["end_date"] == "2025-08-04"
    assert result["events"][0]["audience"] == "新生"
    assert result["events"][1]["start_date"] == "2025-08-04"
    assert result["events"][1]["end_date"] == "2025-08-08"
    assert result["events"][-1]["event_type"] == "evaluation"
    assert result["teaching_weeks"][1] == {
        "week": 2,
        "start_date": "2025-08-31",
        "end_date": "2025-09-06",
        "source_page": 1,
    }


def test_evening_extra_date_form_and_ambiguous_month() -> None:
    fragment = """2026/2027學年 校曆（夜間學士適用）
重要事項及假期
二零二七年五月
5月4-5月6日: 第三段緩考期
二零二六年八月
二零二七年八月
8月3日(二) 第四段成績公佈"""
    result = calendar_timeline(document(fragment, evening=True))
    assert result["count"] == 1
    assert result["events"][0]["event_type"] == "deferred_exam"
    assert result["events"][0]["phase"] == "第三段"
    assert result["events"][0]["end_date"] == "2027-05-06"
    assert result["needs_visual_review"]
    assert {"page": 1, "code": "unverified_event"} in result["coverage"]["issues"]


def test_incomplete_pages_bad_dates_and_unreliable_week_grid() -> None:
    partial = document(
        MONTHLY.replace("1月4日(一)", "1月4日(二)").replace("1 2\n1 3", "1 20\n1 3")
        + "\n1月32日(日) 假日\n1月3日 至 8日: 校務\n1月4日(一) 及第二學期開學日"
    )
    partial["total_pages"] = 2
    result = calendar_timeline(partial)
    assert result["count"] == 3
    assert result["teaching_weeks"] == []
    assert result["needs_visual_review"]
    assert not result["coverage"]["all_pages_read"]
    assert {issue["code"] for issue in result["coverage"]["issues"]} == {
        "unverified_week_grid",
        "unverified_event",
        "unrecognized_date",
    }


@pytest.mark.parametrize(
    "text",
    [
        MONTHLY.replace("2026/2027", "2025/2026"),
        MONTHLY.replace("校曆", "校曆（夜間學士適用）"),
        "",
    ],
)
def test_conflicting_academic_year_or_track_never_exported(text: str) -> None:
    with pytest.raises(AppError) as exc:
        calendar_timeline(document(text), include_ics=True)
    assert exc.value.code == "calendar_unverified"


@pytest.mark.parametrize(
    ("params", "code"),
    [
        ({"start_date": "2026-02-29"}, "invalid_date"),
        ({"end_date": "20270101"}, "invalid_date"),
        ({"start_date": "2027-02-01", "end_date": "2027-01-01"}, "invalid_date_range"),
        ({"event_type": "final_exam_venue"}, "invalid_event_type"),
        ({"event_type": "exam", "include_ics": True}, "empty_calendar_events"),
    ],
)
def test_filter_and_empty_calendar_errors(params: dict, code: str) -> None:
    with pytest.raises(AppError) as exc:
        calendar_timeline(document(MONTHLY), **params)
    assert exc.value.code == code


def test_filtered_ics_roundtrip_transparent_dates_stable_uid_and_safe_origin() -> None:
    source = document(MONTHLY)
    source["calendar"]["pdf_url"] += "?temporary=hidden#ignored"
    out = calendar_timeline(source, start_date="2027-01-01", end_date="2027-01-04", include_ics=True)
    assert out["count"] == out["summary"]["events_created"] == 4
    assert "hidden" not in out["ics_content"]
    items = Calendar.from_ical(out["ics_content"]).walk("VEVENT")
    assert len(items) == len({item["UID"] for item in items}) == 4
    assert [str(item["SUMMARY"]) for item in items] == [row["title"] for row in out["events"]]
    assert all(item["TRANSP"] == "TRANSPARENT" for item in items)
    assert items[0].decoded("dtstart") == date(2026, 12, 18)
    assert items[0].decoded("dtend") == date(2027, 1, 18)
    assert items[-1].decoded("dtend") == date(2027, 1, 5)
    narrow = calendar_timeline(source, event_type="semester_start", include_ics=True)
    assert Calendar.from_ical(narrow["ics_content"]).walk("VEVENT")[0]["UID"] == items[-1]["UID"]
    out["calendar"]["pdf_url"] = "https://www.cityu.edu.mo.example.invalid/wrong.pdf"
    with pytest.raises(AppError) as exc:
        build_academic_ics(out)
    assert exc.value.code == "disallowed_calendar_host"


def test_calendar_mcp_opt_in_preserves_raw_mode_and_has_no_disk_export(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    monkeypatch.setattr(server, "read_calendar_pdf", lambda **_: document(MONTHLY))
    app = server.build_server(profile="minimal")

    def call(**kwargs):
        reply = asyncio.run(app.call_tool("read_academic_calendar", kwargs))
        return json.loads(reply.content[0].text)

    assert call() == document(MONTHLY)
    assert call(structured=True)["count"] == 5
    assert call(event_type="grades")["count"] == 1
    assert call(start_date="2027-01-18", include_ics=True)["error"]["code"] == "empty_calendar_events"
    export = call(start_date="2027-01-04", end_date="2027-01-04", include_ics=True)
    assert export["count"] == len(Calendar.from_ical(export["ics_content"]).walk("VEVENT")) == 3
    assert not list(tmp_path.rglob("*.ics"))


def test_mismatched_following_page_is_not_silently_included() -> None:
    source = document(MONTHLY)
    source["pages"].append({"page": 2, "text": MONTHLY.replace("2026/2027", "2027/2028")})
    source["total_pages"] = source["extracted_pages"] = 2
    result = calendar_timeline(source)
    assert result["coverage"]["all_pages_read"]
    assert result["count"] == 5
    assert result["needs_visual_review"]
    assert result["coverage"]["issues"] == [{"page": 2, "code": "unexpected_page_header"}]


def test_date_join_does_not_delete_or_change_a_makeup_on_a_calendar_holiday() -> None:
    timetable = {
        "academic_year": "2026",
        "scope": "semester",
        "sessions_offset": 100,
        "sessions": [
            {"date": "2026-12-31", "session_tag": "補課", "week_label": "第18周", "is_cancelled": False},
            {"date": "2026-12-31", "session_tag": "停課", "week_label": "第18周", "is_cancelled": True},
        ],
    }
    before = json.dumps(timetable)
    result = with_calendar_context(timetable, calendar_timeline(document(MONTHLY)))
    context = result.pop("calendar_context")
    assert json.dumps(timetable) == json.dumps(result) == before
    assert context["available"] and context["coverage"]["partial_session_page"]
    assert context["week_comparisons"][0]["status"] == "unknown"
    (check,) = context["session_checks"]
    assert check["makeup_indexes"] == [0] and check["cancelled_indexes"] == [1]
    assert check["calendar_events"][0]["precision"] == "afternoon"


def test_week_comparisons_use_covered_days_and_never_bridge_missing_columns() -> None:
    timetable = {
        "academic_year": "2026/2027",
        "selected_week_number": 2,
        "scope": "week",
        "covered_dates": ["2027-01-04", "2027-01-05", "2027-01-07"],
        "sessions": [],
    }
    timeline = calendar_timeline(document(MONTHLY))
    context = with_calendar_context(timetable, timeline)["calendar_context"]
    assert context["coverage"]["dates_checked"] == 3
    first, last = context["week_comparisons"]
    assert first["start_date"] == "2027-01-04" and first["end_date"] == "2027-01-05"
    assert first["urp_week"] == 2 and first["calendar_week"] == 1
    assert first["source_page"] == 1 and first["status"] == "different"
    assert last["start_date"] == "2027-01-07"
    timetable["selected_week_number"] = 1
    assert (
        with_calendar_context(timetable, timeline)["calendar_context"]["week_comparisons"][0]["status"]
        == "same"
    )
    timetable["academic_year"] = "2025"
    error = with_calendar_context(timetable, timeline)["calendar_context"]
    assert not error["available"] and error["reason"] == "academic_year_mismatch"


@pytest.mark.parametrize("disabled", ["", "list_academic_calendars", "read_academic_calendar"])
def test_timetable_opt_in_and_calendar_source_permissions(monkeypatch, disabled) -> None:
    source = {
        "ok": True,
        "academic_year": "2026",
        "scope": "week",
        "selected_week_number": 1,
        "covered_dates": ["2027-01-04"],
        "sessions": [{"date": "2027-01-04"}],
    }
    reads = []

    def fetch(**kwargs):
        reads.append(kwargs)
        return document(MONTHLY)

    class Timetable:
        def fetch_semester_timetable(self, **kwargs):
            return source

    monkeypatch.setattr(server, "read_calendar_pdf", fetch)
    app = server.build_server(urp_client=Timetable(), disabled_tools=[disabled] if disabled else [])

    def call(**kwargs):
        response = asyncio.run(app.call_tool("get_my_timetable", kwargs))
        return json.loads(response.content[0].text)

    assert call() == source and not reads
    result = call(calendar_track="regular")
    context = result.pop("calendar_context")
    assert result == source
    if disabled:
        assert context == {"available": False, "reason": "tool_disabled"} and not reads
    else:
        assert context["available"]
        assert len(reads) == 1 and reads[0]["academic_year"] == "2026" and reads[0]["track"] == "regular"
        assert context["week_comparisons"][0]["status"] == "same"
    source["academic_year"] = ""
    assert call(calendar_track="regular")["calendar_context"]["reason"] == "unknown_academic_year"
    assert len(reads) == (0 if disabled else 1)
