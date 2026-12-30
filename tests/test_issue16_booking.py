"""Regression tests for Issue #16 room booking and workflow parser findings.

All HTTP interactions here use offline ``httpx.MockTransport`` handlers; no
real URP or CityU endpoint is ever contacted.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_room_booking import (
    _booking_code_result,
    _booking_error_field_has_real_error,
    _booking_error_field_present,
    _booking_is_numeric_scalar,
    _booking_response_flag,
    _extract_booking_error_text,
    _has_higher_application_number,
    _is_room_login_redirect,
)
from cityu_tronclass_mcp.urp_rooms import (
    _field_category_link,
    _parse_compact_time,
    extract_booking_error_message,
    parse_single_day_room_timetable,
    parse_time_to_minutes,
    parse_workflow_room_templates,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.urp_workflows import (
    has_visible_workflow_history_link,
    parse_my_workflow_applications,
    parse_workflow_template_fields,
)
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

UNKNOWN_FLAG_PAYLOADS: list[dict[str, Any]] = [
    {"ok": "maybe"},
    {"Ok": "pending"},
    {"success": "unknown"},
    {"isSuccess": "pending"},
    {"is_success": "未知"},
    {"ok": "maybe", "code": 200},
    {"success": "pending", "result": True},
    {"is_success": "unknown", "ok": True},
    {"result": "conflict", "code": 200},
    {"status": "pending", "ok": True},
    {"result": "0", "code": 200},
    {"status": "1", "ok": True},
    {"ok": "²", "code": 200},
    {"is_success": 2},
]

MALFORMED_MY_HTML = """
<html><body><table>
  <thead><tr>
    <th>標題</th><th>表單名稱</th><th>遞交人</th>
    <th>所屬部門</th><th>狀態</th><th>提交時間</th>
  </tr></thead>
  <tbody><tr>
    <td><a href="/urp/ican/workflow/9001/history-task">查看</a></td>
    <td>審批中</td>
  </tr></tbody>
</table></body></html>
"""

EMPTY_MY_HTML = """
<html><body><table>
  <tr><th>標題</th><th>表單名稱</th><th>遞交人</th>
  <th>所屬部門</th><th>狀態</th><th>提交時間</th></tr>
