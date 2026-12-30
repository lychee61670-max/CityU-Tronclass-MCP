"""Synthetic URP student-view requests. No real account, DNS, or upstream writes."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from test_issue16_urp_parsing import _KeywordTc, _seed_vault

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.urp_academic import parse_survey_plans
from cityu_tronclass_mcp.urp_services import UrpServicesClient

_SETTING = "/survey-management-api/api/system-setting"
_SEMESTER = "/survey-management-api/api/seme/type/me"
_WRITEABLE = "/survey-service-api/api/v1/plans/me/canWrite"
_EXPIRED = "/survey-service-api/api/v1/plans/me/expired"
_LOGIN = "/Edurp.Web/api/acade/login/Student"
_ENABLED = {"surveyIsShowExpiredSurvey": "true"}


def _client(calls: list[str], *, me: dict | None = None, **replies: Any) -> UrpServicesClient:
    """Only explicitly allowed, synthetic request paths have a handler."""
    if me is None:
        me = {"id": "SELF", "token": {"accessToken": "SESSION-B"}}
    settings = replies.get("settings", _ENABLED)
    scripted = {
        _SEMESTER: replies.get("semester", "10"),
        _WRITEABLE: replies.get("pending", []),
        _SETTING: settings,
        _EXPIRED: replies.get("expired", []),
    }
    origin = f"https://{config.URP_HOST}"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        assert request.url.scheme == "https" and request.url.host == config.URP_HOST
        if path == _LOGIN:
            assert request.method == "POST" and json.loads(request.content) == {"other": "FIXTURE"}
            if "login_error" in replies:
                raise replies["login_error"]
            return httpx.Response(200, json={"Role": "Student"})
        assert request.method == "GET" and not request.content
        if path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(200, json=[{"id": 9, "name": "教學評價", "path": "survey"}])
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/9":
            return httpx.Response(200, json=origin + "/survey?other=TEMP")
        if path == "/survey-management-api/api/users/verify":
            assert request.url.params.multi_items() == [("other", "TEMP")]
            if "verify_error" in replies:
                raise replies["verify_error"]
            return httpx.Response(
                replies.get("verify_status", 200), json=replies.get("verify", {"access_token": "SESSION-A"})
            )
        if path == "/survey-management-api/api/users/me":
            assert request.headers["authorization"] == "Bearer SESSION-A"
            return httpx.Response(replies.get("me_status", 200), json=me)
        if path not in scripted:
            pytest.fail(f"Unexpected route {path}")
        expected = me.get("token", {}).get("accessToken", "SESSION-A")
        assert request.headers["authorization"] == f"Bearer {expected}"
        query = request.url.params.multi_items()
        if path == _SETTING:
            assert query == [("keys", "Survey.IsShowExpiredSurvey")]
        elif path == _WRITEABLE:
            assert sorted(query) == [("planStatus", "InProgress"), ("userId", str(me["id"]))]
        elif path == _EXPIRED:
            assert settings == _ENABLED
            assert query == [("userId", str(me["id"]))]
        else:
            assert not query
        value = scripted[path]
        if isinstance(value, Exception):
            raise value
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(200, json=value)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"教學評價": origin + "/Edurp.web/outerLoginForStudent?other=FIXTURE"}),
    )


@pytest.mark.parametrize(
    ("setting", "state", "issue"),
    [
        ({}, "unspecified", "setting_absent"),
        ({"surveyIsShowExpiredSurvey": "false"}, "disabled", "not_enabled"),
        ({"Survey.IsShowExpiredSurvey": "true"}, "unspecified", "setting_absent"),
        ({"surveyIsShowExpiredSurvey": True}, "invalid", "invalid_setting"),
        ({"surveyIsShowExpiredSurvey": 1}, "invalid", "invalid_setting"),
        ({"surveyIsShowExpiredSurvey": None}, "invalid", "invalid_setting"),
        ({"surveyIsShowExpiredSurvey": "TRUE"}, "invalid", "invalid_setting"),
        ({"surveyIsShowExpiredSurvey": " true "}, "invalid", "invalid_setting"),
        ([{"surveyIsShowExpiredSurvey": "true"}], "invalid", "invalid_setting"),
        ({"error": "upstream", **_ENABLED}, "invalid", "urp_parse_error"),
        ({"success": False, **_ENABLED}, "invalid", "urp_parse_error"),
        (httpx.Response(403), "unavailable", "http_403"),
        (httpx.Response(404), "unavailable", "http_404"),
        (httpx.Response(500), "unavailable", "http_500"),
        (httpx.Response(200, text="<html>maintenance</html>"), "unavailable", "invalid_json"),
    ],
)
def test_expired_list_is_never_requested_without_exact_successful_setting(setting, state, issue):
    calls: list[str] = []
    result = _client(
        calls, settings=setting, pending=[{"id": "P", "name": "待填"}]
    ).get_teaching_evaluations()
    assert calls[-2:] == [_WRITEABLE, _SETTING]
    assert _EXPIRED not in calls
    assert result["pending_count"] == 1
    assert result["expired_setting"] == state and result["expired_issue"] == issue
    assert not result["student_view"]["expired_requested"]
    assert result["expired_count"] is None and result["expired_without_completion_evidence"] is None
    assert result["history_available"] is result["expired_available"] is False
    assert result["completion_evidence"] == "unknown" and result["all_completed"] is None


def test_same_plan_different_targets_and_plan_status_cannot_prove_submission():
    calls: list[str] = []
    result = _client(
        calls,
        pending=[
            {"id": 27, "targets": {"targetId": "A", "name": "A"}, "endDatetime": "2027-01-01"},
            {"id": 27, "targets": {"targetId": "B", "name": "B"}},
        ],
        expired=[
            {"id": 27, "targets": {"targetId": "C"}, "planStatus": "Completed"},
            {"id": 27, "targets": {"targetId": "A"}, "planStatus": "Submitted"},
        ],
    ).get_teaching_evaluations()
    assert calls.count(_LOGIN) == 1 and calls[-3:] == [_WRITEABLE, _SETTING, _EXPIRED]
    assert result["pending"][0]["end_at"] == "2027-01-01"
    assert [row["target"]["target_id"] for row in result["pending"]] == ["A", "B"]
    expired = result["expired_without_completion_evidence"]
    assert result["expired_available"] is True and result["expired_count"] == 2
    assert [row["target"]["target_id"] for row in expired] == ["C", "A"]
    assert all(row["is_expired"] for row in expired)
    assert result["history_available"] is False and result["completed_count"] == 0
    assert result["completed"] == [] and result["all_completed"] is None
    assert "SESSION-" not in json.dumps(result) and "SELF" not in json.dumps(result)


@pytest.mark.parametrize(
    ("expired", "issue"),
    [
        (httpx.Response(403), "http_403"),
        (httpx.Response(500, text="private diagnostic"), "http_500"),
        (httpx.Response(200, text="private diagnostic"), "invalid_json"),
        ({"success": False, "data": []}, "urp_parse_error"),
        ({"data": [], "totalCount": 1}, "urp_parse_error"),
        ([{"invalid": []}], "urp_parse_error"),
        (httpx.ReadTimeout("private diagnostic"), "network_error"),
    ],
)
def test_optional_failure_preserves_current_pending(expired, issue):
    calls: list[str] = []
    value = _client(calls, pending=[{"id": "P"}], expired=expired).get_teaching_evaluations()
    assert value["pending_count"] == 1 and value["pending_available"]
    assert value["expired_setting"] == "enabled"
    assert value["expired_issue"] == issue and value["expired_count"] is None
    assert "private diagnostic" not in json.dumps(value)


def test_zero_visible_rows_are_not_a_submission_receipt():
    calls: list[str] = []
    app = build_server(urp_services=_client(calls, me={"id": 93}))

    async def run():
        raw = await app.call_tool("get_teaching_evaluations", {})
        return json.loads(raw.content[0].text)

    result = asyncio.run(run())
    assert calls[-3:] == [_WRITEABLE, _SETTING, _EXPIRED]
    assert result["pending_count"] == result["expired_count"] == 0
    assert result["expired_without_completion_evidence"] == []
    assert result["history_issue"] == "not_in_student_view"
    assert result["completion_evidence"] == "unknown" and result["all_completed"] is None
    assert "未知" in result["message"]


@pytest.mark.parametrize("account", [True, 0, -1, [], {}, "  ", "bad\n", None])
def test_invalid_user_id_never_widens_a_personal_filter(account):
    calls: list[str] = []
    with pytest.raises(AppError) as error:
        _client(calls, me={"id": account}).get_teaching_evaluations()
    assert error.value.code == "unexpected_upstream_schema"
    assert _WRITEABLE not in calls and _SETTING not in calls


def test_invalid_updated_credential_aborts_without_fallback():
    calls: list[str] = []
    with pytest.raises(AppError) as error:
        _client(calls, me={"id": "SELF", "token": {"accessToken": "bad\n"}}).get_teaching_evaluations()
    assert error.value.code == "urp_evaluation_auth_failed" and _WRITEABLE not in calls


@pytest.mark.parametrize("component", ["pending", "settings", "expired", "semester"])
def test_session_rejection_is_never_masked_by_optional_status(component):
    calls: list[str] = []
    with pytest.raises(AppError) as error:
        _client(calls, **{component: httpx.Response(401)}).get_teaching_evaluations()
    assert error.value.code == "needs_browser_sso"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"items": [], "data": [{"id": "A"}]},
        {"items": [], "hasMore": True},
        {"items": [{"id": "A"}], "total": 3},
        [{"id": "A"}, {"unknown": "value"}],
        [{"id": {"user": "private diagnostic"}}],
    ],
)
def test_malformed_or_partial_pending_list_stops_before_optional_expired_read(payload):
    calls: list[str] = []
    with pytest.raises(AppError) as error:
        _client(calls, pending=payload).get_teaching_evaluations()
    assert error.value.code == "urp_parse_error" and _SETTING not in calls


def test_compatible_envelopes_and_limited_target_metadata():
    rows = parse_survey_plans(
        {
            "data": [
                {
                    "id": "P",
                    "targets": [{"name": {"answer": "private diagnostic"}, "targetId": []}] * 21,
                    "respondentId": "private diagnostic",
                    "startDatetime": {"raw": "private diagnostic"},
                }
            ],
            "totalCount": 1,
            "hasMore": False,
        },
        student_list=True,
    )
    assert rows[0]["targets_truncated"] is True and len(rows[0]["targets"]) == 20
    assert "private diagnostic" not in json.dumps(rows)
    assert parse_survey_plans({}) == []


def test_unavailable_semester_does_not_hide_the_primary_list():
    calls: list[str] = []
    result = _client(calls, semester=httpx.ReadTimeout("fixture failure"), pending=[{"id": "P"}])
    data = result.get_teaching_evaluations()
    assert data["pending_count"] == 1 and data["semester_type_available"] is False
    assert data["semester_type_issue"] == "network_error"
    assert data["expired_available"] is True


def test_pending_failure_does_not_trigger_other_questionnaire_reads():
    calls: list[str] = []
    with pytest.raises(AppError) as error:
        _client(calls, pending=httpx.Response(500, text="private diagnostic")).get_teaching_evaluations()
    assert error.value.code == "urp_evaluation_fetch_failed"
    assert "private diagnostic" not in str(error.value)
    assert _SETTING not in calls and _EXPIRED not in calls


def test_student_view_does_not_return_labels_with_personal_identifiers():
    value = _client(
        [],
        settings={},
        pending=[
            {
                "id": "P",
                "name": "測試問卷 學號：F24000000000",
                "targets": {"name": "學生姓名：測試用戶", "targetId": "F24000000000"},
            }
        ],
    ).get_teaching_evaluations()
    text = json.dumps(value, ensure_ascii=False)
    assert "F24000000000" not in text and "測試用戶" not in text
    assert "校方頁面未提供啟用標記" in value["message"]


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [], "pages": 2},
        {"plans": [], "page": 2},
        {"data": [], "meta": {"total": 3}},
        {"data": [], "metadata": {"pagination": {"totalPages": 3}}},
        {"items": [], "pagination": {"currentPage": 2}},
        {"items": [], "pageInfo": {"hasNextPage": True}},
        {"items": [], "offset": 12},
        {"items": [], "meta": {"nextPageToken": "later"}},
        {"items": [], "links": {"next": "/next"}},
        {"items": [], "hasPrevious": True},
        {"items": [], "next": "later"},
        {"plans": [], "meta": {"nextPageUrl": "/later"}},
        {"plans": [], "meta": {"pageIndex": 2}},
        {"items": [{"name": 123}]},
        {"items": [{"targets": []}]},
        {"items": [{"targets": {}}]},
        {"items": [{"targets": [{"targetId": "A"}]}]},
        {"items": [{"planStatus": "InProgress"}]},
        {"items": [{"name": "  "}]},
        {"items": [{"id": ""}]},
        {"items": [{"name": "A"}, {"targets": []}]},
    ],
)
def test_incomplete_page_or_empty_survey_row_is_not_a_trusted_count(payload):
    with pytest.raises(AppError) as exc:
        parse_survey_plans(payload, student_list=True)
    assert exc.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [], "pages": 0, "total": 0},
        {"plans": [], "page": 1, "pages": 1, "meta": {"total": 0}},
        {"data": [], "meta": {"page": 1, "total": "0", "hasNextPage": False}},
        {"data": [], "links": {"next": None}, "offset": 0},
    ],
)
def test_a_complete_empty_student_list_stays_empty(payload):
    assert parse_survey_plans(payload, student_list=True) == []


def test_get_changes_retains_last_visible_count_when_pagination_or_rows_are_incomplete():
    payload = {"items": [{"id": "P"}]}
    svc = _client([], settings={}, pending=payload)
    app = build_server(vault=svc.vault, urp_services=svc)

    async def call():
        response = await app.call_tool("get_changes", {"source": "evaluations", "action": "check"})
        return json.loads(response.content[0].text)

    first = asyncio.run(call())
    assert first.get("state") == "baseline_created", first
    assert first["observed_count"] == 1
    before = svc.vault.changes_file.read_bytes()
    for invalid in (
        {"items": [], "pages": 2},
        {"plans": [], "page": 2},
        {"data": [], "meta": {"total": 3}},
        {"items": [{"targets": []}]},
    ):
        payload.clear()
        payload.update(invalid)
        failed = asyncio.run(call())
        assert failed.get("error", {}).get("code") == "urp_parse_error"
        assert svc.vault.changes_file.read_bytes() == before
    payload.clear()
    payload.update({"items": [], "page": 1, "pages": 1, "total": 0})
    final = asyncio.run(call())
    assert final["observed_count"] == 0
    assert final["changes"][0]["old"]["pending_count"] == 1


@pytest.mark.parametrize(
    "text",
    [
        "staff-private@example.invalid",
        "/downloads/private-ticket",
        "/download/private-ticket",
        "downloads/private-ticket",
        "../download/private-ticket",
        "token=private-value",
        "authorization: Bearer private-value",
        "https://example.invalid/?token=private-value",
    ],
)
def test_survey_strings_and_nested_targets_remove_private_text(text):
    field = f"評價 {text}"
    rows = parse_survey_plans(
        [
            {"id": "P", "name": field, "targets": {"name": field, "targetId": field}},
            {"id": "Q", "name": field, "targets": [{"name": field, "targetId": field}]},
        ],
        student_list=True,
    )
    body = json.dumps(rows, ensure_ascii=False)
    assert "private" not in body and "example.invalid" not in body
    assert all("評價" in row["name"] for row in rows)
    assert rows[0]["target"]["name"] == rows[1]["targets"][0]["name"]


def test_display_setting_absence_is_not_declared_a_school_denial():
    value = _client([], settings={}).get_teaching_evaluations()
    assert "校方頁面未提供啟用標記" in value["message"]
    assert "未啟用逾期清單" not in value["message"]


def test_http_partial_content_does_not_establish_an_empty_pending_list():
    calls: list[str] = []
    with pytest.raises(AppError) as error:
        _client(calls, pending=httpx.Response(206, json=[])).get_teaching_evaluations()
    assert error.value.code == "urp_evaluation_fetch_failed"
    assert _SETTING not in calls


def test_optional_semester_metadata_cannot_leak_arbitrary_labels():
    result = _client([], semester="10 token=private-value").get_teaching_evaluations()
    assert "private-value" not in json.dumps(result)


@pytest.mark.parametrize(
    "payload",
    [
        {"verify": {"success": False, "access_token": "SESSION-A"}},
        {"verify": {"errors": ["DENIED"], "access_token": "SESSION-A"}},
        {"me": {"id": "SELF", "success": False}},
        {"me": {"id": "SELF", "error": "DENIED"}},
        {"me": {"id": "SELF", "token": {"success": False, "accessToken": "SESSION-B"}}},
        {"me_status": 206},
        {"verify_status": 206},
    ],
)
def test_stale_identity_values_in_rejection_never_select_personal_survey(payload):
    calls = []
    with pytest.raises(AppError) as e:
        _client(calls, **payload).get_teaching_evaluations()
    assert e.value.code in {"urp_parse_error", "urp_fetch_failed", "urp_evaluation_auth_failed"}
    assert not set(calls).intersection({_WRITEABLE, _SETTING, _EXPIRED, _SEMESTER})
    assert "SESSION" not in json.dumps(e.value.to_result())


@pytest.mark.parametrize(
    ("option", "endpoint"),
    [
        ("login_error", _LOGIN),
        ("verify_error", "/survey-management-api/api/users/verify"),
    ],
)
def test_authentication_is_not_repeated_on_an_ambiguous_timeout(option, endpoint):
    calls = []
    with pytest.raises(AppError) as err:
        _client(calls, **{option: httpx.ReadTimeout("sensitive")}).get_teaching_evaluations()
    assert err.value.code == "network_error"
    assert calls.count(endpoint) == 1 and calls[-1] == endpoint
    assert "sensitive" not in json.dumps(err.value.to_result())
