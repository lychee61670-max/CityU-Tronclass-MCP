"""Regression tests for v0.9.2 P1-16 tuition bill parsing and error-page validation."""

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


def _client(handler: object) -> UrpServicesClient:
    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
        tronclass=_AppTc(),  # type: ignore[arg-type]
    )


def _static_client(html: str) -> UrpServicesClient:
    return _client(lambda _request: httpx.Response(200, text=html))


BILL_HEADER = (
    "<tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>"
    "<th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>"
)
FILE_HEADER = "<tr><th>上傳日期</th><th>檔案</th></tr>"


def test_p116_parse_uses_dynamic_selects_and_non_disabled_option_fallback() -> None:
    html = """
    <html><body>
      <select id="ctl00_MainContent_ddlYear_ddlYears" name="ctl00$MainContent$ddlYear$ddlYears">
        <option value="" disabled="disabled">請選擇</option>
        <optgroup label="舊學年" disabled="disabled">
          <option value="2024" selected="selected">2024</option>
        </optgroup>
        <option value="2025">2025</option>
        <option value="2026" selected="selected">2026</option>
      </select>
      <select name="MainContent$ddlSeme">
        <option value="" disabled="disabled">請選擇</option>
        <optgroup label="停開" disabled="disabled">
          <option value="30" selected="selected">第三學期</option>
        </optgroup>
        <option value="10">第一學期</option>
        <option value="20">第二學期</option>
      </select>
      <table id="MainContent_gvwBillItemList">
        """ + BILL_HEADER + """
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td></tr>
      </table>
      <table id="MainContent_gvwFileList">
        """ + FILE_HEADER + """
        <tr><td>2026-08-10</td><td>receipt.pdf</td></tr>
      </table>
    </body></html>
    """
    parsed = parse_tuition_bills_html(html)
    assert parsed["academic_year"] == "2026"
    assert parsed["semester_code"] == "10"
    assert parsed["semester_label"] == "第一學期"
    assert parsed["bill_count"] == 1
    assert parsed["bills"][0]["status"] == "待繳"
    assert parsed["uploaded_receipt_count"] == 1
    assert parsed["uploaded_receipts"][0]["filename"] == "receipt.pdf"

    # No explicit selected attribute: use the first visible non-disabled option and text value.
    fallback = parse_tuition_bills_html(
        """
        <html><body>
          <select id="x_ddlYear_ddlYears">
            <option disabled>請選擇</option>
            <optgroup label="舊" disabled><option>2024</option></optgroup>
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

    # Existing parser unit-test contract: bare fragments still parse to zero counts.
    empty = parse_tuition_bills_html("<html><body></body></html>")
    assert empty["bill_count"] == 0
    assert empty["uploaded_receipt_count"] == 0


def test_p116_parse_ignores_hidden_stale_rows_and_nested_table_cells() -> None:
    html = """
    <html><body>
      <table id="ContentPlaceHolder1_gvwBillItemList">
        <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
        <tr>
          <td>學費<table><tr><td>明細</td><td>1</td><td>2</td><td>3</td><td>4</td><td>5</td></tr></table></td>
          <td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td>
        </tr>
        <tr style="display:none">
          <td>隱藏舊帳單</td><td>1</td><td>0</td><td>0</td><td>1</td><td>已繳清</td>
        </tr>
        <tr hidden>
          <td>隱藏舊帳單2</td><td>2</td><td>0</td><td>0</td><td>2</td><td>已繳清</td>
        </tr>
      </table>
      <table id="ContentPlaceHolder1_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
        <tr><td>2026-08-10</td><td>B24090107630_receipt.pdf</td></tr>
        <tr style="visibility: hidden"><td>2025-01-01</td><td>stale.pdf</td></tr>
      </table>
    </body></html>
    """
    parsed = parse_tuition_bills_html(html)
    assert parsed["bill_count"] == 1
    assert parsed["bills"] == [
        {
            "item_name": "學費",
            "amount": "50000",
            "reduction": "0",
            "adjustment": "0",
            "payable": "50000",
            "status": "待繳",
        }
    ]
    assert parsed["uploaded_receipt_count"] == 1
    assert parsed["uploaded_receipts"][0]["uploaded_date"] == "2026-08-10"
    assert parsed["uploaded_receipts"][0]["filename"] == "<redacted>_receipt.pdf"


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
        """
        <html><body><h1>系統維護中</h1>
          <div hidden>
            <select id="ContentPlaceHolder1_ddlYear_ddlYears"><option value="2026">2026</option></select>
            <table id="ContentPlaceHolder1_gvwBillItemList">""" + BILL_HEADER + """</table>
          </div>
        </body></html>
        """,
        """
        <html><body><h1>系統維護中</h1>
          <div style="display: none">
            <select id="ContentPlaceHolder1_ddlSeme"><option value="10">第一學期</option></select>
          </div>
        </body></html>
        """,
        """
        <html><body><h1>系統維護中</h1>
          <template><table id="ContentPlaceHolder1_gvwFileList">""" + FILE_HEADER + """</table></template>
        </body></html>
        """,
    ],
)
def test_p116_get_rejects_200_error_and_hidden_markup_pages(error_html: str) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.method)
        return httpx.Response(200, text=error_html)

    with pytest.raises(AppError) as err:
        _client(handler).get_tuition_bills()
    assert err.value.code == "urp_parse_error"
    assert "無法確認帳單" in err.value.message
    assert "請勿將此結果視為無欠費" in err.value.hint
    assert requests == ["GET"]


@pytest.mark.parametrize(
    "error_html",
    [
        """
        <html><body><form>
          <input type="hidden" name="__VIEWSTATE" value="bad" />
          <h1>系統錯誤</h1><p>Validation of viewstate MAC failed.</p>
        </form></body></html>
        """,
        """
        <html><body><h1>系統維護中</h1>
          <div hidden><select id="ContentPlaceHolder1_ddlSeme">
            <option value="10" selected>第一學期</option></select></div>
        </body></html>
        """,
    ],
)
def test_p116_get_rejects_200_error_page_on_post(error_html: str) -> None:
    valid_get = """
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
            return httpx.Response(200, text=valid_get)
        return httpx.Response(200, text=error_html)

    with pytest.raises(AppError) as err:
        _client(handler).get_tuition_bills()
    assert err.value.code == "urp_parse_error"
    assert "無法確認帳單" in err.value.message


def test_p116_get_accepts_valid_empty_and_table_only_pages() -> None:
    empty_page = """
    <html><body>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears"><option value="2026">2026</option></select>
      <select id="ContentPlaceHolder1_ddlSeme"><option value="10">第一學期</option></select>
      <table id="ContentPlaceHolder1_gvwBillItemList">""" + BILL_HEADER + """</table>
      <table id="ContentPlaceHolder1_gvwFileList">""" + FILE_HEADER + """</table>
    </body></html>
    """
    result = _static_client(empty_page).get_tuition_bills()
    assert result["ok"] is True
    assert result["bill_count"] == 0
    assert result["uploaded_receipt_count"] == 0
    assert result["academic_year"] == "2026"
    assert result["semester_code"] == "10"

    # Selects-only page (no grid tables rendered for an empty account) remains valid.
    selects_only = """
    <html><body>
      <select id="ctl00_ddlYear_ddlYears"><option value="2026">2026</option></select>
      <select id="ctl00_ddlSeme"><option value="10">第一學期</option></select>
    </body></html>
    """
    only = _static_client(selects_only).get_tuition_bills()
    assert only["ok"] is True
    assert only["bill_count"] == 0

    table_only = """
    <html><body>
      <table id="ctl00_gvwBillItemList">""" + BILL_HEADER + """
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>已繳清</td></tr>
      </table>
    </body></html>
    """
    table_result = _static_client(table_only).get_tuition_bills()
    assert table_result["ok"] is True
    assert table_result["bill_count"] == 1
    assert table_result["bills"][0]["status"] == "已繳清"


def test_p116_get_target_matching_skips_disabled_options_and_optgroups() -> None:
    posted: list[dict[str, list[str]]] = []
    get_html = """
    <html><body><form>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears" name="Main$Year">
        <option value="2026" selected>2026</option>
        <option value="2027" disabled="disabled">2027</option>
        <optgroup label="舊" disabled="disabled"><option value="2024">2024</option></optgroup>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme" name="Main$Seme">
        <option value="10" selected>第一學期</option>
        <option value="20" disabled="disabled">第二學期</option>
      </select>
    </form></body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posted.append(parse_qs(request.content.decode()))
        return httpx.Response(200, text=get_html)

    client = _client(handler)
    for kwargs in (
        {"academic_year": "2027"},
        {"academic_year": "2024"},
        {"semester": "2"},
    ):
        with pytest.raises(AppError) as err:
            client.get_tuition_bills(**kwargs)
        assert err.value.code == "semester_not_available"
    assert posted == []


def test_p116_get_posts_dynamic_query_button_and_visible_selections() -> None:
    posted: list[dict[str, list[str]]] = []
    get_html = """
    <html><body><form>
      <input type="hidden" name="__VIEWSTATE" value="vs1" />
      <select id="ctl00_MainContent_ddlYear_ddlYears" name="ctl00$MainContent$ddlYear$ddlYears">
        <option value="2026" selected>2026</option>
        <option value="2027">2027</option>
      </select>
      <select id="ctl00_MainContent_ddlSeme" name="ctl00$MainContent$ddlSeme">
        <option value="10" selected>第一學期</option>
        <option value="20">第二學期</option>
      </select>
      <div hidden>
        <select id="stale_ddlSeme" name="ctl00$MainContent$ddlSeme">
          <option value="30" selected>第三學期</option>
        </select>
      </div>
      <input type="submit" name="ctl00$MainContent$btnQry" value="查詢" />
    </form></body></html>
    """
    post_html = """
    <html><body>
      <select id="ctl00_MainContent_ddlYear_ddlYears" name="ctl00$MainContent$ddlYear$ddlYears">
        <option value="2027" selected>2027</option>
      </select>
      <select id="ctl00_MainContent_ddlSeme" name="ctl00$MainContent$ddlSeme">
        <option value="20" selected>第二學期</option>
      </select>
      <table id="ctl00_MainContent_gvwBillItemList">""" + BILL_HEADER + """
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td></tr>
      </table>
      <table id="ctl00_MainContent_gvwFileList">""" + FILE_HEADER + """</table>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=get_html)
        posted.append(parse_qs(request.content.decode(), keep_blank_values=True))
        return httpx.Response(200, text=post_html)

    result = _client(handler).get_tuition_bills(academic_year="2027", semester="2")
    assert result["ok"] is True
    assert result["academic_year"] == "2027"
    assert result["semester_code"] == "20"
    assert result["bill_count"] == 1
    assert posted[0]["__VIEWSTATE"] == ["vs1"]
    assert posted[0]["ctl00$MainContent$ddlYear$ddlYears"] == ["2027"]
    assert posted[0]["ctl00$MainContent$ddlSeme"] == ["20"]
    assert posted[0]["ctl00$MainContent$btnQry"] == ["查詢"]
    assert "ctl00$ContentPlaceHolder1$btnQry" not in posted[0]

    # Without an explicit target, the visible selected options must win over hidden stale selects.
    posted.clear()
    default_result = _client(handler).get_tuition_bills()
    assert default_result["ok"] is True
    assert posted[0]["ctl00$MainContent$ddlYear$ddlYears"] == ["2026"]
    assert posted[0]["ctl00$MainContent$ddlSeme"] == ["10"]


