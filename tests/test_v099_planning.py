"""Synthetic edge cases for the read-only study planner. Live checks are logged separately."""

import json

import httpx
import pytest
from bs4 import BeautifulSoup
from test_urp_services import SAMPLE_SIR_HTML
from test_v093_p2_21 import _tutoring_client
from test_v093_p2_24 import _schedule_page, _timetable_client

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.schedule_planning import annotate_room_applications, plan_study_slots
from cityu_tronclass_mcp.urp_timetable import parse_weekly_schedule_table

MON = "2026-09-07"
TUE = "2026-09-08"
WED = "2026-09-09"


def _session(start, end, location, cancelled=False):
    return {
        "date": MON,
        "start_time": start,
        "end_time": end,
        "course_name": "demo",
        "location": location,
        "is_cancelled": cancelled,
    }


class Timetable:
    def __init__(self, sessions=None, **overrides):
        self.sessions = sessions or []
        self.overrides = overrides

    def fetch_semester_timetable(self, **kwargs):
        assert kwargs["merge_gap_minutes"] == kwargs["sessions_limit"] == 0
        return {
            "sessions": self.sessions,
            "session_count": len(self.sessions),
            "covered_dates": [MON, TUE],
            "academic_year": "2026",
            "semester_code": "10:10",
            "holidays": [{"label": "holiday", "date": MON}],
            **self.overrides,
        }


class Services:
    def __init__(self):
        self.room_calls = []
        self.tutoring_calls = []

    def get_seminar_room_availability(self, *, campus, date):
        self.room_calls.append((campus, date))
        return {
            "date": date,
            "campus": campus,
            "open": date != TUE,
            "in_booking_window": True,
            "reservation_rules": {"min_duration_minutes": 30, "max_duration_minutes": 180},
            "rooms": [
                {
                    "capacity": cap,
                    "room_id": str(idx),
                    "room_name": "Example",
                    "free_slots": [{"start": "08:30", "end": "14:00"}],
                }
                for idx, cap in enumerate([3, 5, 10, None])
            ],
        }

    def search_teacher_tutoring(self, **kwargs):
        self.tutoring_calls.append(kwargs)
        return {
            "academic_year": "2026",
            "semester": {"Semester": "10", "DateStart": "2026-09-01T00:00:00", "DateEnd": "2026-12-31"},
            "teachers": [
                {"Name": "teacher A", "Office": "TC-WLG103", "Email": "hidden"},
                {"Name": "teacher B", "Office": "GDC-G405", "SirId": "hidden"},
            ],
            "time_periods": [
                {"teacher_index": 1, "Time": "10:30-12:00", "WeekDay": 1},
                {"teacher_index": 0, "Time": "10:30-12:00", "WeekDay": 1},
                {"teacher_index": None, "Time": "12:00-13:00", "WeekDay": 1},
                {"teacher_index": 0, "Time": "", "WeekDay": 1},
                {"teacher_index": 1, "Time": "23:60-24:00", "WeekDay": 2},
            ],
        }


def test_dates_are_from_real_columns_and_clipped():
    page = (
        _schedule_page()
        .replace("</th></tr>", "</th><th>8/9/2026</th></tr>")
        .replace("</div></td></tr>", "</div></td><td></td></tr>")
    )
    timetable = _timetable_client(lambda req: httpx.Response(200, text=page))
    assert timetable.fetch_semester_timetable()["covered_dates"] == [MON, TUE]
    assert timetable.fetch_semester_timetable(start_date=TUE)["covered_dates"] == [TUE]
    covered = set()
    broken = page.replace("</div></td><td></td></tr>", "</div></td></tr>")
    parse_weekly_schedule_table(BeautifulSoup(broken, "html.parser"), covered_dates=covered)
    assert covered == {MON}
    covered.clear()
    no_times = page.replace("09:00 - 10:15", "unknown")
    parse_weekly_schedule_table(BeautifulSoup(no_times, "html.parser"), covered_dates=covered)
    assert not covered


def test_teacher_index_survives_masking_without_identifiers():
    payload = {
        "Sirs": [{"SirId": x} for x in ("T-unique", "T-repeat", "T-repeat", "", True, 0, 99)],
        "TimePeriods": [
            {"SirId": x, "teacher_index": 991} for x in ("T-unique", "T-repeat", None, True, 0, 99, "missing")
        ],
    }
    response = _tutoring_client(SAMPLE_SIR_HTML, payload, captured={}).search_teacher_tutoring()
    assert [p["teacher_index"] for p in response["time_periods"]] == [0, None, None, None, None, 6, None]
    assert "T-unique" not in json.dumps(response)
    assert "T-repeat" not in json.dumps(response)


