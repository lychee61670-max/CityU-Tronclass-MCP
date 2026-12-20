"""Regression tests for Issue #13 P1-15 workflow listing validation."""

from __future__ import annotations

import json

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.urp_workflows import (
    looks_like_workflow_list_page,
    looks_like_workflow_template_list_page,
)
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


def _client_for_html(html: str) -> UrpServicesClient:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )


def test_p1_15_workflow_page_validator_rejects_non_list_pages() -> None:
    maintenance = "<html><body><h1>系統維護中</h1><p>請稍後再試。</p></body></html>"
    assert looks_like_workflow_list_page(maintenance) is False

    error_table = (
        "<html><body><table><tr><td>系統錯誤</td><td>請稍後再試</td></tr>"
        "</table></body></html>"
    )
    assert looks_like_workflow_list_page(error_table) is False

    hidden_only = (
        '<html><body><div hidden><table><tr><th>標題</th></tr>'
        '<tr><td><a href="/urp/ican/workflow/9001/history-task">查看</a></td></tr>'
        "</table></div></body></html>"
    )
    assert looks_like_workflow_list_page(hidden_only) is False

    script_only = (
        '<html><script>const x="/urp/ican/workflow/9001/history-task";</script>'
        "<body>temporary error</body></html>"
    )
    assert looks_like_workflow_list_page(script_only) is False


@pytest.mark.parametrize(
    "html",
    [
        "<html><body><h1>系統維護中</h1><p>請稍後再試。</p></body></html>",
        (
            "<html><body><table><tr><td>系統錯誤</td><td>請稍後再試</td></tr>"
            "</table></body></html>"
        ),
        (
            '<html><body><div hidden><table><tr><th>標題</th></tr>'
            '<tr><td><a href="/urp/ican/workflow/9001/history-task">查看</a></td></tr>'
            "</table></div></body></html>"
        ),
        (
            '<html><script>const x="/urp/ican/workflow/9001/history-task";</script>'
            "<body>error</body></html>"
        ),
    ],
)
def test_p1_15_list_my_applications_rejects_200_maintenance_or_error(html: str) -> None:
    client = _client_for_html(html)
    with pytest.raises(AppError) as err:
        client.list_my_service_applications()
    assert err.value.code == "urp_parse_error"
    assert "無法確認申請紀錄" in err.value.message
    assert "重複提交" in err.value.hint
    assert "URP" in err.value.hint


def test_p1_15_list_my_applications_accepts_valid_empty_and_populated_pages() -> None:
    empty_html = """
    <html><body><table>
      <thead><tr>
        <th>標題</th><th>表單名稱</th><th>遞交人</th>
        <th>所屬部門</th><th>狀態</th><th>提交時間</th>
      </tr></thead>
      <tbody><tr><td colspan="6">暫無申請紀錄</td></tr></tbody>
    </table></body></html>
    """
    empty = _client_for_html(empty_html).list_my_service_applications()
    assert empty["ok"] is True
    assert empty["count"] == 0
    assert empty["applications"] == []

    populated_html = """
    <html><body><table>
      <tr><th>標題</th><th>表單名稱</th><th>遞交人</th>
      <th>所屬部門</th><th>狀態</th><th>提交時間</th></tr>
      <tr>
        <td><a href="/urp/ican/workflow/9001/history-task">
          9001 - 測試同學/S00000001 - 圖書館研討室借用
        </a></td>
        <td>圖書館研討室借用</td><td>測試同學</td><td>圖書館</td>
        <td>審批中</td><td>2026-12-20 10:00</td>
      </tr>
    </table></body></html>
    """
    populated = _client_for_html(populated_html).list_my_service_applications()
    assert populated["ok"] is True
    assert populated["count"] == 1
    assert populated["applications"][0]["application_no"] == "9001"
    assert populated["applications"][0]["detail_path"] == "/urp/ican/workflow/9001/history-task"
    dumped = json.dumps(populated, ensure_ascii=False)
    assert "測試同學" not in dumped
    assert "S00000001" not in dumped


def test_p1_15_list_my_applications_rejects_unparseable_history_rows() -> None:
    html = """
    <html><body><table>
      <tr><th>標題</th><th>狀態</th></tr>
      <tr>
        <td><a href="/urp/ican/workflow/9001/history-task">查看</a></td>
        <td>審批中</td>
      </tr>
    </table></body></html>
    """
    with pytest.raises(AppError) as err:
        _client_for_html(html).list_my_service_applications()
    assert err.value.code == "urp_parse_error"
    assert "未能解析申請紀錄結構" in err.value.message
    assert "重複提交" in err.value.hint


def test_p1_15_service_templates_rejects_error_pages_and_keeps_compatibility() -> None:
    maintenance = "<html><body><h1>系統維護中</h1><p>請稍後重試。</p></body></html>"
    assert looks_like_workflow_template_list_page(maintenance) is False
    with pytest.raises(AppError) as maintenance_err:
        _client_for_html(maintenance).list_service_application_templates()
    assert maintenance_err.value.code == "urp_parse_error"
    assert "無法確認可用表單" in maintenance_err.value.message

    error_table = (
        "<html><body><table><tr><td>系統維護中，暫停申請</td></tr></table></body></html>"
    )
    assert looks_like_workflow_template_list_page(error_table) is False
    with pytest.raises(AppError) as table_err:
        _client_for_html(error_table).list_service_application_templates()
    assert table_err.value.code == "urp_parse_error"

    empty_page = """
    <html><body><table>
      <tr><th>表單名稱</th><th>描述</th><th>操作</th></tr>
      <tr><td colspan="3">暫無可申請表單</td></tr>
    </table></body></html>
    """
    assert looks_like_workflow_template_list_page(empty_page) is True
    empty = _client_for_html(empty_page).list_service_application_templates()
    assert empty["ok"] is True
    assert empty["count"] == 0
    assert empty["templates"] == []

    # Existing unit-test contract: a template fragment may omit the outer <table>.
    fragment = """
    <td data-title="名稱"><span class="form-template-name">學生活動空間租借</span></td>
    <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></td>
    <td data-title="描述"><div>租用學生活動空間</div></td></tr>
    """
    assert looks_like_workflow_template_list_page(fragment) is True
    nonempty = _client_for_html(fragment).list_service_application_templates()
    assert nonempty["ok"] is True
    assert nonempty["count"] == 1
    assert nonempty["templates"][0]["template_id"] == "3859"
