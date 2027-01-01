"""Regression tests for Issue #16 URP parsing, redaction, and evaluation hardening."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from retained.clients import UrpServicesClient

import cityu_tronclass_mcp.urp_edurp as urp_edurp_module
from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.probe import probe_urp_timetable
from cityu_tronclass_mcp.urp_academic import (
    parse_graduation_status,
    parse_survey_plans,
    parse_thesis_plan_html,
    sanitize_table_cell_rows,
)
from cityu_tronclass_mcp.urp_base import looks_like_login_html
from cityu_tronclass_mcp.urp_records import parse_study_map_html
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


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


class _KeywordTc:
    def __init__(self, urls: dict[str, str]) -> None:
        self.urls = urls

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.urls:
                return self.urls[keyword]
        return None


def _evaluation_client(
    *,
    verify_payload: Any,
    pending: Any = None,
    expired: Any = None,
    calls: list[str] | None = None,
) -> UrpServicesClient:
    eval_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=EVAL_TOK"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if calls is not None:
            calls.append(path)
        if path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if path == "/Edurp.Web/api/acade/login/Student":
            return httpx.Response(200, json={"Role": "Student"})
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(
                200,
                json=[{"id": 9, "name": "教學評價", "path": "survey"}],
            )
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/9":
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/survey?other=EVAL_TOK",
            )
        if path == "/survey-management-api/api/users/verify":
            assert request.url.params.get("other") == "EVAL_TOK"
            if verify_payload is None:
                return httpx.Response(
                    200,
                    content=b"null",
                    headers={"Content-Type": "application/json"},
                )
            return httpx.Response(200, json=verify_payload)
        if path == "/survey-management-api/api/users/me":
            return httpx.Response(200, json={"id": "USER_ID"})
        if path == "/survey-management-api/api/seme/type/me":
            return httpx.Response(200, json="10")
        if path == "/survey-service-api/api/v1/plans/me/canWrite":
            return httpx.Response(200, json=pending if pending is not None else [])
        if path == "/survey-management-api/api/system-setting":
            assert request.url.params["keys"] == "Survey.IsShowExpiredSurvey"
            return httpx.Response(200, json={"surveyIsShowExpiredSurvey": "true"})
        if path == "/survey-service-api/api/v1/plans/me":
            pytest.fail("Unexpected general survey-history request")
        if path == "/survey-service-api/api/v1/plans/me/expired":
            return httpx.Response(200, json=expired if expired is not None else [])
        return httpx.Response(404)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"教學評價": eval_url}),  # type: ignore[arg-type]
    )


class _RecordingBroker:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def issue_external_url(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {
            "download_url": "http://127.0.0.1/download/token",
            "single_use": True,
        }


def _graduation_client(upstream_url: str) -> UrpServicesClient:
    grad_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=GRAD_TOK"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if path == "/Edurp.Web/api/acade/login/Student":
            return httpx.Response(200, json={"Role": "Student"})
        if path.endswith("/GraduationStatus"):
            return httpx.Response(200, json="graduated")
        if path.endswith("/GetExportFilePara"):
            return httpx.Response(
                200,
                json=[
                    {
                        "Para_PhsiName": "GradCert",
                        "Para_DispName": "畢業證書",
                        "Para_DispNameInEnglish": "Graduation Certificate",
                    }
                ],
            )
        if path.endswith("/Download/GradCert"):
            return httpx.Response(200, json=upstream_url)
        return httpx.Response(404)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"畢業文件下載": grad_url}),  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "marker",
    [
        "目前暂无计划",
        "暂无计划",
        "No plan",
        "No plans available",
        "no thesis plan",
    ],
)
def test_urpc01_no_plan_markers_detect_placeholder_tables(marker: str) -> None:
    plan = parse_thesis_plan_html(
        f"""
        <div id="content-body">
          <table>
            <thead><tr><th>論文題目</th><th>狀態</th></tr></thead>
            <tbody><tr><td colspan="2">{marker}</td></tr></tbody>
          </table>
        </div>
        """
    )
    assert plan == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }


@pytest.mark.parametrize("marker", ["目前暂无计划", "No plan", "No plans found"])
def test_urpc01_header_only_placeholder_with_copy_is_no_plan(marker: str) -> None:
    plan = parse_thesis_plan_html(
        f"""
        <div id="content-body">
          <p>{marker}</p>
          <table><tr><th>論文題目</th><th>狀態</th></tr></table>
        </div>
        """
    )
    assert plan["has_plan"] is False
    assert plan["tables"] == []


def _vertical_kv_table_html(position: str) -> str:
    banner = '<tr><td colspan="2">基本資料</td></tr>'
    pairs = [
        "<tr><td>姓名</td><td>張三</td></tr>",
        "<tr><td>電郵</td><td>fixture47@example.invalid</td></tr>",
        "<tr><td>專業</td><td>金融學</td></tr>",
    ]
    if position == "leading":
        rows = [banner, *pairs]
    elif position == "middle":
        rows = [pairs[0], banner, *pairs[1:]]
    else:
        rows = [*pairs, banner]
    return f'<table>{"".join(rows)}</table>'


@pytest.mark.parametrize(
    ("position", "expected_rows"),
    [
        (
            "leading",
            [
                ["基本資料"],
                ["姓名", "<redacted>"],
                ["電郵", "<redacted>"],
                ["專業", "金融學"],
            ],
        ),
        (
            "middle",
            [
                ["姓名", "<redacted>"],
                ["基本資料"],
                ["電郵", "<redacted>"],
                ["專業", "金融學"],
            ],
        ),
        (
            "trailing",
            [
                ["姓名", "<redacted>"],
                ["電郵", "<redacted>"],
                ["專業", "金融學"],
                ["基本資料"],
            ],
        ),
    ],
)
def test_urpc02_colspan_single_cell_rows_keep_vertical_kv_redaction(
    position: str, expected_rows: list[list[str]]
) -> None:
    table_html = _vertical_kv_table_html(position)
    study_map = parse_study_map_html(
        f'<div id="content"><label>金融學學士</label>{table_html}</div>'
    )
    assert study_map["tables"] == [expected_rows]

    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"] == [
        {
            "headers": expected_rows[0],
            "rows": expected_rows[1:],
        }
    ]
    dumped = json.dumps([study_map, plan], ensure_ascii=False)
    assert "張三" not in dumped
    assert "fixture47@example.invalid" not in dumped
    assert "姓名" in dumped
    assert "電郵" in dumped


def test_urpc02_horizontal_table_with_single_cell_rows_stays_horizontal() -> None:
    study_map = parse_study_map_html(
        """
        <div id="content"><label>金融學學士</label><table>
          <tr><td colspan="4">課程清單</td></tr>
          <tr><th>姓名</th><th>電郵</th><th>科目</th><th>備註</th></tr>
          <tr><td colspan="4">第一組</td></tr>
          <tr><td>張三</td><td>fixture47@example.invalid</td><td>金融</td><td>無</td></tr>
          <tr><td colspan="4">備註</td></tr>
        </table></div>
        """
    )
    assert study_map["tables"] == [
        [
            ["課程清單"],
            ["姓名", "電郵", "科目", "備註"],
            ["第一組"],
            ["<redacted>", "<redacted>", "金融", "無"],
            ["備註"],
        ]
    ]
    dumped = json.dumps(study_map, ensure_ascii=False)
    assert "張三" not in dumped
    assert "fixture47@example.invalid" not in dumped


def test_urpc02_single_cell_labeled_email_keeps_label_and_redacts_value() -> None:
    rows = [
        [("基本資料", False)],
        [("姓名", False), ("張三", False)],
        [("電郵：fixture47@example.invalid", False)],
        [("電郵", False), ("fixture47@example.invalid", False)],
    ]
    assert sanitize_table_cell_rows(rows) == [
        ["基本資料"],
        ["姓名", "<redacted>"],
        ["電郵：<redacted>"],
        ["電郵", "<redacted>"],
    ]


def test_urpc03_course_level_unpublished_syllabus_keeps_published_table() -> None:
    result = parse_study_map_html(
        """
        <div id="content">
          <label>金融學學士學位課程</label>
          <p>部分課綱尚未發佈</p>
          <table>
            <tr><th>科目</th><th>學分</th><th>課綱</th></tr>
            <tr><td>計量金融</td><td>3</td><td>課綱尚未發佈</td></tr>
          </table>
        </div>
        """
    )
    assert result["published"] is True
    assert result["message"] == "已取得培養方案內容"
    assert result["tables"] == [
        [
            ["科目", "學分", "課綱"],
            ["計量金融", "3", "課綱尚未發佈"],
        ]
    ]


def test_urpc03_only_unpublished_placeholder_table_is_skipped() -> None:
    placeholder_only = parse_study_map_html(
        """
        <div id="content"><label>金融學學士</label>
          <table><tr><td colspan="2">培養方案尚未發佈</td></tr></table>
        </div>
        """
    )
    assert placeholder_only["published"] is False
    assert placeholder_only["message"] == "培養方案尚未發佈"
    assert placeholder_only["tables"] == []

    td_header_placeholder = parse_study_map_html(
        """
        <div id="content"><label>金融學學士</label>
          <table>
            <tr><td>科目</td><td>學分</td></tr>
            <tr><td colspan="2">培養方案尚未發佈</td></tr>
          </table>
        </div>
        """
    )
    assert td_header_placeholder["published"] is False
    assert td_header_placeholder["tables"] == []

    with_real_table = parse_study_map_html(
        """
        <div id="content"><label>金融學學士</label>
          <table><tr><td colspan="2">培養方案尚未發佈</td></tr></table>
          <table>
            <tr><th>科目</th><th>學分</th></tr>
            <tr><td>公司金融</td><td>3</td></tr>
          </table>
        </div>
        """
    )
    assert with_real_table["published"] is True
    assert with_real_table["tables"] == [
        [["科目", "學分"], ["公司金融", "3"]]
    ]


@pytest.mark.parametrize(
    "payload",
    [
        "error",
        "failed",
        "unauthorized",
        "forbidden",
        "500",
        "403",
        "Internal Server Error",
        "²",
        "５００",
    ],
)
def test_urpc04_bare_error_strings_raise_parse_error(payload: str) -> None:
    with pytest.raises(AppError) as err:
        parse_graduation_status(payload)
    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    ("payload", "expected_status", "expected_eligible"),
    [
        ("graduated", "graduated", True),
        ("notGraduated", "notGraduated", False),
        (" outOfThreshold ", "outOfThreshold", False),
        ('"graduated"', "graduated", True),
    ],
)
def test_urpc04_valid_graduation_statuses_remain_valid(
    payload: str, expected_status: str, expected_eligible: bool
) -> None:
    parsed = parse_graduation_status(payload)
    assert parsed["status"] == expected_status
    assert parsed["eligible"] is expected_eligible


def test_urpc04_unknown_non_error_graduation_status_stays_non_eligible() -> None:
    assert parse_graduation_status("pendingReview") == {
        "status": "pendingReview",
        "eligible": False,
        "message": "",
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"problem": {"title": "Server error"}, "data": []},
        {"RFC7807": {"detail": "Bad request"}, "plans": []},
        {"Problem_Details": {"title": "Server error"}, "data": []},
        {"status": {"code": 500}, "data": []},
        {"code": ["500"], "data": [{"id": "PLAN1"}]},
        {"status": {"title": "Maintenance"}, "data": [{"id": "PLAN1"}]},
    ],
)
def test_urpc05_survey_problem_and_nonscalar_envelopes_raise(payload: dict[str, Any]) -> None:
    with pytest.raises(AppError) as err:
        parse_survey_plans(payload)
    assert err.value.code == "urp_parse_error"


def test_urpc05_valid_survey_envelopes_still_return_empty() -> None:
    assert parse_survey_plans({"code": 200, "data": []}) == []
    assert parse_survey_plans({"status": "ok", "plans": []}) == []


def test_urpc06_uppercase_script_ajax_error_redirect_is_not_login() -> None:
    html = (
        "<HTML><HEAD><SCRIPT>function handleAjaxError(xhr) {"
        "if (xhr.status === 401) {"
        "window.location.href = 'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
        "}}</SCRIPT></HEAD><BODY>My Applications</BODY></HTML>"
    )
    assert looks_like_login_html(html, f"https://{config.URP_HOST}/ican/workflow/my") is False

    top_level = (
        "<HTML><HEAD><SCRIPT>"
        "window.location.href = 'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
        "</SCRIPT></HEAD><BODY>Redirecting</BODY></HTML>"
    )
    assert looks_like_login_html(top_level, f"https://{config.URP_HOST}/ican/workflow/my") is True


def test_urpr05_malformed_plan_ids_do_not_merge_distinct_survey_rows() -> None:
    pending = [
        {"id": "PLAN1", "name": "Pending one", "planStatus": "InProgress"},
        {"id": None, "name": "Pending null id", "planStatus": "InProgress"},
        {"id": {"bad": "dict"}, "name": "Pending dict id", "planStatus": "InProgress"},
        {"id": ["bad"], "name": "Pending list id", "planStatus": "InProgress"},
    ]
    expired = [
        {"id": "PLAN1", "name": "Already pending", "planStatus": "Completed"},
        {"id": None, "name": "Completed null id", "planStatus": "Completed"},
        {"name": "Completed missing id", "planStatus": "Completed"},
        {"id": {"bad": "dict"}, "name": "Completed dict id", "planStatus": "Completed"},
        {"id": ["bad"], "name": "Completed list id", "planStatus": "Completed"},
        {"id": "DONE1", "name": "Completed normal", "planStatus": "Completed"},
        {"id": None, "name": "Still in progress", "planStatus": "InProgress"},
    ]
    result = _evaluation_client(
        verify_payload={"access_token": "ACCESS_TOKEN"},
        pending=pending,
        expired=expired,
    ).get_teaching_evaluations()

    assert result["pending_count"] == 4
    assert result["history_available"] is False
    assert result["completed_count"] == 0
    assert result["expired_available"] is True
    rows = result["expired_without_completion_evidence"]
    assert [item["name"] for item in rows] == [item["name"] for item in expired]
    assert all(item["is_expired"] for item in rows)
    assert all("plan_id" not in rows[i] for i in (1, 2, 3, 4, 6))
    assert rows[0]["plan_id"] == result["pending"][0]["plan_id"]


def test_urpr05_boolean_plan_ids_do_not_collide() -> None:
    result = _evaluation_client(
        verify_payload={"access_token": "ACCESS_TOKEN"},
        pending=[{"id": True, "name": "Pending bool", "planStatus": "InProgress"}],
        expired=[{"id": True, "name": "Completed bool", "planStatus": "Completed"}],
    ).get_teaching_evaluations()

    expired = result["expired_without_completion_evidence"][0]
    assert expired["name"] == "Completed bool"
    assert "plan_id" not in expired and "plan_id" not in result["pending"][0]
    assert result["completed"] == []


@pytest.mark.parametrize(
    "bad_token",
    [
        None,
        123,
        True,
        ["AT"],
        {"token": "AT"},
        "",
        "   ",
        "令牌",
        "é",
        "AT\r\nX-Injected: 1",
        "AT\n",
        "AT\r",
        "AT\x00",
    ],
)
def test_urpr06_invalid_access_token_raises_auth_failed(bad_token: Any) -> None:
    calls: list[str] = []
    client = _evaluation_client(
        verify_payload={"access_token": bad_token},
        pending=[],
        expired=[],
        calls=calls,
    )
    with pytest.raises(AppError) as err:
        client.get_teaching_evaluations()
    assert err.value.code == "urp_evaluation_auth_failed"
    assert "/survey-management-api/api/users/me" not in calls


@pytest.mark.parametrize("verify_payload", [["AT"], "AT", 42, None])
def test_urpr06_non_object_verify_payload_raises_auth_failed(verify_payload: Any) -> None:
    client = _evaluation_client(verify_payload=verify_payload, pending=[], expired=[])
    with pytest.raises(AppError) as err:
        client.get_teaching_evaluations()
    assert err.value.code == "urp_evaluation_auth_failed"


@pytest.mark.parametrize(
    "upstream_url",
    [
        f"http://{config.URP_HOST}/graduation/GradCert.pdf",
        f"https://user:pass@{config.URP_HOST}/graduation/GradCert.pdf",
        f"https://{config.URP_HOST}:8443/graduation/GradCert.pdf",
        f"https://{config.URP_HOST}:notaport/graduation/GradCert.pdf",
        "https://[invalid/graduation/GradCert.pdf",
        "https://evil.example/graduation/GradCert.pdf",
        f"https://{config.URP_HOST}@evil.example/graduation/GradCert.pdf",
    ],
)
def test_urpr09_graduation_download_rejects_unsafe_upstream_urls(upstream_url: str) -> None:
    broker = _RecordingBroker()
    client = _graduation_client(upstream_url)
    with pytest.raises(AppError) as err:
        client.get_graduation_document_download_link("GradCert", download_broker=broker)
    assert err.value.code == "unexpected_upstream_schema"
    assert broker.calls == []


def test_urpr09_graduation_download_accepts_explicit_https_443() -> None:
    upstream_url = f"https://{config.URP_HOST}:443/graduation/GradCert.pdf"
    broker = _RecordingBroker()
    client = _graduation_client(upstream_url)
    result = client.get_graduation_document_download_link("GradCert", download_broker=broker)
    assert result["ok"] is True
    assert result["document_id"] == "GradCert"
    assert len(broker.calls) == 1
    assert broker.calls[0]["external_url"] == upstream_url
    assert broker.calls[0]["allowed_hosts"] == {config.URP_HOST}


def test_urpr09_edurp_urlparse_helpers_guard_value_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    malformed_service = quote("https://[invalid?other=BAD", safe="")
    assert (
        UrpServicesClient._edurp_other_from_url(
            f"https://{config.URP_HOST}/outer?service={malformed_service}"
        )
        == ""
    )
    assert UrpServicesClient._edurp_other_from_url("https://[invalid") == ""
    assert UrpServicesClient._is_allowed_edurp_candidate_url("https://[invalid") is False

    requested: list[str] = []
    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(
            lambda request: requested.append(str(request.url)) or httpx.Response(200)
        ),
    )
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._open_edurp_candidate_url(http, "https://[invalid")
    assert err.value.code == "disallowed_host"
    assert requested == []

    def _broken_urlparse(_url: str) -> Any:
        raise ValueError("malformed URL")

    monkeypatch.setattr(urp_edurp_module, "urlparse", _broken_urlparse)
    assert UrpServicesClient._edurp_other_from_url(f"https://{config.URP_HOST}/") == ""
    assert UrpServicesClient._is_allowed_edurp_candidate_url(f"https://{config.URP_HOST}/") is False
    with client._session_client() as http, pytest.raises(AppError) as broken_err:
        client._open_edurp_candidate_url(http, f"https://{config.URP_HOST}/Edurp.web/")
    assert broken_err.value.code == "disallowed_host"
    assert requested == []


def test_urpc02_rowspan_single_cell_data_row_is_still_redacted() -> None:
    result = parse_study_map_html(
        """
        <div id="content"><label>金融學學士</label><table>
          <tr><th>姓名</th><th>學號</th><th>課程</th></tr>
          <tr><td>張三</td><td rowspan="2">B00000154</td><td rowspan="2">Math</td></tr>
          <tr><td>李四</td></tr>
        </table></div>
        """
    )
    dumped = json.dumps(result, ensure_ascii=False)
    assert "張三" not in dumped
    assert "李四" not in dumped
    assert "B00000154" not in dumped
    assert result["tables"] == [
        [
            ["姓名", "學號", "課程"],
            ["<redacted>", "<redacted>", "Math"],
            ["<redacted>"],
        ]
    ]


@pytest.mark.parametrize(
    "table_html",
    [
        "<table><tr><td>課程</td><td>學分</td></tr></table>",
        "<table><tr><td>培養方案</td><td>尚未發佈</td></tr></table>",
        (
            "<table><tr><th>課程</th><th>學分</th></tr>"
            "<tr><td>培養方案</td><td>尚未發佈</td></tr></table>"
        ),
    ],
)
def test_urpc03_page_unpublished_markers_skip_header_and_placeholder_tables(
    table_html: str,
) -> None:
    result = parse_study_map_html(
        f'<div id="content"><label>金融學學士</label><p>培養方案尚未發佈</p>{table_html}</div>'
    )
    assert result["published"] is False
    assert result["message"] == "培養方案尚未發佈"
    assert result["tables"] == []


def test_lib05_probe_urp_timetable_malformed_js_redirect_is_controlled() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == config.TRONCLASS_HOST:
            if request.url.path == "/user/index":
                return httpx.Response(
                    200,
                    text="<html><script>loadApps(1, 2, 'UID123')</script></html>",
                )
            if request.url.path == "/api/my-courses":
                return httpx.Response(200, json={"courses": []})
            if request.url.path == "/api/my-semesters":
                return httpx.Response(200, json={"semesters": []})
            if request.url.path.endswith("/permissions"):
                return httpx.Response(
                    200,
                    json={
                        "groups": [
                            {
                                "apps": [
                                    {
                                        "name": "課表",
                                        "url": f"https://{config.URP_HOST}/TeachingTimetable",
                                    }
                                ]
                            }
                        ]
                    },
                )
            return httpx.Response(404)
        if request.url.host == config.URP_HOST:
            return httpx.Response(
                200,
                text="<script>window.location.href='https://[bad';</script>",
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        return httpx.Response(500)

    http_client = TronClassHttpClient(
        _seed_vault(),
        rpm=60000,
        transport=httpx.MockTransport(handler),
    )
    result = probe_urp_timetable(http_client)
    assert result == {"status": "error", "error_code": "invalid_redirect"}
