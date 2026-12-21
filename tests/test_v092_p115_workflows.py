"""Regression tests for v0.9.2 audit P1-15 workflow list page validation."""

from __future__ import annotations

import json

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_services import UrpServicesClient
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


MAINTENANCE_HTML = "<html><body><h1>系統維護中</h1><p>請稍後再試。</p></body></html>"
ERROR_TABLE_HTML = "<html><body><table><tr><td>系統錯誤</td><td>請稍後再試</td></tr></table></body></html>"
HIDDEN_LINK_HTML = (
    "<html><body><h1>系統維護中</h1>"
    "<div hidden><table><tr><th>標題</th></tr>"
    '<tr><td><a href="/urp/ican/workflow/9001/history-task">查看</a></td></tr>'
    "</table></div></body></html>"
)


@pytest.mark.parametrize(
    "html",
    [
        MAINTENANCE_HTML,
        ERROR_TABLE_HTML,
        HIDDEN_LINK_HTML,
        '<html><script>const x="/urp/ican/workflow/9001/history-task";</script>'
        "<body>temporary error</body></html>",
    ],
)
def test_list_my_applications_rejects_200_maintenance_or_error_page(html: str) -> None:
    with pytest.raises(AppError) as err:
        _client_for_html(html).list_my_service_applications()

    assert err.value.code == "urp_parse_error"
    assert "無法確認申請紀錄" in err.value.message
    assert "重複提交" in err.value.hint


def test_list_my_applications_accepts_legal_empty_and_populated_pages() -> None:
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
    assert populated["applications"][0]["form_name"] == "圖書館研討室借用"
    assert populated["applications"][0]["status"] == "審批中"
    dumped = json.dumps(populated, ensure_ascii=False)
    assert "測試同學" not in dumped
    assert "S00000001" not in dumped


def test_list_my_applications_ignores_hidden_stale_application_rows() -> None:
    html = """
    <html><body>
      <table>
        <tr><th>標題</th><th>表單名稱</th><th>遞交人</th>
        <th>所屬部門</th><th>狀態</th></tr>
        <tr><td colspan="5">暫無申請紀錄</td></tr>
      </table>
      <div hidden>
        <table><tr>
          <td><a href="/urp/ican/workflow/9001/history-task">9001 - 隱藏</a></td>
          <td>圖書館研討室借用</td><td>測試同學</td><td>圖書館</td><td>完成</td>
        </tr></table>
      </div>
    </body></html>
    """
    result = _client_for_html(html).list_my_service_applications()
    assert result["ok"] is True
    assert result["count"] == 0
    assert result["applications"] == []


@pytest.mark.parametrize(
    "html",
    [
        MAINTENANCE_HTML,
        ERROR_TABLE_HTML,
        ("<html><body><table><tr><td>系統維護中，暫停申請</td></tr></table></body></html>"),
        (
            "<html><body><h1>系統維護中</h1>"
            '<div hidden><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></div>'
            "</body></html>"
        ),
    ],
)
def test_list_service_application_templates_rejects_200_maintenance_or_error_page(
    html: str,
) -> None:
    with pytest.raises(AppError) as err:
        _client_for_html(html).list_service_application_templates()

    assert err.value.code == "urp_parse_error"
    assert "無法確認可用表單" in err.value.message


def test_list_service_application_templates_accepts_legal_empty_and_fragment_pages() -> None:
    empty_page = """
    <html><body><table>
      <tr><th>表單名稱</th><th>描述</th><th>操作</th></tr>
      <tr><td colspan="3">暫無可申請表單</td></tr>
    </table></body></html>
    """
    empty = _client_for_html(empty_page).list_service_application_templates()
    assert empty["ok"] is True
    assert empty["count"] == 0
    assert empty["templates"] == []

    # Existing test contract: template list fragments may omit the outer <table>.
    fragment = """
    <td data-title="名稱"><span class="form-template-name">學生活動空間租借</span></td>
    <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></td>
    <td data-title="描述"><div>租用學生活動空間</div></td></tr>
    """
    nonempty = _client_for_html(fragment).list_service_application_templates()
    assert nonempty["ok"] is True
    assert nonempty["count"] == 1
    assert nonempty["templates"][0]["template_id"] == "3859"
    assert nonempty["templates"][0]["name"] == "學生活動空間租借"

    table_page = """
    <html><body><table>
      <tr><th>表單名稱</th><th>操作</th><th>描述</th></tr>
      <tr>
        <td><span class="form-template-name">成績證明申請</span></td>
        <td><a href="/urp/ican/workflow/new?templateId=4000">發起申請</a></td>
        <td>申請成績證明</td>
      </tr>
    </table></body></html>
    """
    listed = _client_for_html(table_page).list_service_application_templates()
    assert listed["ok"] is True
    assert listed["count"] == 1
    assert listed["templates"][0]["template_id"] == "4000"
    assert listed["templates"][0]["name"] == "成績證明申請"
    assert listed["templates"][0]["description"] == "申請成績證明"
