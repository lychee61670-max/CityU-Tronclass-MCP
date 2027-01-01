"""Offline MCP checks for cross-tool authorization and account isolation."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import Mock

import pytest

from cityu_tronclass_mcp.config import TRONCLASS_HOST
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _call(app, tool: str, **kwargs) -> dict:
    return json.loads(asyncio.run(app.call_tool(tool, kwargs)).content[0].text)


def _login(vault: SessionVault, account: str, domain: str = TRONCLASS_HOST) -> None:
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[StoredCookie(name="session", value="synthetic", domain=domain)],
            account_key=account,
            login_lineage_id=f"test-login-{account}",
        )
    )


@pytest.mark.parametrize("mode", ["todos", "courses"])
def test_direct_calendar_export_cannot_mix_logins(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    target = tmp_path / "private.ics"
    vault = SessionVault()
    _login(vault, "one")

    def read_then_switch():
        _login(vault, "two")
        return {
            "ok": True,
            "todos": [
                {
                    "type": "homework",
                    "id": 1,
                    "title": "Old private item",
                    "course_id": 7,
                    "end_time": "2027-01-02",
                }
            ],
        }

    tc = Mock()
    tc.list_todos.side_effect = read_then_switch
    tc.list_course_assignments.return_value = {
        "ok": True,
        "homework_activities": [
            {
                "id": 2,
                "type": "homework",
                "course_id": 7,
                "title": "New private item",
                "end_time": "2027-01-03",
            }
        ],
    }
    tc.list_course_exams.return_value = {"ok": True, "exams": []}
    app = build_server(vault=vault, tronclass=tc)
    result = _call(
        app,
        "export_todos_to_ics",
        output_path=str(target),
        mode=mode,
        course_ids=[7],
        start_date="2027-01-01",
        end_date="2027-01-31",
    )
    assert not target.exists()
    assert not result["ok"] and result["error"]["code"] == "session_changed"
    assert "private item" not in str(result)


@pytest.mark.parametrize(
    "tool", ["get_assignment_detail", "list_course_materials", "list_course_assignments"]
)
def test_disabled_grades_are_absent_from_related_readers(tool):
    tc = Mock()
    row = {
        "id": 5,
        "type": "homework",
        "title": "Homework",
        "submitted": True,
        "score": 88.123,
        "score_published": True,
        "is_announce_score_time_passed": True,
        "data": {"score": 77.456},
    }
    tc.list_course_materials.return_value = {"ok": True, "activities": [row]}
    tc.get_assignment_detail.return_value = {"ok": True, "assignment": row}
    tc.list_course_assignments.return_value = {"ok": True, "homework_activities": [row]}
    app = build_server(tronclass=tc, profile="minimal")
    params = {"activity_id": 5} if tool == "get_assignment_detail" else {}
    result = _call(app, tool, course_id=7, **params)
    assert result["ok"] and "Homework" in str(result)
    assert "88.123" not in str(result)
    assert "77.456" not in str(result)


def test_minimal_todo_filters_match_the_aggregate():
    tc = Mock()
    tc.list_todos.return_value = {
        "ok": True,
        "count": 3,
        "todos": [
            {"id": 1, "type": "exam", "course_id": 7, "title": "Private exam"},
            {"id": 2, "type": "urp_pending_survey", "title": "Private evaluation"},
            {"id": 3, "type": "homework", "course_id": 7, "title": "Public task"},
        ],
    }
    vault = SessionVault()
    _login(vault, "one")
    app = build_server(tronclass=tc, vault=vault, profile="minimal")
    direct = _call(app, "list_todos")
    combined = _call(app, "get_learning_tasks", mode="todos")
    for response in [direct, combined]:
        assert response["ok"] and response["count"] == 1
        assert "Private" not in str(response)
        assert "Public task" in str(response)


@pytest.mark.parametrize("course_id", [0, 7])
def test_inconsistent_announcement_totals_do_not_clear_baseline(course_id):
    from cityu_tronclass_mcp.tronclass import TronClassClient

    vault = SessionVault()
    _login(vault, "one")
    http = Mock(vault=vault)
    client = TronClassClient(http)
    app = build_server(vault=vault, tronclass=client)
    http.get_json.return_value = (
        {"bulletins": [{"id": 8, "title": "Sample", "content": "Notes", "uploads": []}], "total": 1},
        "https://tronclass.cityu.edu.mo/",
    )
    query = {"action": "check", "source": "announcements", "course_ids": [course_id]}
    created = _call(app, "get_changes", **query)
    assert created["state"] == "baseline_created" and created["observed_count"] == 1
    baseline = vault.changes_file.read_bytes()
    http.get_json.return_value = ({"bulletins": [], "total": 1}, "https://tronclass.cityu.edu.mo/")
    missing = _call(app, "get_changes", **query)
    assert missing["state"] == "incomplete" and not missing["baseline_updated"]
    assert missing["change_count"] is None and vault.changes_file.read_bytes() == baseline


@pytest.mark.parametrize("meta", [{"total": "2"}, {"pages": 2}, {"has_more": True}])
def test_short_task_pages_cannot_replace_a_complete_observation(meta):
    vault = SessionVault()
    _login(vault, "one")
    tc = Mock()
    tc.list_todos.return_value = {"ok": True, "todos": []}
    tc.list_course_exams.return_value = {"ok": True, "exams": []}
    rows = [
        {"id": n, "course_id": 7, "type": "homework", "title": f"Reading {n}", "end_time": "2027-01-03"}
        for n in [1, 2]
    ]
    tc.list_course_assignments.side_effect = [
        {"ok": True, "homework_activities": rows, "meta": {"total": 2}},
        {"ok": True, "homework_activities": rows[:1], "meta": meta},
        {"ok": True, "homework_activities": [], "meta": {}},
    ]
    app = build_server(vault=vault, tronclass=tc)
    query = {"action": "check", "source": "tasks", "course_ids": [7]}
    created = _call(app, "get_changes", **query)
    assert created["state"] == "baseline_created" and created["observed_count"] == 2
    baseline = vault.changes_file.read_bytes()
    missing = _call(app, "get_changes", **query)
    assert missing["state"] == "incomplete" and not missing["baseline_updated"]
    assert missing["change_count"] is None and vault.changes_file.read_bytes() == baseline


def test_timetable_export_checks_owner_before_local_write(tmp_path, monkeypatch):
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_EXPORT_DIR", str(tmp_path))
    target = tmp_path / "timetable.ics"
    vault = SessionVault()
    _login(vault, "one")

    def read_then_switch(**kwargs):
        _login(vault, "two")
        return {
            "ok": True,
            "academic_year": "2026",
            "semester_label": "2",
            "courses_summary": [],
            "holidays": [],
            "sessions": [
                dict(date="2027-01-04", weekday=1, start_time="09:00", end_time="10:00", course_name="Sample")
            ],
        }

    urp = Mock()
    urp.fetch_semester_timetable.side_effect = read_then_switch
    app = build_server(vault=vault, urp_client=urp)
    result = _call(app, "export_my_timetable_to_ics", output_path=str(target))
    assert not target.exists()
    assert not result["ok"] and result["error"]["code"] == "session_changed"


@pytest.mark.parametrize("tool", ["list_course_files", "search_course_content"])
def test_file_catalogs_do_not_reexpose_disabled_exams(tool):
    tc = Mock()
    tc.get_course_modules.return_value = {"ok": True, "modules": []}
    tc.list_course_materials.return_value = {
        "ok": True,
        "activities": [
            {
                "id": i,
                "type": kind,
                "course_id": 7,
                "published": True,
                "title": label,
                "uploads": [{"id": i + 10, "name": f"{label}.pdf", "allow_download": True}],
            }
            for i, kind, label in [(1, "exam", "Private exam"), (2, "material", "Normal reading")]
        ],
    }
    app = build_server(tronclass=tc, profile="minimal")
    params = {"course_id": 7} if tool == "list_course_files" else {"course_ids": [7]}
    result = _call(app, tool, **params)
    assert result["ok"] and "Normal reading" in str(result)
    assert "Private exam" not in str(result)


@pytest.mark.parametrize(
    "endpoint,source",
    [("todos", "tasks"), ("exam-list", "tasks"), ("activities", "materials")],
)
def test_partial_single_page_does_not_delete_the_baseline(endpoint, source):
    from cityu_tronclass_mcp.tronclass import TronClassClient

    vault = SessionVault()
    _login(vault, "one")
    http = Mock(vault=vault)
    app = build_server(vault=vault, tronclass=TronClassClient(http))
    rows = [
        {
            "id": 1,
            "activity_id": 1,
            "course_id": 7,
            "type": "exam" if source == "tasks" else "material",
            "title": "Activity",
            "end_time": "2027-01-03",
            "uploads": [{"id": 5, "name": "Reading.pdf"}],
        }
    ]

    def response(path, **kwargs):
        name = path.rsplit("/", 1)[-1]
        key = {
            "todos": "todo_list",
            "exam-list": "exams",
            "homework-activities": "homework_activities",
            "activities": "activities",
            "modules": "modules",
        }[name]
        payload = {key: rows if name == endpoint else [], "total": int(name == endpoint)}
        return payload, "https://tronclass.cityu.edu.mo/"

    http.get_json.side_effect = response
    query = {"source": source, "action": "check", "course_ids": [7]}
    created = _call(app, "get_changes", **query)
    assert created["state"] == "baseline_created" and created["observed_count"] == 1
    baseline = vault.changes_file.read_bytes()
    rows.clear()  # The server still declares one item.
    missing = _call(app, "get_changes", **query)
    assert missing["state"] == "incomplete" and not missing["baseline_updated"]
    assert missing["change_count"] is None and vault.changes_file.read_bytes() == baseline


def test_minimal_assignment_fallback_cannot_expose_exam_details():
    from cityu_tronclass_mcp.errors import AppError
    from cityu_tronclass_mcp.tronclass import TronClassClient

    http = Mock()
    http.get_json.side_effect = [
        AppError("not_found", ""),
        ({"id": 1, "course_id": 7, "type": "exam", "title": "Private quiz"}, "/api/activities/1"),
    ]
    app = build_server(tronclass=TronClassClient(http), profile="minimal")
    result = _call(app, "get_assignment_detail", course_id=7, activity_id=1)
    assert not result["ok"]
    assert "Private quiz" not in str(result)


def test_explicit_grade_denial_still_allows_exam_titles():
    from cityu_tronclass_mcp.tronclass import TronClassClient

    http = Mock()
    row = {"id": 1, "course_id": 7, "type": "exam", "title": "Quiz", "score": 88.123}
    http.get_json.return_value = ({"exams": [row]}, "/api/courses/7/exam-list")
    app = build_server(tronclass=TronClassClient(http), disabled_tools=["list_course_grades"])
    result = _call(app, "list_course_exams", course_id=7)
    assert result["ok"] and result["exams"][0]["title"] == "Quiz"
    assert "88.123" not in str(result)


@pytest.mark.parametrize("tool", ["list_course_files", "get_course_file_download_link"])
def test_direct_file_readers_reject_account_switch_before_issuing_a_link(tool, monkeypatch):
    from cityu_tronclass_mcp.download_links import DownloadLinkBroker
    from cityu_tronclass_mcp.tronclass import TronClassClient

    vault = SessionVault()
    _login(vault, "one")
    http = Mock(vault=vault)
    app = build_server(vault=vault, tronclass=TronClassClient(http))
    issue = Mock(side_effect=AssertionError("Should not issue a download ticket"))
    monkeypatch.setattr(DownloadLinkBroker, "issue", issue)

    def read_then_switch(path, **kwargs):
        if path.endswith("/activities"):
            _login(vault, "two")
            row = {
                "id": 1,
                "type": "material",
                "course_id": 7,
                "module_id": 9,
                "title": "Old private material",
                "uploads": [{"id": 5, "name": "Reading.pdf", "allow_download": True}],
            }
            return {"activities": [row]}, path
        assert path.endswith("/modules")
        return {"modules": [{"id": 9, "title": "New private module"}]}, path

    http.get_json.side_effect = read_then_switch
    params = {"upload_id": 5} if tool == "get_course_file_download_link" else {}
    result = _call(app, tool, course_id=7, **params)
    issue.assert_not_called()
    assert not result["ok"] and result["error"]["code"] == "session_changed"
    assert "private" not in str(result)


def test_graduation_link_rejects_a_login_switch_before_ticket_issuance(monkeypatch):
    import httpx
    from retained.clients import UrpServicesClient

    from cityu_tronclass_mcp.config import URP_HOST
    from cityu_tronclass_mcp.download_links import DownloadLinkBroker, get_download_broker

    vault = SessionVault()
    _login(vault, "one", URP_HOST)
    issue = Mock(side_effect=AssertionError("Should not issue a graduation ticket"))
    monkeypatch.setattr(DownloadLinkBroker, "issue_external_url", issue)

    def response(request):
        path = request.url.path
        if path.endswith("/GraduationStatus"):
            return httpx.Response(200, json="graduated")
        if path.endswith("/GetExportFilePara"):
            return httpx.Response(
                200,
                json=[{"Para_PhsiName": "GradCert", "Para_DispName": "Sample certificate"}],
            )
        assert path.endswith("/Download/GradCert")
        _login(vault, "two", URP_HOST)
        return httpx.Response(200, json=f"https://{URP_HOST}/synthetic.pdf")

    svc = UrpServicesClient(vault, transport=httpx.MockTransport(response))
    monkeypatch.setattr(svc, "_bootstrap_edurp", lambda client: None)
    from cityu_tronclass_mcp.errors import AppError

    broker = get_download_broker(build_server(vault=vault, urp_services=svc, allow_local_download_server=False))
    assert broker is not None
    with pytest.raises(AppError) as rejected:
        svc.get_graduation_document_download_link("GradCert", download_broker=broker)
    result = rejected.value.to_result()
    issue.assert_not_called()
    assert not result["ok"] and result["error"]["code"] == "session_changed"
    assert "synthetic.pdf" not in str(result)


def test_direct_course_pages_do_not_combine_two_logins():
    from cityu_tronclass_mcp.tronclass import TronClassClient

    vault = SessionVault()
    _login(vault, "one")
    http = Mock(vault=vault)

    def response(path, *, params):
        page = params["page"]
        if page == 1:
            _login(vault, "two")
        row = {"id": page, "name": "Old personal course" if page == 1 else "New personal course"}
        return {"pages": 2, "total": 2, "courses": [row]}, path

    http.get_json.side_effect = response
    app = build_server(vault=vault, tronclass=TronClassClient(http))
    result = _call(app, "list_courses", status="all")
    assert not result["ok"] and result["error"]["code"] == "session_changed"
    assert "personal course" not in str(result)
