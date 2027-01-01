"""Regression tests for GitHub Issue #8 (v0.7.1 security, privacy, and packaging)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx

from cityu_tronclass_mcp import privacy, probe, tronclass
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_session(vault: SessionVault) -> None:
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo"),
                StoredCookie(name="ASP.NET_SessionId", value="urp", domain="urp.cityu.edu.mo"),
            ],
            auth_method="browser_sso",
        )
    )


def test_shared_redaction_policy_covers_probe_and_data_pipeline() -> None:
    sensitive_keys = (
        "card_no",
        "id_number",
        "student_id",
        "student_card_no",
        "passport_no",
        "office_telephone",
        "contact_telephone",
        "avatar",
        "address",
        "birthday",
        "OfficeTelephone",
        "StudentID",
        "PassportNo",
        "Ext",
        "SirId",
    )
    for key in sensitive_keys:
        assert privacy.is_sensitive_key(key), key
        assert privacy.is_probe_sensitive_key(key), key
        assert probe._is_sensitive_key(key), key

    payload = {
        "student": {"name": "Alice", "card_no": "C123", "birthday": "2000-01-01"},
        "avatar": "https://example.test/avatar.png",
        "address": "Private Address",
        "birthday": "2000-01-01",
        "passport_no": "P1234567",
        "OfficeTelephone": "1234",
        "course_name": "Finance",
        "instructors": [{"name": "Prof. Lee"}],
        "token_count": 42,
    }
    cleaned = tronclass._scrub_sensitive_fields(payload)
    assert cleaned["student"]["name"] == "<redacted>"
    assert cleaned["student"]["card_no"] == "<redacted>"
    for key in ("avatar", "address", "birthday", "passport_no", "OfficeTelephone"):
        assert cleaned[key] == "<redacted>", key
    assert cleaned["course_name"] == "Finance"
    assert cleaned["instructors"][0]["name"] == "Prof. Lee"
    assert cleaned["token_count"] == 42

    schema = probe.sanitize_structure(
        {
            "StudentID": "S1234567",
            "PassportNo": "P1234567",
            "CardNo": "C1234567",
            "OfficeTelephone": "1234",
            "teachers": [{"name": "Teacher Name", "email": "fixture06@example.invalid"}],
        }
    )
    assert schema["StudentID"] == "<redacted>"
    assert schema["PassportNo"] == "<redacted>"
    assert schema["CardNo"] == "<redacted>"
    assert schema["OfficeTelephone"] == "<redacted>"
    assert schema["teachers"]["sample_item_schema"]["name"] == "<redacted>"
    assert schema["teachers"]["sample_item_schema"]["email"] == "<redacted>"
    dumped = json.dumps(schema, ensure_ascii=False)
    for secret in ("S1234567", "P1234567", "C1234567", "Teacher Name", "fixture06@example.invalid"):
        assert secret not in dumped


def test_search_teacher_tutoring_scrubs_sensitive_upstream_fields(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    _seed_session(vault)
    sir_html = """
    <html><body><script>
    function SirScheduleSearchCtrl($scope) {
      $scope.SemeYear = 2026;
      $scope.Semester = {"SemeYear":2026,"Semester":"10","Name":"第一學期"};
      $scope.WeekDays = [{"WeekDayName":"星期一","Date":"14/12/2026"}];
      $scope.AllDepts = [{"Id":"FOF","Name":"金融學院"}];
    }
    </script></body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "tronclass.cityu.edu.mo" and request.url.path == "/user/index":
            return httpx.Response(200, text="loadApps(1, 2, 'UID9')")
        if request.url.port == 8082 and request.url.path == "/api/users/UID9/permissions":
            return httpx.Response(
                200,
                json={
                    "groups": [
                        {
                            "apps": [
                                {
                                    "name": "教師輔導時間查詢",
                                    "url": "https://urp.cityu.edu.mo/SirSchedule/Student/SirScheduleSearch",
                                }
                            ]
                        }
                    ]
                },
            )
        if request.url.path == "/SirSchedule/Student/SirScheduleSearch":
            return httpx.Response(200, text=sir_html)
        if request.url.path == "/SirSchedule/Student/SearchByStudent":
            return httpx.Response(
                200,
                json={
                    "Sirs": [
                        {
                            "SirId": "T999",
                            "SirName": "張老師",
                            "DeptName": "金融學院",
                            "OfficeHours": "週一 10:00-12:00",
                            "Email": "fixture51@example.invalid",
                            "OfficeTelephone": "1234",
                            "OfficeExt": "5678",
                            "PassportNo": "P1234567",
                            "AvatarUrl": "https://example.test/avatar/1.png",
                            "Address": "私人地址",
                            "user": {"name": "私人姓名", "user_no": "S12345"},
                        }
                    ],
                    "TimePeriods": [
                        {
                            "Id": 1,
                            "Name": "第一節",
                            "StartTime": "10:00",
                            "EndTime": "11:00",
                            "Email": "fixture52@example.invalid",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    client = UrpServicesClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    result = client.search_teacher_tutoring()
    teacher = result["teachers"][0]
    assert teacher["SirName"] == "張老師"
    assert teacher["DeptName"] == "金融學院"
    assert teacher["OfficeHours"] == "週一 10:00-12:00"
    assert teacher["SirId"] == "<redacted>"
    assert teacher["Email"] == "<redacted>"
    assert teacher["OfficeTelephone"] == "<redacted>"
    assert teacher["OfficeExt"] == "<redacted>"
    assert teacher["PassportNo"] == "<redacted>"
    assert teacher["AvatarUrl"] == "<redacted>"
    assert teacher["Address"] == "<redacted>"
    assert teacher["user"]["name"] == "<redacted>"
    assert teacher["user"]["user_no"] == "<redacted>"
    assert result["time_periods"][0]["Email"] == "<redacted>"
    dumped = json.dumps(result, ensure_ascii=False)
    for secret in (
        "T999",
        "fixture51@example.invalid",
        "1234",
        "5678",
        "P1234567",
        "avatar/1.png",
        "私人姓名",
        "S12345",
        "私人地址",
        "fixture52@example.invalid",
    ):
        assert secret not in dumped


def test_dockerfile_defaults_safe_and_compose_opts_in_explicitly() -> None:
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    cmd_lines = [line for line in dockerfile.splitlines() if line.strip().startswith("CMD ")]
    assert cmd_lines
    default_cmd = cmd_lines[-1]
    assert "--allow-remote" not in default_cmd
    assert "--insecure-http" not in default_cmd
    assert '"127.0.0.1"' in default_cmd

    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"127.0.0.1:8765:8765"' in compose
    assert "command:" in compose
    assert "--allow-remote" in compose
    assert "--trust-proxy" in compose
    assert "--insecure-http" not in compose


def test_issue1_regression_test_names_do_not_collide_with_issue_numbers() -> None:
    path = Path(__file__).resolve().parent / "test_issue1_regressions.py"
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"^def test_issue(?:2|3|4|5|6|7|8|9|10|11|12|14|15)_", text, re.MULTILINE)
    assert "def test_issue1_item" in text