</table></body></html>
"""


@pytest.fixture(autouse=True)
def _freeze_booking_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)


def _room_test_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "issue16_room_test_helper",
        Path(__file__).with_name("test_urp_rooms.py"),
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp-session",
                    domain=config.URP_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client(mock: Any, *, handler: Any = None) -> UrpServicesClient:
    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler or mock.handler),
    )


def _client_with_counts(mock: Any) -> tuple[UrpServicesClient, dict[str, int]]:
    counts = {"my": 0, "post": 0}
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/my":
            counts["my"] += 1
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            counts["post"] += 1
        return original(request)

    return _client(mock, handler=handler), counts


def _book(client: UrpServicesClient) -> dict[str, Any]:
    return client.book_seminar_room(
        "taipa",
        "2026-12-19",
        "10:00",
        "11:00",
        "HLG101",
    )


@pytest.mark.parametrize(
    "key",
    [
        "ok",
        "OK",
        "success",
        "Success",
        "isSuccess",
        "IsSuccess",
        "is_success",
        "IS_SUCCESS",
        "result",
        "Result",
        "status",
        "Status",
    ],
)
@pytest.mark.parametrize("value", ["conflict", "pending", "未知", "2", 2, {"unexpected": True}])
def test_issue16_unknown_nonempty_flag_values_are_ambiguous(key: str, value: Any) -> None:
    assert _booking_response_flag(key, value) == (None, True)


@pytest.mark.parametrize("key", ["ok", "success", "isSuccess", "is_success", "result", "status"])
@pytest.mark.parametrize("value", [None, "", "   "])
def test_issue16_empty_flag_values_are_not_ambiguous(key: str, value: Any) -> None:
    assert _booking_response_flag(key, value) == (None, False)


@pytest.mark.parametrize(
    "key",
    ["ok", "success", "isSuccess", "is_success", "result", "status"],
)
@pytest.mark.parametrize(
    "value",
    ["failure", "FAILURE", "ko", "KO", "nok", "failed", "FALSE", False],
)
def test_issue16_failure_words_are_explicit_failures(key: str, value: Any) -> None:
    assert _booking_response_flag(key, value) == (False, False)


@pytest.mark.parametrize("key", ["ok", "OK", "success", "isSuccess", "is_success"])
def test_issue16_non_status_flag_zero_is_false(key: str) -> None:
    assert _booking_response_flag(key, 0) == (False, False)


@pytest.mark.parametrize("key", ["result", "Result", "status", "Status"])
@pytest.mark.parametrize("value", [0, 1, "0", "1"])
def test_issue16_status_numeric_values_stay_ambiguous(key: str, value: Any) -> None:
    assert _booking_response_flag(key, value) == (None, True)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, False), (1, True), ("0", False), ("1", True)],
)
@pytest.mark.parametrize("key", ["ok", "success", "isSuccess", "is_success"])
def test_issue16_non_status_numeric_flags_keep_known_values(
    key: str,
    value: Any,
    expected: bool,
) -> None:
    assert _booking_response_flag(key, value) == (expected, False)


@pytest.mark.parametrize("kind", ["code", "error_code", "status_code"])
@pytest.mark.parametrize("value", ["failure", "ko"])
def test_issue16_code_failure_words_are_explicit_failures(kind: str, value: str) -> None:
    assert _booking_code_result(kind, value) == (False, False)


@pytest.mark.parametrize(
    ("payload", "expected_reason"),
    [
        ({"ok": "failure"}, ""),
        ({"ok": "ko"}, ""),
        ({"success": "failure"}, ""),
        ({"success": "ko"}, ""),
        ({"isSuccess": "failure"}, ""),
        ({"isSuccess": "ko"}, ""),
        ({"is_success": False}, ""),
        ({"is_success": "false"}, ""),
        ({"IS_SUCCESS": "failure"}, ""),
        ({"ok": True, "is_success": False}, ""),
        ({"Result": "ko"}, ""),
        ({"status": "ko"}, ""),
        ({"ok": True, "ErrMsg": "時段衝突"}, "時段衝突"),
        ({"code": 200, "err_msg": "房間不可用"}, "房間不可用"),
        ({"success": True, "ErrorMsg": "超過上限"}, "超過上限"),
        ({"ok": True, "ErrMsg": "申請人 F24TEST 不符合資格"}, "不符合資格"),
        ({"ok": True, "message": "OK", "errorMessage": "真實原因"}, "真實原因"),
        ({"Result": True, "err_msg": "OK", "ErrMsg": "配額不足"}, "配額不足"),
    ],
)
def test_issue16_rejection_aliases_never_return_submitted(
    payload: dict[str, Any],
    expected_reason: str,
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    # Recording stays enabled: even if a row was produced on 2xx, an explicit
    # rejection must fail instead of being reported as submitted=True.
    mock.workflow_post_json = payload
    client, counts = _client_with_counts(mock)

    with pytest.raises(AppError) as rejected:
        _book(client)

    assert rejected.value.code == "urp_booking_failed"
    assert counts["post"] == 1
    if expected_reason:
        assert expected_reason in rejected.value.message
    if "F24TEST" in json.dumps(payload, ensure_ascii=False):
        assert "F24TEST" not in rejected.value.message
        assert "<redacted>" in rejected.value.message


@pytest.mark.parametrize("payload", UNKNOWN_FLAG_PAYLOADS)
def test_issue16_unknown_flag_checks_list_without_treating_new_number_as_receipt(
    payload: dict[str, Any],
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    mock.workflow_post_json = payload
    client, counts = _client_with_counts(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert counts["my"] == 2
    assert counts["post"] == 1


@pytest.mark.parametrize("payload", UNKNOWN_FLAG_PAYLOADS)
def test_issue16_unknown_flag_without_confirmation_stays_unknown(
    payload: dict[str, Any],
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = payload
    client, counts = _client_with_counts(mock)

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert counts["my"] == 2
    assert counts["post"] == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"is_success": True},
        {"IS_SUCCESS": "true"},
        {"Ok": True},
        {"success": "yes"},
        {"Result": True},
    ],
)
def test_issue16_true_flag_aliases_are_explicit_success(
    payload: dict[str, Any],
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = payload
    client, counts = _client_with_counts(mock)

    result = _book(client)

    assert result["submitted"] is True
    assert counts["my"] == 1
    assert counts["post"] == 1


def test_issue16_fetch_application_snapshot_none_for_visible_unparseable_rows(
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/my":
            return httpx.Response(200, text=MALFORMED_MY_HTML)
        return original(request)

    assert has_visible_workflow_history_link(MALFORMED_MY_HTML) is True
    assert parse_my_workflow_applications(MALFORMED_MY_HTML) == []
    client = _client(mock, handler=handler)
    with client._session_client() as raw_client:
        assert client._fetch_application_snapshot(raw_client, campus_key="taipa") is None


def test_issue16_valid_empty_application_snapshot_remains_empty_dict(
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/my":
            return httpx.Response(200, text=EMPTY_MY_HTML)
        return original(request)

    client = _client(mock, handler=handler)
    with client._session_client() as raw_client:
        assert client._fetch_application_snapshot(raw_client, campus_key="taipa") == {}


def test_issue16_unparseable_visible_history_rows_keep_result_unknown(
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"result": 1, "message": "失敗"}
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/my":
            return httpx.Response(200, text=MALFORMED_MY_HTML)
        return original(request)

    client = _client(mock, handler=handler)
    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"ErrMsg": "時段衝突"}, "時段衝突"),
        ({"err_msg": "房間不可用"}, "房間不可用"),
        ({"ErrorMsg": "超過上限"}, "超過上限"),
        ({"ErrMsg": "OK", "err_msg": "真實原因"}, "真實原因"),
        ({"message": "OK", "errorMessage": "時段衝突"}, "時段衝突"),
        ({"message": "  No Error  ", "ErrMsg": "房間不可用"}, "房間不可用"),
        ({"err_msg": "ok", "ErrorMsg": "超過上限"}, "超過上限"),
        ({"message": "   ", "error": "", "errMsg": "真實原因"}, "真實原因"),
        ({"errMsg": "OK", "ErrMsg": "配額不足"}, "配額不足"),
        ({"message": "OK", "errorMessage": ["OK", "時段衝突"]}, "時段衝突"),
        (
            {"message": "OK", "error": {"message": "No Error", "errorMessage": "表單驗證失敗"}},
            "表單驗證失敗",
        ),
        ({"errors": [{"message": "OK", "errorMessage": "欄位無效"}]}, "欄位無效"),
    ],
)
def test_issue16_error_extractors_skip_neutral_messages_and_scan_aliases(
    payload: dict[str, Any],
    expected: str,
) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    message = extract_booking_error_message(raw)
    extracted = _extract_booking_error_text(raw, None)

    assert message == expected
    assert extracted == expected
    assert "OK" not in extracted


@pytest.mark.parametrize(
    "payload",
    [
        {"message": "OK"},
        {"ErrMsg": "Success"},
        {"err_msg": " No Error "},
        {"message": "ok", "errorMessage": "succeeded"},
    ],
)
def test_issue16_error_extractors_ignore_neutral_only_payloads(payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False)
    assert extract_booking_error_message(raw) == ""
    assert _extract_booking_error_text(raw, None) == ""


def test_issue16_error_extractor_redacts_new_aliases() -> None:
    raw = json.dumps(
        {"message": "OK", "ErrMsg": "申請人 F24TEST 不符合資格"},
        ensure_ascii=False,
    )
    for message in (
        extract_booking_error_message(raw, redact_values=("F24TEST",)),
        _extract_booking_error_text(raw, None, redact_values=("F24TEST",)),
    ):
        assert "不符合資格" in message
        assert "F24TEST" not in message
        assert "<redacted>" in message


def test_issue16_parse_my_applications_ignores_nested_table_links_and_pii() -> None:
    html = """
    <html><body>
      <table class="outer">
        <tr>
          <td>8000 - 提交人甲/S00000001 - 研討室借用</td>
          <td>提交人甲</td>
          <td>圖書館</td>
          <td>審批中</td>
          <td>2026-12-20 10:00</td>
          <td>
            <table class="inner">
              <tr>
                <td><a href="/urp/ican/workflow/9001/history-task">9001 - 提交人乙/S00000002 - 研討室借用</a></td>
                <td>研討室借用</td>
                <td>提交人乙</td>
                <td>圖書館</td>
                <td>審批中</td>
                <td>2026-12-21 10:00</td>
              </tr>
            </table>
          </td>
        </tr>
        <tr>
          <td><a href="/urp/ican/workflow/9002/history-task">9002 - 提交人丙/S00000003 - 成績證明申請</a></td>
          <td>成績證明申請</td>
          <td>提交人丙</td>
          <td>教務處</td>
          <td>已完成</td>
          <td>2026-12-22 09:00</td>
        </tr>
      </table>
    </body></html>
    """
    applications = parse_my_workflow_applications(html)

    assert sorted(item["application_no"] for item in applications) == ["9001", "9002"]
    assert len(applications) == 2
    by_no = {item["application_no"]: item for item in applications}
    assert by_no["9001"]["detail_path"] == "/urp/ican/workflow/9001/history-task"
    assert by_no["9002"]["detail_path"] == "/urp/ican/workflow/9002/history-task"
    dumped = json.dumps(applications, ensure_ascii=False)
    for secret in (
        "提交人甲",
        "提交人乙",
        "提交人丙",
        "S00000001",
        "S00000002",
        "S00000003",
    ):
        assert secret not in dumped


def test_issue16_parse_my_applications_prefers_own_row_link_over_nested_table() -> None:
    html = """
    <html><body>
      <table class="outer">
        <tr>
          <td>8000 - 提交人甲/S00000001 - 研討室借用</td>
          <td>研討室借用</td>
          <td>提交人甲</td>
          <td>圖書館</td>
          <td>審批中</td>
          <td>2026-12-20 10:00</td>
          <td>
            <table class="inner">
              <tr>
                <td><a href="/urp/ican/workflow/9001/history-task">9001 - 提交人乙/S00000002 - 研討室借用</a></td>
                <td>研討室借用</td>
                <td>提交人乙</td>
                <td>圖書館</td>
                <td>審批中</td>
              </tr>
            </table>
          </td>
          <td><a href="/urp/ican/workflow/9002/history-task">9002 - 提交人丙/S00000003 - 成績證明申請</a></td>
        </tr>
      </table>
    </body></html>
    """
    applications = parse_my_workflow_applications(html)
    assert sorted(item["application_no"] for item in applications) == ["8000", "9001"]
    by_no = {item["application_no"]: item for item in applications}
    assert by_no["9001"]["detail_path"] == "/urp/ican/workflow/9001/history-task"
    assert by_no["8000"]["detail_path"] == "/urp/ican/workflow/9002/history-task"
    assert by_no["8000"]["submitted_at"] == "2026-12-20 10:00"
    dumped = json.dumps(applications, ensure_ascii=False)
    for secret in ("提交人甲", "提交人乙", "提交人丙", "S00000001", "S00000002", "S00000003"):
        assert secret not in dumped


def test_issue16_parse_workflow_room_templates_uses_first_visible_casefolded_item() -> None:
    html = """
    <html><body>
      <div hidden>
        <table>
          <tr>
            <td><span class="form-template-name">圖書館（氹仔校區）研討室借用申請</span></td>
            <td><a href="/urp/ican/workflow/new?templateId=9999">發起申請</a></td>
          </tr>
          <tr>
            <td><span class="form-template-name">金龍校區討論室借用申請</span></td>
            <td><a href="/urp/ican/workflow/new?templateId=8888">發起申請</a></td>
          </tr>
        </table>
      </div>
      <table>
        <tr>
          <td><span class="form-template-name">图书馆（氹仔校区）研讨室借用申请 library (TAIPA campus) DISCUSSION ROOM form</span></td>
          <td><a href="/urp/ican/workflow/new?templateId=4145">發起申請</a></td>
        </tr>
        <tr>
          <td><span class="form-template-name">圖書館（氹仔校區）討論室借用申請</span></td>
          <td><a href="/urp/ican/workflow/new?templateId=4000">發起申請</a></td>
        </tr>
        <tr>
          <td><span class="form-template-name">研究生圖書資訊服務中心（金龙校区）研讨室借用申请 GOLDEN DRAGON discussion room</span></td>
          <td><a href="/urp/ican/workflow/new?templateId=4089">發起申請</a></td>
        </tr>
        <tr>
          <td><span class="form-template-name">金龍校區研討室借用申請</span></td>
          <td><a href="/urp/ican/workflow/new?templateId=4001">發起申請</a></td>
        </tr>
      </table>
    </body></html>
    """
    assert parse_workflow_room_templates(html) == {
        "taipa": "4145",
        "golden_dragon": "4089",
    }


def test_issue16_parse_workflow_room_templates_ignores_hidden_entries() -> None:
    hidden_only = (
        '<div style="display:none"><table><tr>'
        '<td><span class="form-template-name">圖書館（氹仔校區）研討室借用申請</span></td>'
        '<td><a href="/urp/ican/workflow/new?templateId=4145">發起申請</a></td>'
        "</tr></table></div>"
    )
    assert parse_workflow_room_templates(hidden_only) == {}

    visible_then_hidden = """
    <table>
      <tr>
        <td><span class="form-template-name">圖書館（氹仔校區）研討室借用申請</span></td>
        <td><a href="/urp/ican/workflow/new?templateId=4145">發起申請</a></td>
      </tr>
    </table>
    <div hidden><table>
      <tr>
        <td><span class="form-template-name">圖書館（氹仔校區）研討室借用申請</span></td>
        <td><a href="/urp/ican/workflow/new?templateId=9999">發起申請</a></td>
      </tr>
    </table></div>
    """
    assert parse_workflow_room_templates(visible_then_hidden) == {"taipa": "4145"}


def test_issue16_parse_my_applications_skips_malformed_urls() -> None:
    html = """
    <html><body><table>
      <tr><th>標題</th><th>表單名稱</th><th>遞交人</th><th>所屬部門</th><th>狀態</th></tr>
      <tr>
        <td><a href="http://[::1/urp/ican/workflow/9002/history-task">9002 - 壞連結</a></td>
        <td>壞連結表單</td><td>提交人</td><td>圖書館</td><td>審批中</td>
      </tr>
      <tr>
        <td><a href="https://urp.cityu.edu.mo:bad/urp/ican/workflow/9003/history-task">9003 - 壞埠號</a></td>
        <td>壞埠號表單</td><td>提交人</td><td>圖書館</td><td>審批中</td>
      </tr>
      <tr>
        <td><a href="/urp/ican/workflow/9001/history-task">9001 - 正常</a></td>
        <td>正常表單</td><td>提交人</td><td>圖書館</td><td>審批中</td>
      </tr>
    </table></body></html>
    """
    applications = parse_my_workflow_applications(html)
    assert [item["application_no"] for item in applications] == ["9001"]


def test_issue16_parse_workflow_template_fields_skips_malformed_links() -> None:
    form_html = """
    <input type="hidden" name="form-json" value='{"fields":[
      {"id":"link1","name":"壞連結","type":"link","link":"https://[::1/urp/ican/workflow/x"},
      {"id":"link2","name":"壞埠號","type":"link","link":"https://urp.cityu.edu.mo:bad/form"},
      {"id":"link3","name":"正常連結","type":"link","link":"https://urp.cityu.edu.mo/Edurp.web/Form"}
    ]}' />
    """
    fields = parse_workflow_template_fields(form_html)
    by_id = {field["field_id"]: field for field in fields}
    assert "link" not in by_id["link1"]
    assert "link" not in by_id["link2"]
    assert by_id["link3"]["link"] == "https://urp.cityu.edu.mo/Edurp.web/Form"


def test_issue16_field_category_link_skips_malformed_url() -> None:
    assert (
        _field_category_link(
            {"link": "https://[::1/RoomManagement/Reports/Room/customizedroomrental?category=01"}
        )
        is None
    )
    assert (
        _field_category_link(
            {
                "link": (
                    "https://urp.cityu.edu.mo:bad/RoomManagement/Reports/Room/"
                    "customizedroomrental?category=01"
                )
            }
        )
        is None
    )


def test_issue16_room_login_redirect_check_handles_malformed_urls() -> None:
    assert _is_room_login_redirect("http://[::1/login") is False
    assert _is_room_login_redirect("https://urp.cityu.edu.mo:bad/room") is False
    assert _is_room_login_redirect("https://urp.cityu.edu.mo/login") is True


def test_issue16_room_timetable_malformed_redirect_raises_controlled_error(
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.url.path == "/RoomManagement/WebPage/RoomListForForm.aspx"
            and request.method == "POST"
        ):
            return httpx.Response(302, headers={"Location": "//[bad"})
        return original(request)

    client = _client(mock, handler=handler)
    with pytest.raises(AppError) as err:
        client.get_seminar_room_availability("taipa", "2026-12-18")
    assert err.value.code == "urp_fetch_failed"


def test_issue16_available_room_malformed_redirect_raises_controlled_error(
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/RoomManagement/Reports/Room/GetAvailableRoom":
            return httpx.Response(302, headers={"Location": "//[bad"})
        return original(request)

    client = _client(mock, handler=handler)
    with pytest.raises(AppError) as err:
        _book(client)
    assert err.value.code == "urp_fetch_failed"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 0


@pytest.mark.parametrize(
    "location",
    [
        "//[bad",
        "https://urp.cityu.edu.mo:99999/urp/ican/workflow/my",
    ],
)
def test_issue16_booking_post_malformed_redirect_is_unknown(
    location: str,
    isolated_env: Path,
) -> None:
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    original = mock.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            mock.post_paths.append(request.url.path)
            return httpx.Response(302, headers={"Location": location})
        return original(request)

    client = _client(mock, handler=handler)
    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_issue16_unicode_digits_do_not_crash_numeric_checks() -> None:
    assert _has_higher_application_number({"row": "²"}, {"row": "²", "new": "²"}) is False
    assert _has_higher_application_number({"row": "٢"}, {"row": "٢", "new": "٢"}) is False
    assert _has_higher_application_number({"row": "9000"}, {"row": "9000", "new": "9002"}) is True
    assert _booking_code_result("code", "²") == (False, False)
    assert _booking_code_result("code", "٢") == (False, False)
    assert _booking_is_numeric_scalar("²") is False
    assert _booking_is_numeric_scalar("٢") is False
    assert _parse_compact_time("²²²²") is None
    assert _parse_compact_time("٢٣٠٠") is None
    assert _parse_compact_time("2300") == 1380


def test_large_or_zero_padded_numbers_are_diagnostic_only() -> None:
    assert not _has_higher_application_number({"a": "99"}, {"b": "00099"})
    assert not _has_higher_application_number({"a": "1" * 5000}, {"b": "99"})
    assert _has_higher_application_number({"a": "99"}, {"b": "1" * 5000})


def test_issue16_parse_time_rejects_unicode_digits() -> None:
    with pytest.raises(AppError) as err:
        parse_time_to_minutes("١٠:٠٠")
    assert err.value.code == "invalid_time"
    assert parse_time_to_minutes("10:00") == 600


def test_issue16_timetable_used_cell_with_unicode_digits_is_controlled_error() -> None:
    html = (
        '<html><body><table id="ContentPlaceHolder1_uiTable">'
        "<tr><td>HLG101 研討室</td><td>15</td>"
        '<td class="Used">١٢٣٠-١٤٣٠</td></tr>'
        "</table></body></html>"
    )
    with pytest.raises(AppError) as err:
        parse_single_day_room_timetable(html)
    assert err.value.code == "urp_parse_error"


def test_issue16_workflow_application_no_requires_ascii_digits() -> None:
    html = """
    <html><body><table>
      <tr><th>標題</th><th>表單名稱</th></tr>
      <tr>
        <td><a href="/urp/ican/workflow/9001/history-task">٢٠٢٦ - 提交人甲/S00000001 - 研討室借用</a></td>
        <td>研討室借用</td><td>提交人甲</td><td>圖書館</td><td>審批中</td>
      </tr>
      <tr>
        <td><a href="/urp/ican/workflow/9002/history-task">۹۰۰۲ - 提交人乙/S00000002 - 研討室借用</a></td>
        <td>研討室借用</td><td>提交人乙</td><td>圖書館</td><td>審批中</td>
      </tr>
      <tr>
        <td><a href="/urp/ican/workflow/9003/history-task">9003 - 提交人丙/S00000003 - 研討室借用</a></td>
        <td>研討室借用</td><td>提交人丙</td><td>圖書館</td><td>審批中</td>
      </tr>
    </table></body></html>
    """
    applications = parse_my_workflow_applications(html)
    assert [item["application_no"] for item in applications] == ["", "", "9003"]


@pytest.mark.parametrize(
    "neutral_error_field",
    [
        {"code": 0},
        {"code": 200, "message": "OK"},
        {"message": "No errors"},
        [0],
        ["No errors"],
        [{"code": 0, "message": "success"}],
    ],
)
def test_issue16_neutral_structured_error_fields_do_not_fail_success(
    neutral_error_field: Any,
    isolated_env: Path,
) -> None:
    assert _booking_error_field_present(neutral_error_field) is True
    assert _booking_error_field_has_real_error(neutral_error_field) is False
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    mock.workflow_post_json = {
        "success": True,
        "errorInfo": neutral_error_field,
    }
    client = _client(mock)

    booked = _book(client)

    assert booked["submitted"] is True


@pytest.mark.parametrize(
    "real_error_field",
    [
        {"code": 400},
        {"message": "Room unavailable"},
        [{"errorMessage": "Time slot conflict"}],
        {"status": "conflict"},
        {"ok": "maybe"},
        {"result": "pending"},
    ],
)
def test_issue16_non_neutral_structured_error_fields_still_reject(
    real_error_field: Any,
    isolated_env: Path,
) -> None:
    assert _booking_error_field_present(real_error_field) is True
    assert _booking_error_field_has_real_error(real_error_field) is True
    RoomMockServer = _room_test_module().RoomMockServer
    mock = RoomMockServer()
    mock.workflow_post_json = {
        "success": True,
        "errorDetails": real_error_field,
    }
    client = _client(mock)

    with pytest.raises(AppError) as err:
        _book(client)

    assert err.value.code == "urp_booking_failed"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize("recorded", [False, True])
@pytest.mark.parametrize("receipt", ["redirect", "neutral", "blank"])
def test_booking_checks_incomplete_receipts(recorded: bool, receipt: str) -> None:
    mock = _room_test_module().RoomMockServer()
    mock.record_successful_booking = recorded

    def respond(request: httpx.Request) -> httpx.Response:
        normal = mock.handler(request)
        if request.method == "POST" and request.url.path.endswith("/workflow/new"):
            if receipt == "neutral":
                return httpx.Response(200, json={"errors": [{"errorCode": "0"}]})
            headers = {"Location": "  "} if receipt == "blank" else {}
            return httpx.Response(302, headers=headers)
        return normal

    client = _client(mock, handler=respond)
    with pytest.raises(AppError) as caught:
        _book(client)
    assert caught.value.code == "booking_result_unknown"
    assert ("較高申請編號" in caught.value.message) is recorded
    assert len(mock.booking_forms) == 1


def test_booking_keeps_result_when_local_refresh_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    mock = _room_test_module().RoomMockServer()
    mock.workflow_post_json = {"success": True}

    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise OSError

    monkeypatch.setattr("cityu_tronclass_mcp.urp_base.persist_cookie_jar_updates", unavailable)
    assert _book(_client(mock))["submitted"]
    assert len(mock.booking_forms) == 1
