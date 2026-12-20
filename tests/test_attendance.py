"""Offline tests for native TronClass attendance calculation and sanitization."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp.attendance import build_course_attendance
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

HOMEPAGE_HTML = """
<html><body><script>
globalData = { user: { id: 85584, name: "Test Student", userNo: "S000001" },
  dept: { id: "11", name: "Test Programme" }, isSimulatingVisitor: false }
</script></body></html>
"""


def _record(
    status: str,
    student_status: str,
    *,
    scored: bool = True,
    rollcall_id: int = 1,
    **extra: Any,
) -> dict[str, Any]:
    data = {
        "rollcall_id": rollcall_id,
        "student_rollcall_id": rollcall_id + 1000,
        "title": f"2026.09.{rollcall_id:02d} 10:00",
        "rollcall_time": f"2026-09-{rollcall_id:02d}T02:00:00Z",
        "rollcall_status": "finished",
        "status": status,
        "student_status": student_status,
        "student_status_detail": "",
        "scored": scored,
        "type": "another",
        "source": "manual",
        "is_expired": False,
    }
    data.update(extra)
    return data


def _seed_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-token", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    return vault


def test_attendance_matches_native_cityu_examples() -> None:
    records_49190 = [
        *[_record("on_call_fine", "on_call", rollcall_id=i) for i in range(1, 21)],
        *[_record("absent", "absent", rollcall_id=i) for i in range(21, 25)],
        *[_record("on_call_fine", "on_call", scored=False, rollcall_id=i) for i in range(25, 31)],
    ]
    res = build_course_attendance(
        {"rollcall_count": 24, "rollcall_times": 30, "score_percentage": "20.00", "scored": True},
        {"on_personal_leave_as_absence": 1, "late_combine_early_as_absence": 3},
        records_49190,
    )
    assert res["attendance_rate"] == 83.3
    assert res["attendance_rate_display"] == "83.3%"
    assert res["denominator"] == 24
    assert res["scored_record_count"] == 24
    assert res["unscored_record_count"] == 6
    assert res["absent_count"] == 4
    assert res["absent_bonus"] == 0
    assert res["score_summary"]["grade_weight_percentage"] == 20.0
    assert len(res["records"]) == 30
    assert sum(1 for r in res["records"] if r["counted"]) == 24
    assert all("status_label" in r for r in res["records"])

    records_47186 = [
        *[_record("on_call_fine", "on_call", rollcall_id=i) for i in range(1, 27)],
        *[_record("absent", "absent", scored=False, rollcall_id=i) for i in range(27, 29)],
    ]
    res2 = build_course_attendance(
        {"rollcall_count": 26, "rollcall_times": 28, "score_percentage": "15.00", "scored": True},
        {"late_combine_early_as_absence": 3},
        records_47186,
    )
    assert res2["attendance_rate_display"] == "100.0%"
    assert res2["absent_count"] == 0
    assert res2["unscored_record_count"] == 2

    res3 = build_course_attendance(
        {"rollcall_count": 30, "rollcall_times": 0, "score_percentage": "0.0", "scored": True},
        {},
        [],
    )
    assert res3["attendance_rate_display"] == "100.0%"
    assert res3["denominator"] == 30
    assert res3["scored_record_count"] == 0
    assert "100.0%" in res3["calculation_note"]

    res4 = build_course_attendance({"rollcall_count": 0}, {}, [])
    assert res4["attendance_rate"] == 0.0
    assert res4["attendance_rate_display"] == "0.0%"
    assert res4["denominator"] == 0


def test_attendance_threshold_bonus_matches_native_formula() -> None:
    records = [
        *[_record("on_personal_leave", "on_leave", rollcall_id=i) for i in range(1, 3)],
        *[_record("on_sick_leave", "on_leave", rollcall_id=i) for i in range(3, 6)],
        *[_record("on_call_arrive_late", "on_call", rollcall_id=i) for i in range(6, 10)],
        *[_record("on_call_leave_early", "on_call", rollcall_id=i) for i in range(10, 15)],
        *[_record("on_call_arrive_late_leave_early", "on_call", rollcall_id=i) for i in range(15, 17)],
        _record("absent", "absent", rollcall_id=17),
        # Unscored records must not contribute to absent_bonus.
        _record("on_sick_leave", "on_leave", scored=False, rollcall_id=18),
        _record("on_sick_leave", "on_leave", scored=False, rollcall_id=19),
    ]
    setting = {
        "on_personal_leave_as_absence": 1,
        "on_sick_leave_as_absence": 2,
        "arrive_late_as_absence": 3,
        "leave_early_as_absence": 4,
        "late_combine_early_as_absence": 5,
    }
    res = build_course_attendance({"rollcall_count": 20}, setting, records)
    # personal: floor(2/1)=2; sick: floor(3/2)=1; arrive late: floor(4/3)=1;
    # leave early: floor(5/4)=1; both: floor(2/min(3,4))=0;
    # combined late/early/both: floor((4+5+2)/5)=2 => total 7.
    assert res["absent_bonus"] == 7
    assert res["absent_count"] == 1
    assert res["counts"]["by_student_status"]["on_call"] == 11
    assert res["counts"]["by_student_status"]["on_leave"] == 5
    assert res["counts"]["by_status"]["on_call_arrive_late_leave_early"] == 2
    # (20 - 1 - 7) / 20 = 60.0%
    assert res["attendance_rate_display"] == "60.0%"

    # When only one of late/early is configured, both-late-and-early uses that threshold.
    assert build_course_attendance(
        {"rollcall_count": 10},
        {"arrive_late_as_absence": 2},
        [_record("on_call_arrive_late_leave_early", "on_call", rollcall_id=i) for i in range(1, 4)],
    )["absent_bonus"] == 1


def test_get_course_attendance_fetches_internal_uid_once_and_scrubs(isolated_env: Path) -> None:
    vault = _seed_vault()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/":
            return httpx.Response(200, text=HOMEPAGE_HTML)
        if request.url.path == "/api/course/49190/rollcall-score":
            return httpx.Response(
                200,
                json={
                    "rollcall_count": 24,
                    "rollcall_times": 30,
                    "score_percentage": "20.00",
                    "score": "0",
                    "scored": True,
                },
            )
        if request.url.path == "/api/course/49190/rollcall/setting":
            return httpx.Response(
                200,
                json={
                    "on_personal_leave_as_absence": 1,
                    "late_combine_early_as_absence": 3,
                    "score_method": "rate",
                },
            )
        if request.url.path == "/api/course/49190/student/85584/rollcalls":
            assert request.url.params.get("page") == "1"
            assert request.url.params.get("page_size") == "100"
            return httpx.Response(
                200,
                json={
                    "rollcalls": [
                        _record(
                            "on_call_fine",
                            "on_call",
                            rollcall_id=1,
                            student_name="Private Student",
                            email="private@example.test",
                            cookie="secret-cookie",
                            user_no="S000001",
                            remark="not-whitelisted",
                        ),
                        *[_record("on_call_fine", "on_call", rollcall_id=i) for i in range(2, 21)],
                        *[_record("absent", "absent", rollcall_id=i) for i in range(21, 25)],
                        *[
                            _record("on_call_fine", "on_call", scored=False, rollcall_id=i)
                            for i in range(25, 31)
                        ],
                    ]
                },
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    )
    first = tc.get_course_attendance(49190)
    second = tc.get_course_attendance(49190, include_records=False)

    assert first["attendance_rate_display"] == "83.3%"
    assert second["attendance_rate_display"] == "83.3%"
    assert "records" not in second
    assert second["records_omitted"] is True
    assert calls.count("/") == 1  # internal user ID cached
    assert calls.count("/api/course/49190/student/85584/rollcalls") == 2
    dumped = json.dumps(first, ensure_ascii=False)
    for secret in ("85584", "Private Student", "private@example.test", "secret-cookie", "S000001", "not-whitelisted"):
        assert secret not in dumped
    record = first["records"][0]
    assert set(record).issubset(
        {
            "rollcall_id",
            "student_rollcall_id",
            "title",
            "rollcall_time",
            "rollcall_status",
            "status",
            "student_status",
            "student_status_detail",
            "scored",
            "type",
            "source",
            "is_expired",
            "counted",
            "status_label",
            "student_status_label",
        }
    )
    assert record["counted"] is True
    assert record["status_label"] == "出勤"


def test_get_course_attendance_handles_missing_setting_and_bad_schema(isolated_env: Path) -> None:
    vault = _seed_vault()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text=HOMEPAGE_HTML)
        if request.url.path == "/api/course/1/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 3})
        if request.url.path == "/api/course/1/rollcall/setting":
            return httpx.Response(404)
        if request.url.path == "/api/course/1/student/85584/rollcalls":
            return httpx.Response(200, json={"wrong": []})
        if request.url.path == "/api/course/2/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 0})
        if request.url.path == "/api/course/2/rollcall/setting":
            return httpx.Response(200, json={})
        if request.url.path == "/api/course/2/student/85584/rollcalls":
            return httpx.Response(200, json={"rollcalls": []})
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    )
    with pytest.raises(AppError) as bad:
        tc.get_course_attendance(1)
    assert bad.value.code == "unexpected_upstream_schema"

    res = tc.get_course_attendance(2)
    assert res["attendance_rate_display"] == "0.0%"
    assert res["rules"]["leave_considered_as_absence"] is False


def test_get_course_attendance_requires_internal_uid(isolated_env: Path) -> None:
    vault = _seed_vault()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(200, text="<html><body>no globalData</body></html>")
        if request.url.path == "/api/course/3/rollcall-score":
            return httpx.Response(200, json={"rollcall_count": 1})
        if request.url.path == "/api/course/3/rollcall/setting":
            return httpx.Response(200, json={})
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    )
    with pytest.raises(AppError) as missing:
        tc.get_course_attendance(3)
    assert missing.value.code == "internal_user_id_not_found"
