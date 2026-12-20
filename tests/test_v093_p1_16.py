"""Regression tests for Issue #13 P1-16 tuition bill parsing and error-page validation."""

from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_records import parse_tuition_bills_html
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


class _AppTc:
    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        if "繳費專區" in keywords:
            return "https://urp.cityu.edu.mo/PaymentUpload.aspx"
        return None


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
        tronclass=_AppTc(),  # type: ignore[arg-type]
    )


def test_p1_16_parse_tuition_reuses_dynamic_selects_and_enabled_option_fallback() -> None:
    html = """
    <html><body>
      <select id="ctl00_ContentPlaceHolder1_ddlYear_ddlYears"
              name="ctl00$ContentPlaceHolder1$ddlYear$ddlYears">
        <option value="" disabled="disabled">請選擇</option>
        <option value="2026">2026-2027</option>
        <option value="2027" selected="selected">2027-2028</option>
      </select>
      <select name="MainContent$ddlSeme">
        <option value="10" disabled="disabled">請選擇</option>
        <option value="20">第二學期</option>
      </select>
      <table id="ctl00_ContentPlaceHolder1_gvwBillItemList">
        <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td></tr>
      </table>
      <table id="ctl00_ContentPlaceHolder1_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
        <tr><td>2026-08-10</td><td>receipt.pdf</td></tr>
      </table>
    </body></html>
    """
    parsed = parse_tuition_bills_html(html)
    assert parsed["academic_year"] == "2027"
    assert parsed["semester_code"] == "20"
    assert parsed["semester_label"] == "第二學期"
    assert parsed["bill_count"] == 1
    assert parsed["bills"][0]["status"] == "待繳"
    assert parsed["uploaded_receipt_count"] == 1
    assert parsed["uploaded_receipts"][0]["filename"] == "receipt.pdf"

    # No option is explicitly selected: use the first non-disabled option and its text value.
    fallback = parse_tuition_bills_html(
        """
        <html><body>
          <select id="x_ddlYear_ddlYears">
            <option value="" disabled>請選擇</option>
            <option>2026</option>
          </select>
          <select id="x_ddlSeme">
            <option disabled>請選擇</option>
            <option>第一學期</option>
          </select>
        </body></html>
        """
    )
    assert fallback["academic_year"] == "2026"
    assert fallback["semester_code"] == "第一學期"
    assert fallback["semester_label"] == "第一學期"
    assert fallback["bill_count"] == 0

    # Existing parser unit-test contract: empty fragments still parse to zero counts.
    empty = parse_tuition_bills_html("<html><body></body></html>")
    assert empty["bill_count"] == 0
    assert empty["uploaded_receipt_count"] == 0


@pytest.mark.parametrize(
    "error_html",
    [
        """
        <html><body><form id="form1">
          <input type="hidden" name="__VIEWSTATE" value="stale" />
          <h1>Server Error in '/' Application.</h1>
          <p>Validation of viewstate MAC failed.</p>
        </form></body></html>
        """,
        """
        <html><body>
          <select id="ddlLanguage"><option value="zh-TW">繁體中文</option></select>
          <h1>系統維護中</h1><p>請稍後再試。</p>
        </body></html>
        """,
        """
        <html><body>
          <table><tr><td>系統錯誤</td><td>請稍後再試</td></tr></table>
        </body></html>
        """,
    ],
)
def test_p1_16_get_tuition_bills_rejects_200_error_page_on_post(error_html: str) -> None:
    valid_selects = """
    <html><body><form>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme">
        <option value="10" selected>第一學期</option>
      </select>
    </form></body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=valid_selects)
        return httpx.Response(200, text=error_html)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_AppTc(),  # type: ignore[arg-type]
    )
    with pytest.raises(AppError) as err:
        client.get_tuition_bills()
    assert err.value.code == "urp_parse_error"
    assert "無法確認帳單" in err.value.message
    assert "請勿將此結果視為無欠費" in err.value.hint


def test_p1_16_get_tuition_bills_rejects_200_error_page_on_get() -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.method)
        return httpx.Response(
            200,
            text=(
                '<html><body><form><input type="hidden" name="__VIEWSTATE" value="bad" />'
                "<h1>系統錯誤</h1><p>Validation of viewstate MAC failed.</p></form></body></html>"
            ),
        )

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_AppTc(),  # type: ignore[arg-type]
    )
    with pytest.raises(AppError) as err:
        client.get_tuition_bills()
    assert err.value.code == "urp_parse_error"
    assert requests == ["GET"]


def test_p1_16_get_tuition_bills_accepts_valid_empty_page_and_implicit_selection() -> None:
    posted: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                text=(
                    "<html><body><form>"
                    '<select id="ctl00_ddlYear_ddlYears" name="ctl00$ddlYear$ddlYears">'
                    '<option value="2026" selected>2026</option>'
                    '<option value="2027">2027</option></select>'
                    '<select id="ctl00_ddlSeme" name="ctl00$ddlSeme">'
                    '<option value="10" selected>第一學期</option>'
                    '<option value="20">第二學期</option></select>'
                    "</form></body></html>"
                ),
            )
        posted.append(parse_qs(request.content.decode()))
        # Prefix changed and no option carries an explicit selected attribute.
        return httpx.Response(
            200,
            text=(
                "<html><body>"
                '<select id="ctl00_ddlYear_ddlYears" name="ctl00$ddlYear$ddlYears">'
                '<option value="" disabled>請選擇</option>'
                '<option value="2026">2026</option></select>'
                '<select id="ctl00_ddlSeme" name="ctl00$ddlSeme">'
                '<option value="" disabled>請選擇</option>'
                '<option value="20">第二學期</option></select>'
                '<table id="ctl00_gvwBillItemList">'
                "<tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>"
                "<th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>"
                "<tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td></tr>"
                "</table>"
                '<table id="ctl00_gvwFileList">'
                "<tr><th>上傳日期</th><th>檔案</th></tr></table>"
                "</body></html>"
            ),
        )

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_AppTc(),  # type: ignore[arg-type]
    )
    result = client.get_tuition_bills(academic_year="2026", semester="2")
    assert result["ok"] is True
    assert result["academic_year"] == "2026"
    assert result["semester_code"] == "20"
    assert result["semester_label"] == "第二學期"
    assert result["bill_count"] == 1
    assert result["uploaded_receipt_count"] == 0
    assert posted[0]["ctl00$ddlYear$ddlYears"] == ["2026"]
    assert posted[0]["ctl00$ddlSeme"] == ["20"]


def test_p1_16_get_tuition_bills_accepts_structurally_valid_empty_bill_page() -> None:
    empty_page = """
    <html><body>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears">
        <option value="2026">2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme">
        <option value="10">第一學期</option>
      </select>
      <table id="ContentPlaceHolder1_gvwBillItemList">
        <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
      </table>
      <table id="ContentPlaceHolder1_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
      </table>
    </body></html>
    """
    result = _client_for_html(empty_page).get_tuition_bills()
    assert result["ok"] is True
    assert result["bill_count"] == 0
    assert result["uploaded_receipt_count"] == 0
    assert result["academic_year"] == "2026"
    assert result["semester_code"] == "10"

    # A response with a bill table but no dropdowns is still a valid structure.
    table_only = """
    <html><body>
      <table id="ContentPlaceHolder1_gvwBillItemList">
        <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>已繳清</td></tr>
      </table>
    </body></html>
    """
    table_result = _client_for_html(table_only).get_tuition_bills()
    assert table_result["ok"] is True
    assert table_result["bill_count"] == 1
    assert table_result["bills"][0]["status"] == "已繳清"
