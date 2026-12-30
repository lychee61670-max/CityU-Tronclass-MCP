"""A missing teaching-day column is not evidence of a free timetable."""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest
from test_v093_p2_24 import _schedule_page, _timetable_client
from test_v099_matching import Sources

from cityu_tronclass_mcp.course_matching import match_courses


def _week(*, columns: int = 7, last_day: int = 10, first_lesson: bool = False) -> str:
    # Keep the week selector and first rendered date intact. Simulate a grid
    # whose body was cut short or whose column dates were misaligned.
    slot = "<td><div><span>經濟原理<br>Teacher A<br>TC-101</span></div></td>" if first_lesson else "<td></td>"
    body = "<tr><td>09:00 - 10:15</td>" + (slot if columns else "") + "<td></td>" * (columns - 1) + "</tr>"
    return (
        _schedule_page(
            sem_value="10:20",
            schedule_body=body,
        )
        .replace("7/9/2026", "4/1/2027")
        .replace(
            "</th></tr>",
            "</th>" + "".join(f"<th>{day}/1/2027</th>" for day in [5, 6, 7, 8, 9, last_day]) + "</tr>",
        )
    )


def _read(handler):
    src = Sources()
    return match_courses(
        src, _timetable_client(handler), src, academic_year="2026", semester="2", week_number=1
    )


def test_full_empty_week_does_not_require_postback():
    def handler(request):
        assert request.method == "GET"
        return httpx.Response(200, text=_week())

    result = _read(handler)
    assert not result["partial"]
    assert len(result["scope"]["covered_dates"]) == 7
    assert result["sessions"] == []
    assert result["without_week_session_link"] == [101]


@pytest.mark.parametrize("columns,last_day", [(0, 10), (6, 10), (7, 9), (7, 11)])
def test_partial_or_inconsistent_week_prevents_false_unlinked_course(columns, last_day):
    result = _read(lambda req: httpx.Response(200, text=_week(columns=columns, last_day=last_day)))
    assert result["partial"]
    assert result["sources"]["get_my_timetable"]["status"] != "read"
    assert result["without_week_session_link"] is None
    assert result["selection_rows"][0]["status"] == "confirmed"


def test_partial_week_retains_readable_lesson():
    result = _read(lambda req: httpx.Response(200, text=_week(columns=6, first_lesson=True)))
    assert result["partial"]
    assert result["without_week_session_link"] is None
    assert len(result["sessions"]) == 1
    assert result["sessions"][0]["status"] == "candidate"


def test_semester_and_week_postbacks_use_fresh_form_state_and_only_target_the_schedule():
    start = (
        _week()
        .replace('value="10:20" selected', 'value="10:20"')
        .replace('value="10:10" ', 'value="10:10" selected ')
    )
    alternate = _week().replace('value="vs1"', 'value="vs2"').replace("<th>4/1/2027", "<th>11/1/2027")
    calls = []

    def handler(request):
        assert request.url.path.endswith("/OuterStudWeeklySchedule.aspx")
        if request.method == "GET":
            return httpx.Response(200, text=start)
        assert request.method == "POST"
        fields = parse_qs(request.content.decode(), keep_blank_values=True)
        calls.append((fields["__EVENTTARGET"], fields["__VIEWSTATE"]))
        assert fields["Main$Year"] == ["2026"] and fields["Main$Sem"] == ["10:20"]
        assert fields["__EVENTARGUMENT"] == [""]
        return httpx.Response(200, text=alternate if len(calls) == 1 else _week(first_lesson=True))

    result = _read(handler)
    assert calls == [(["Main$Sem"], ["vs1"]), (["wk1"], ["vs2"])]
    assert not result["partial"] and len(result["sessions"]) == 1


def test_timed_out_week_postback_is_not_replayed_and_keeps_selection_without_private_details():
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "GET":
            previous = _week().replace("<th>4/1/2027", "<th>11/1/2027")
            return httpx.Response(200, text=previous.replace('value="vs1"', 'value="PRIVATE_STATE"'))
        fields = parse_qs(request.content.decode())
        assert fields["__EVENTTARGET"] == ["wk1"] and fields["__VIEWSTATE"] == ["PRIVATE_STATE"]
        # The server could have applied the view change before the response timed out.
        raise httpx.ReadTimeout("PRIVATE_DETAIL", request=request)

    result = _read(handler)
    assert calls == ["GET", "POST"]
    assert result["partial"] and result["without_week_session_link"] is None
    assert result["selection_rows"][0]["status"] == "confirmed"
    source = result["sources"]["get_my_timetable"]
    assert source["status"] == "failed" and source["error_code"] == "network_error"
    timing = source["timing"]
    assert timing["requests"] == timing["attempts"] == timing["problem_request"] == 2
    assert timing["last_problem"] == "read_timeout" and timing["timeouts"] == 1
    assert timing["problem_stage"] == "POST timetable"
    assert timing["retries"] == timing["backoff_ms"] == 0
    serialized = json.dumps(result)
    assert "PRIVATE_" not in serialized and "OuterStudWeeklySchedule.aspx" not in serialized


@pytest.mark.parametrize("status", [401, 403])
def test_timetable_auth_failure_keeps_other_source_and_never_certifies_empty_week(status):
    result = _read(lambda req: httpx.Response(status))
    assert result["partial"] and result["without_week_session_link"] is None
    assert result["sources"]["get_my_timetable"]["error_code"] == "needs_browser_sso"
    assert result["selection_rows"][0]["status"] == "confirmed"
