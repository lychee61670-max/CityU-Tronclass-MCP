"""Regression tests for Issue #14 BUG-26 and BUG-30."""

from __future__ import annotations

from urllib.parse import quote

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.download_links import _safe_content_disposition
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


@pytest.mark.parametrize(
    "html",
    [
        "<table><tr><td>系統維護中，暫停申請</td></tr></table>",
        "<table><tr><th>申請</th></tr></table>",
        "<table><tr><th>Platform Status</th><th>Action</th></tr></table>",
        "<table><tr><td>Platform</td><td>系統維護</td></tr></table>",
        "<table><tr><th>Information</th><th>Status</th></tr></table>",
        "<table><tr><th>標題</th><th>狀態</th></tr></table>",
    ],
)
def test_bug26_workflow_list_rejects_single_cell_and_substring_form_pages(html: str) -> None:
    assert looks_like_workflow_list_page(html) is False


@pytest.mark.parametrize(
    "html",
    [
        (
            "<table><tr><th>標題</th><th>表單名稱</th><th>遞交人</th>"
            "<th>所屬部門</th><th>狀態</th><th>提交時間</th></tr></table>"
        ),
        "<table><tr><th>表單名稱</th><th>狀態</th></tr></table>",
        "<table><tr><th>標題</th><th>申請</th></tr></table>",
        "<table><tr><th>Workflow</th><th>Status</th></tr></table>",
        "<table><tr><th>Forms</th><th>Status</th></tr></table>",
        "<table><tr><td>標題</td><td>提交時間</td></tr></table>",
    ],
)
def test_bug26_workflow_list_accepts_strong_or_double_weak_headers(html: str) -> None:
    assert looks_like_workflow_list_page(html) is True


def test_bug26_template_list_also_requires_at_least_two_header_cells() -> None:
    assert looks_like_workflow_template_list_page("<table><tr><th>表單</th></tr></table>") is False


@pytest.mark.parametrize(
    "html",
    [
        "<table><tr><td>系統維護中，暫停申請</td></tr></table>",
        "<table><tr><th>Platform Status</th><th>Action</th></tr></table>",
    ],
)
def test_bug26_list_my_applications_rejects_maintenance_with_application_or_platform(
    html: str,
) -> None:
    with pytest.raises(AppError) as err:
        _client_for_html(html).list_my_service_applications()
    assert err.value.code == "urp_parse_error"
    assert "無法確認申請紀錄" in err.value.message


def test_bug26_get_template_validates_maintenance_page_instead_of_not_found() -> None:
    maintenance = (
        "<html><body><table><tr><td>系統維護中，暫停申請</td></tr>"
        "<tr><td>Platform Status</td></tr></table></body></html>"
    )
    with pytest.raises(AppError) as err:
        _client_for_html(maintenance).get_service_application_template(3859)
    assert err.value.code == "urp_parse_error"
    assert "無法確認可用表單" in err.value.message
    assert "URP" in err.value.hint


def test_bug26_get_template_keeps_not_found_for_valid_empty_template_list() -> None:
    empty_page = """
    <html><body><table>
      <tr><th>表單名稱</th><th>描述</th><th>操作</th></tr>
      <tr><td colspan="3">暫無可申請表單</td></tr>
    </table></body></html>
    """
    with pytest.raises(AppError) as err:
        _client_for_html(empty_page).get_service_application_template(3859)
    assert err.value.code == "urp_app_not_found"


@pytest.mark.parametrize(
    ("filename", "fallback"),
    [
        ("課程大綱.pdf", "download.pdf"),
        ("課程大綱.pptx", "download.pptx"),
        ("講義", "download"),
        ("Report 2026.PDF", "Report_2026.PDF"),
        ("Week 3 講義.pdf", "Week_3.pdf"),
    ],
)
def test_bug30_safe_content_disposition_preserves_extension(
    filename: str,
    fallback: str,
) -> None:
    disposition = _safe_content_disposition(filename)
    assert disposition == (
        f'attachment; filename="{fallback}"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )


def test_bug30_safe_content_disposition_still_blocks_header_injection() -> None:
    disposition = _safe_content_disposition('課程大綱.pdf"\r\nX-Evil: 1')
    assert "\r" not in disposition
    assert "\n" not in disposition
    assert disposition.count('filename="') == 1