def test_p116_get_uses_dynamic_linkbutton_postback_and_keeps_default_button_fallback() -> None:
    posted: list[dict[str, list[str]]] = []
    get_html = """
    <html><body><form>
      <input type="hidden" name="__VIEWSTATE" value="vs1" />
      <select id="Main_ddlYear_ddlYears" name="Main$ddlYear$ddlYears">
        <option value="2026" selected>2026</option>
      </select>
      <select id="Main_ddlSeme" name="Main$ddlSeme">
        <option value="10" selected>第一學期</option>
      </select>
      <a href="javascript:__doPostBack('ctl00$MainContent$btnQry','')">查詢</a>
    </form></body></html>
    """
    post_html = """
    <html><body>
      <select id="Main_ddlYear_ddlYears"><option value="2026" selected>2026</option></select>
      <select id="Main_ddlSeme"><option value="10" selected>第一學期</option></select>
      <table id="Main_gvwBillItemList">""" + BILL_HEADER + """</table>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=get_html)
        posted.append(parse_qs(request.content.decode(), keep_blank_values=True))
        return httpx.Response(200, text=post_html)

    result = _client(handler).get_tuition_bills()
    assert result["ok"] is True
    assert posted[0]["__EVENTTARGET"] == ["ctl00$MainContent$btnQry"]
    assert posted[0]["__EVENTARGUMENT"] == [""]
    assert "ctl00$ContentPlaceHolder1$btnQry" not in posted[0]

    posted.clear()
    plain_get = """
    <html><body><form>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears" name="Main$Year">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme" name="Main$Seme">
        <option value="10" selected>第一學期</option>
      </select>
    </form></body></html>
    """

    def plain_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, text=plain_get)
        posted.append(parse_qs(request.content.decode()))
        return httpx.Response(200, text=post_html)

    # Existing contract: pages without a discoverable query button still post the fallback name.
    assert _client(plain_handler).get_tuition_bills()["ok"] is True
    assert posted[0]["ctl00$ContentPlaceHolder1$btnQry"] == ["查詢"]