def test_summary_keeps_raw_rows_holiday_and_overlap_without_double_count():
    rows = [
        _session("09:00", "10:00", "TC-WLG103"),
        _session("10:15", "11:15", "GDC-G405"),
        _session("10:30", "11:30", "unknown"),
        _session("12:00", "14:00", "TC-WLG103", cancelled=True),
    ]
    data = plan_study_slots(Timetable(rows), object(), start_date=MON)
    d = data["days"][0]
    assert d["sessions"] == rows and d["holidays"] == ["holiday"]
    assert d["cancelled_count"] == 1
    assert d["class_minutes"] == 180 and d["busy_minutes"] == 135
    assert d["cross_campus_count"] == 1
    assert d["transitions"][0]["consecutive"] and d["transitions"][0]["transfer_risk"]
    assert d["transitions"][1]["overlap"] and d["transitions"][1]["cross_campus"] is None
    assert [(w["start"], w["end"]) for w in d["candidate_windows"]] == [
        ("08:00", "09:00"),
        ("11:30", "22:00"),
    ]


def test_common_windows_and_room_buffers_align_and_honor_capacity():
    services = Services()
    table = Timetable([_session("09:00", "10:15", "GDC-G405"), _session("12:00", "13:00", "GDC-G405")])
    result = plan_study_slots(
        table,
        services,
        start_date=MON,
        end_date=WED,
        campus="taipa",
        duration_minutes=30,
        people=4,
        shared_windows=[{"date": d, "start": "10:16", "end": "12:13"} for d in (MON, TUE, WED)],
    )
    mon, tue, wed = result["days"]
    assert [(slot["start"], slot["latest_start"], slot["capacity"]) for slot in mon["rooms"]["slots"]] == [
        ("10:50", "11:00", 5),
        ("10:50", "11:00", 10),
    ]
    assert mon["rooms"]["unknown_capacity_count"] == 1
    assert tue["rooms"]["state"] == "closed"
    assert wed["timetable_state"] == "uncovered" and "rooms" not in wed
    assert not result["complete"]
    assert services.room_calls == [("taipa", MON), ("taipa", TUE)]


def test_room_only_explicit_opt_out_and_empty_common_windows():
    services = Services()
    kwargs = dict(start_date=MON, use_timetable=False, campus="taipa")
    result = plan_study_slots(object(), services, **kwargs)
    assert result["days"][0]["rooms"]["candidate_count"] == 3
    assert "sessions" not in result["days"][0]
    assert result["days"][0]["timetable_state"] == "not_requested"
    result = plan_study_slots(object(), services, shared_windows=[], **kwargs)
    assert result["days"][0]["candidate_windows"] == []
    assert services.room_calls == [("taipa", MON)]


def test_teacher_windows_account_for_transfer_and_unknowns():
    services = Services()
    result = plan_study_slots(
        Timetable([_session("09:00", "10:15", "TC-WLG103")]),
        services,
        start_date=MON,
        end_date=TUE,
        duration_minutes=60,
        include_tutoring=True,
    )
    mon, tue = [d["tutoring"] for d in result["days"]]
    assert services.tutoring_calls == [{"scope": "my_teachers", "monday_date": "07/09/2026"}]
    assert [(w["teacher"], w["start"]) for w in mon["slots"]] == [
        ("teacher A", "10:30"),
        ("teacher B", "10:45"),
    ]
    assert mon["unresolved_count"] == tue["unresolved_count"] == 1
    assert not result["complete"] and "hidden" not in json.dumps(result)
    mismatch = plan_study_slots(
        Timetable(academic_year="2025"), services, start_date=MON, include_tutoring=True
    )
    assert mismatch["days"][0]["tutoring"] == {"state": "different_term", "slots": []}
    assert not mismatch["complete"]


def test_unknown_location_is_flagged():
    data = plan_study_slots(
        Timetable([_session("08:00", "09:00", "")]),
        Services(),
        start_date=MON,
        campus="taipa",
    )
    assert data["days"][0]["rooms"]["slots"][0]["check_location"]


