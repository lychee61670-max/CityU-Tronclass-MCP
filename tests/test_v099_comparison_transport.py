"""Offline, session-free checks for coverage and timing in course comparisons."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from test_v099_matching import Sources

from cityu_tronclass_mcp import http_client, request_timing
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import request_get_with_retry
from cityu_tronclass_mcp.request_timing import current_read, observe_read

_URL = "https://test.invalid/private-record?course_id=FORBIDDEN"


@pytest.fixture()
def ticks(monkeypatch):
    class Clock:
        seconds = 0.0

        def now(self):
            return self.seconds

        def advance(self, seconds):
            self.seconds += seconds

    c = Clock()
    monkeypatch.setattr(http_client, "time", SimpleNamespace(monotonic=c.now))
    monkeypatch.setattr(request_timing, "monotonic", c.now)
    monkeypatch.setattr(http_client.random, "uniform", lambda *args: 0.0)
    return c


def test_get_bounds_a_second_attempt_without_changing_the_original_client(ticks):
    src = Sources()
    limits = []

    def read(request):
        seconds = request.extensions["timeout"]["read"]
        limits.append(seconds)
        ticks.advance(seconds)
        raise httpx.ReadTimeout("FORBIDDEN RESPONSE", request=request)

    with httpx.Client(timeout=20.0, transport=httpx.MockTransport(read)) as client:

        def load():
            try:
                request_get_with_retry(client, _URL, sleeper=ticks.advance)
            except httpx.HTTPError as exc:
                raise AppError("network_error", "FORBIDDEN FAILURE") from exc
            raise AssertionError("Expected timeouts")

        src.get_course_selection_list = load
        d = src.run()
        assert limits == [20.0, 4.5]
        assert client.timeout.read == 20.0
        assert current_read.get() is None
        assert d["partial"] and d["without_selection_link"] is None
        assert d["sources"]["get_my_timetable"]["status"] == "read"
        s = d["sources"]["get_course_selection_list"]
        assert s["error_code"] == "network_error"
        assert s["timing"] == dict(
            elapsed_ms=25000,
            requests=1,
            attempts=2,
            retries=1,
            timeouts=2,
            rate_wait_ms=0,
            backoff_ms=500,
            transport_ms=24500,
            retry_window_exhausted=True,
            last_problem="read_timeout",
            problem_request=1,
            problem_stage="GET other",
            slowest_attempt_ms=20000,
            slowest_request=1,
            slowest_stage="GET other",
        )
        with pytest.raises(httpx.ReadTimeout):
            request_get_with_retry(client, _URL, sleeper=ticks.advance)
        assert limits[2:] == [20, 20, 20]
    assert "FORBIDDEN" not in json.dumps(d)


def test_retry_after_recovers_and_records_separate_times(ticks):
    src = Sources()
    attempts = []

    def read(request):
        attempts.append(request.extensions["timeout"]["read"])
        ticks.advance(1.0)
        if len(attempts) == 1:
            return httpx.Response(503, headers={"Retry-After": "2"})
        return httpx.Response(200)

    def load():
        rate = SimpleNamespace(wait=lambda: ticks.advance(0.3))
        with httpx.Client(timeout=4.0, transport=httpx.MockTransport(read)) as client:
            request_get_with_retry(client, _URL, rate_limiter=rate, sleeper=ticks.advance).raise_for_status()
        return src.selected

    src.get_course_selection_list = load
    d = src.run()
    assert not d["partial"] and attempts == [4.0, 4.0]
    t = d["sources"]["get_course_selection_list"]["timing"]
    assert (t["rate_wait_ms"], t["backoff_ms"], t["transport_ms"], t["elapsed_ms"]) == (600, 2000, 2000, 4600)
    assert t["last_problem"] == "http_503" and t["retries"] == 1 and not t["retry_window_exhausted"]


@pytest.mark.parametrize("failure", ["status", "timeout", "timeout-then-status"])
def test_slow_rate_wait_does_not_start_an_expired_retry_or_reraise_older_failure(ticks, failure):
    def read(request):
        if failure == "timeout" or (failure == "timeout-then-status" and len(waits) == 1):
            raise httpx.ConnectTimeout("redacted", request=request)
        return httpx.Response(503)

    waits = []

    def wait():
        waits.append(1)
        if len(waits) == (3 if failure == "timeout-then-status" else 2):
            ticks.advance(26)

    info = {}
    with observe_read(info), httpx.Client(timeout=20, transport=httpx.MockTransport(read)) as client:

        def call():
            return request_get_with_retry(
                client, _URL, rate_limiter=SimpleNamespace(wait=wait), sleeper=ticks.advance
            )

        if failure == "timeout":
            with pytest.raises(httpx.ConnectTimeout):
                call()
        else:
            assert call().status_code == 503
    assert info["timing"]["retry_window_exhausted"]
    assert info["timing"]["attempts"] == len(waits) - 1
    assert info["timing"]["retries"] == len(waits) - 2


def test_retry_after_longer_than_window_never_reissues_too_soon(ticks):
    def read(request):
        ticks.advance(18.0)
        return httpx.Response(429, headers={"Retry-After": "9"})

    info = {}
    with observe_read(info), httpx.Client(transport=httpx.MockTransport(read)) as client:
        result = request_get_with_retry(client, _URL, sleeper=ticks.advance)
    assert result.status_code == 429
    assert info["timing"]["attempts"] == 1
    assert info["timing"]["backoff_ms"] == 0
    assert info["timing"]["retry_window_exhausted"]


def test_mandatory_failure_retains_error_and_scope_does_not_leak_after_exception(ticks):
    src = Sources()

    def read(request):
        ticks.advance(0.1)
        raise httpx.ConnectError("FORBIDDEN", request=request)

    def courses(**kw):
        with httpx.Client(transport=httpx.MockTransport(read)) as client:
            try:
                request_get_with_retry(client, _URL, sleeper=ticks.advance)
            except httpx.HTTPError as exc:
                raise AppError("network_error", "cannot load", details={"kept": True}) from exc

    src.list_courses = courses
    with pytest.raises(AppError) as err:
        src.run()
    d = err.value.details
    assert d["source"] == "list_courses" and d["kept"]
    assert d["timing"]["last_problem"] == "connect_error"
    assert d["timing"]["attempts"] == 3
    assert "FORBIDDEN" not in json.dumps(err.value.to_result())
    assert current_read.get() is None and not src.calls


def test_nested_and_concurrent_observers_are_independent():
    outer, inner = {}, {}
    with observe_read(outer), ThreadPoolExecutor(max_workers=1) as pool:
        current_read.get().requests = 2
        assert pool.submit(current_read.get).result() is None
        with observe_read(inner):
            current_read.get().requests = 1
        assert current_read.get().requests == 2
    assert current_read.get() is None
    assert outer["timing"]["requests"] == 2 and inner["timing"]["requests"] == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("covered_dates", None),
        ("covered_dates", ["invalid"] * 7),
        ("covered_dates", [None, [], {}, 1, False, 0]),
        ("week_start_date", "2027-01-02"),
        ("week_start_date", "not-a-date"),
        ("selected_week_number", None),
        ("sessions_offset", 10),
        ("session_count", 2),
        ("returned_sessions", 2),
        ("weeks_scanned", 2),
        ("scope", "semester"),
    ],
)
def test_missing_or_inconsistent_scope_never_certifies_absence(field, value):
    src = Sources()
    src.table[field] = value
    d = src.run(week_number=1)
    assert d["partial"] and d["without_week_session_link"] is None
    assert d["sources"]["get_my_timetable"]["status"] != "read"


def test_week_mismatch_skips_foreign_rows_even_when_class_titles_match():
    src = Sources()
    d = src.run(week_number=2, attendance_course_id=101)
    assert d["partial"] and not d["sessions"]
    assert d["sources"]["get_my_timetable"]["status"] == "different_week"
    assert not d["attendance"]["records"][0]["session_indexes"]


def test_out_of_range_row_is_not_used_as_evidence():
    src = Sources()
    src.table["sessions"].append({**src.table["sessions"][0], "date": "2027-01-11"})
    d = src.run(week_number=1)
    assert d["partial"] and len(d["sessions"]) == 1
    assert d["without_week_session_link"] is None
    assert d["sources"]["get_my_timetable"]["coverage_issues"] == ["invalid_session_date"]


@pytest.mark.parametrize(
    "header", ["120", "Wed, 21 Oct 2099 07:28:00 GMT", "NaN", "invalid-date", "1e300", "-1"]
)
def test_do_not_shorten_server_retry_after_for_an_aggregate(ticks, header):
    info = {}
    with (
        observe_read(info),
        httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(429, headers={"Retry-After": header})
            )
        ) as client,
    ):
        assert request_get_with_retry(client, _URL, sleeper=ticks.advance).status_code == 429
    assert info["timing"]["retry_window_exhausted"]
    assert info["timing"]["attempts"] == 1 and ticks.seconds == 0


def test_low_rpm_never_occupies_an_unusable_retry_slot(ticks):
    limiter = http_client.RateLimiter(rpm=1, clock=ticks.now, sleeper=ticks.advance)
    info = {}
    with (
        observe_read(info),
        httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client,
    ):
        result = request_get_with_retry(client, _URL, sleeper=ticks.advance, rate_limiter=limiter)
    assert result.status_code == 503 and info["timing"]["attempts"] == 1
    assert ticks.seconds == 0.5 and info["timing"]["rate_wait_ms"] == 0
    # The next independent operation must still respect the original interval.
    limiter.wait()
    assert ticks.seconds == 60.0


def test_rate_limiter_allows_a_slot_inside_budget_and_preserves_wait(ticks):
    limiter = http_client.RateLimiter(rpm=30, clock=ticks.now, sleeper=ticks.advance)
    info = {}
    with (
        observe_read(info),
        httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(503))) as client,
    ):
        result = request_get_with_retry(client, _URL, sleeper=ticks.advance, rate_limiter=limiter)
    assert result.status_code == 503 and info["timing"]["attempts"] == 3
    assert info["timing"]["rate_wait_ms"] == 2500 and ticks.seconds == 4.0


@pytest.mark.parametrize(
    "extra",
    [
        {"coverage": {"complete": False, "gaps": ["unread_pages", "FORBIDDEN"]}},
        {"coverage": {"complete": True, "gaps": ["wrong_page"]}},
        {"coverage": None},
        {"total_record_count": 2},
    ],
)
def test_attendance_partial_never_surfaces_as_complete_or_echoes_untrusted_gaps(extra):
    src = Sources()
    src.attendance.update(extra)
    d = src.run(attendance_course_id=101)
    assert d["partial"] and d["sources"]["get_course_attendance"]["status"] == "partial"
    assert "FORBIDDEN" not in json.dumps(d)
    assert d["attendance"]["records"][0]["relation"] == "candidate"


@pytest.mark.parametrize(
    "extra", [{"skipped_rows": 1}, {"course_count": 2}, {"coverage": {"complete": False}}]
)
def test_selection_row_count_discrepancy_is_not_confirmed(extra):
    src = Sources()
    src.selected.update(extra)
    d = src.run()
    assert d["partial"] and d["without_selection_link"] is None
    assert d["selection_rows"][0]["status"] == "candidate"


def test_record_slowest_and_last_error_by_fixed_stage_not_actual_url_or_ids(ticks):
    def read(request):
        if request.url.path == "/user/index":
            ticks.advance(2.1)
            return httpx.Response(200)
        ticks.advance(1)
        return httpx.Response(403)

    info = {}
    with observe_read(info), httpx.Client(transport=httpx.MockTransport(read)) as c:
        request_get_with_retry(c, "https://tronclass.cityu.edu.mo/user/index")
        request_get_with_retry(
            c, "https://tronclass.cityu.edu.mo/api/users/SECRET/permissions?test=FORBIDDEN"
        )
    t = info["timing"]
    assert t["problem_request"] == 2 and t["problem_stage"] == "GET app_permissions"
    assert t["slowest_request"] == 1 and t["slowest_stage"] == "GET app_index"
    assert t["slowest_attempt_ms"] == 2100 and t["last_problem"] == "http_403"
    assert not any(x in json.dumps(t) for x in ("SECRET", "cityu.edu.mo", "FORBIDDEN"))