def test_no_access_to_disabled_or_incomplete_sources():
    with pytest.raises(AppError, match="停用"):
        plan_study_slots(object(), object(), start_date=MON, disabled=frozenset({"get_my_timetable"}))
    with pytest.raises(AppError, match="不完整"):
        plan_study_slots(Timetable(has_more_sessions=True), object(), start_date=MON)
    data = plan_study_slots(
        Timetable(),
        object(),
        start_date=MON,
        campus="taipa",
        include_tutoring=True,
        disabled=frozenset({"get_seminar_room_availability", "search_teacher_tutoring"}),
    )
    assert not data["complete"]
    assert data["unavailable"] == {
        "get_seminar_room_availability": "disabled",
        "search_teacher_tutoring": "disabled",
    }


def test_network_failure_preserves_timetable_and_does_not_repeat_request():
    class Offline:
        calls = 0

        def get_seminar_room_availability(self, **kwargs):
            self.calls += 1
            raise AppError("needs_browser_sso", "private")

    service = Offline()
    result = plan_study_slots(Timetable(), service, start_date=MON, end_date=TUE, campus="taipa")
    assert service.calls == 1 and not result["complete"]
    assert result["unavailable"] == {"get_seminar_room_availability": "needs_browser_sso"}
    assert "private" not in json.dumps(result)
    assert all(d["candidate_windows"] for d in result["days"])
    with pytest.raises(AppError, match="不可用"):
        plan_study_slots(object(), service, start_date=MON, use_timetable=False, campus="taipa")


@pytest.mark.parametrize(
    "params",
    [
        {"start_date": "2026-02-31"},
        {"end_date": "2026-09-14"},
        {"end_date": "2026-09-01"},
        {"day_start": "24:00"},
        {"day_end": "22:61"},
        {"campus": "taipa", "duration_minutes": 35},
        {"shared_windows": [{"date": MON, "start": "09:00", "end": "11:00", "name": "never"}]},
        {"shared_windows": [{"date": TUE, "start": "09:00", "end": "11:00"}]},
        {"people": 0},
        {"use_timetable": False},
    ],
)
def test_invalid_inputs_precede_network(params):
    with pytest.raises(AppError):
        plan_study_slots(object(), object(), **{"start_date": MON, **params})


def test_workflow_completion_is_not_approval():
    apps = [
        {"form_name": "研討室借用", "status": s} for s in ("完成", "已批准", "未批准", "待審批", "已拒絕")
    ]
    apps.append({"form_name": "成績單", "status": "完成"})
    out = annotate_room_applications({"applications": apps})
    assert [a.get("booking_state") for a in out["applications"]] == [
        "unknown",
        "approved",
        "unknown",
        "pending",
        "rejected",
        None,
    ]
    assert "booking_state" not in apps[0]
    assert out["room_booking_guide"]["url"] == "https://lib.cityu.edu.mo/borrow_apply"


def test_tutoring_is_not_requested_at_weekends_or_without_windows():
    data = plan_study_slots(
        object(),
        object(),
        start_date="2026-09-12",
        end_date="2026-09-13",
        include_tutoring=True,
        use_timetable=False,
        shared_windows=[{"date": "2026-09-12", "start": "08:00", "end": "10:00"}],
    )
    assert [d["tutoring"]["state"] for d in data["days"]] == ["outside_weekdays", "no_candidate_window"]
    assert data["sources"] == []


def test_masking_no_dates_for_ambiguous_headers():
    page = (
        _schedule_page()
        .replace("</th></tr>", "</th><th>7/9/2026</th></tr>")
        .replace("</div></td></tr>", "</div></td><td></td></tr>")
    )
    covered = set()
    rows, _ = parse_weekly_schedule_table(BeautifulSoup(page, "html.parser"), covered_dates=covered)
    assert rows and not covered


def test_room_duration_below_minimum_distinguished_from_no_capacity():
    data = plan_study_slots(
        Timetable(), Services(), start_date=MON, campus="golden_dragon", duration_minutes=20
    )
    assert data["days"][0]["rooms"] == {
        "state": "outside_duration_rules",
        "slots": [],
        "min_duration_minutes": 30,
        "max_duration_minutes": 180,
    }


def test_malformed_session_never_opens_a_whole_day():
    data = plan_study_slots(
        Timetable([_session("10:00", "00:00", "TC-WLG103")]),
        object(),
        start_date=MON,
        campus="taipa",
    )
    assert not data["complete"]
    assert data["days"] == [{"date": MON, "timetable_state": "invalid_session_time"}]
