"""Offline replay of the URP thesis index, AJAX partial and keyword search.

All HTML and records are synthetic. No school session or network is used.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest

from cityu_tronclass_mcp.config import TRONCLASS_HOST, URP_HOST, resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.thesis_search import require_keyword_panel
from cityu_tronclass_mcp.urp_academic import parse_thesis_search_result_html
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

_BASE = "/thesisManagement/ThesBase"
_ORIGIN = f"https://{URP_HOST}"
_FIELDS = ("IsElectronicFullText", "IsTopicTitle", "IsStudent", "IsAdvisor", "IsKeyword", "IsAbstract")
THESIS_INDEX = f'<section id="panel-thesbase" data-request-url="{_BASE}/EasySearch"></section>'
THESIS_FORM = (
    f'<form action="{_BASE}/SearchResult" method="post">'
    '<input name="SearchKey" id="SearchKey" type="text" placeholder="請使用繁體字查詢" required>'
    '<input name="IsAnything" type="hidden" value="">'
    '<button id="btnSearch" type="submit">查詢</button>'
    + "".join(
        f'<input type="checkbox" name="{field}" value="true">'
        f'<input type="hidden" name="{field}" value="false">'
        for field in _FIELDS
    )
    + "</form>"
)
_TABLE = (
    '<table id="tblList"><tr><th>論文題目</th><th>作者</th><th>指導教授</th><th>年度</th></tr>'
    + "".join(
        f'<tr><td><a href="{_BASE}/TopicDetail/{i}">虛構研究 {i}</a></td>'
        "<td>Example</td><td>Demo</td><td>2026</td></tr>"
        for i in range(1, 4)
    )
    + "</table>"
)


def _client(*, index=THESIS_INDEX, form=THESIS_FORM, result=_TABLE, status=200, form_status=200):
    requests = []
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="synthetic", value="example", domain=host)
                for host in (TRONCLASS_HOST, URP_HOST)
            ],
            auth_method="browser_sso",
        )
    )

    def handle(request):
        requests.append(request)
        path = request.url.path
        if request.url.host == TRONCLASS_HOST:
            if path == "/user/index":
                return httpx.Response(200, text="loadApps(1, 2, 'DEMO')")
            if path == "/api/users/DEMO/permissions":
                app = {"name": "論文庫", "url": f"{_ORIGIN}{_BASE}?x2z=launch-example"}
                return httpx.Response(200, json={"groups": [{"apps": [app]}]})
        assert request.url.host == URP_HOST
        if path == _BASE:
            return httpx.Response(200, text=index)
        if path == f"{_BASE}/EasySearch":
            return httpx.Response(form_status, text=form)
        if path == f"{_BASE}/SearchResult":
            if status == "timeout":
                raise httpx.ReadTimeout("simulated timeout")
            return httpx.Response(status, text=result)
        raise AssertionError("Unrecognised route")

    return UrpServicesClient(vault, transport=httpx.MockTransport(handle), rpm=6000), requests


def test_exact_ui_path_uses_form_defaults_and_forwards_user_text_only_once():
    client, requests = _client()
    term = "繁體 & A+B = 100% / 試驗"
    answer = client.search_thesis_base(query=term, limit=1, offset=1)
    assert [(r.method, r.url.path) for r in requests] == [
        ("GET", "/user/index"),
        ("GET", "/api/users/DEMO/permissions"),
        ("GET", _BASE),
        ("GET", _BASE + "/EasySearch"),
        ("POST", _BASE + "/SearchResult"),
    ]
    ajax, post = requests[-2:]
    assert ajax.headers["X-Requested-With"] == "XMLHttpRequest"
    assert ajax.headers["Referer"] == post.headers["Referer"] == _ORIGIN + _BASE
    assert post.headers["Origin"] == _ORIGIN
    assert post.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert not ajax.url.query and not post.url.query
    assert b"launch-example" not in post.content and "launch-example" not in json.dumps(answer)
    assert parse_qs(post.content.decode("ascii"), strict_parsing=True) == {
        "SearchKey": [term],
        "IsAnything": ["true"],
        **{field: ["false"] for field in _FIELDS},
    }
    assert answer["query"] == term
    assert answer["search_scope"] == "urp_keyword_result_table"
    assert (answer["total_results"], answer["count"], answer["offset"]) == (3, 1, 1)
    assert answer["results"][0]["thesis_id"] == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://example.invalid" + _BASE,
        "https://example.invalid@" + URP_HOST + _BASE,
        "http://" + URP_HOST + _BASE,
        _ORIGIN + "/other",
    ],
)
def test_unexpected_launch_destination_is_not_a_search_panel(url):
    with pytest.raises(AppError) as exc:
        require_keyword_panel(THESIS_INDEX, url + "?x2z=private")
    assert exc.value.code == "thesis_search_form_changed"
    assert "private" not in json.dumps(exc.value.to_result())


@pytest.mark.parametrize(
    "index",
    [
        "",
        THESIS_INDEX * 2,
        THESIS_INDEX.replace("EasySearch", "Unknown"),
        THESIS_INDEX.replace(_BASE, "https://example.invalid" + _BASE),
        f"<template>{THESIS_INDEX}</template>",
        f'<div style="display: none">{THESIS_INDEX}</div>',
    ],
)
def test_unknown_index_does_not_open_form_or_submit(index):
    client, requests = _client(index=index)
    with pytest.raises(AppError) as exc:
        client.search_thesis_base(query="示例")
    assert exc.value.code == "thesis_search_form_changed"
    assert exc.value.details["submitted"] is False
    assert requests[-1].url.path == _BASE and all(request.method == "GET" for request in requests)


@pytest.mark.parametrize(
    "form",
    [
        "",
        THESIS_FORM * 2,
        THESIS_FORM.replace("post", "get"),
        THESIS_FORM.replace("SearchResult", "Unknown"),
        THESIS_FORM.replace("SearchResult", "SearchResult?test=1"),
        THESIS_FORM.replace(_BASE, "https://example.invalid" + _BASE),
        THESIS_FORM.replace("<form ", '<form enctype="text/plain" '),
        THESIS_FORM.replace("<form ", '<form onsubmit="unexpected()" '),
        THESIS_FORM.replace("<form ", '<form accept-charset="big5" '),
        THESIS_FORM.replace("<button ", '<button formaction="/unexpected" '),
        THESIS_FORM.replace("<button ", "<button disabled "),
        THESIS_FORM.replace("<button ", '<button style="display: none" '),
        THESIS_FORM.replace('id="SearchKey"', 'id="SearchKey" readonly'),
        THESIS_FORM.replace('id="SearchKey"', 'id="SearchKey" maxlength="1"'),
        THESIS_FORM.replace('id="SearchKey"', 'id="SearchKey" minlength="8"'),
        THESIS_FORM.replace('id="SearchKey"', 'id="SearchKey" pattern="[a-z]+"'),
        THESIS_FORM.replace('id="SearchKey"', 'id="SearchKey" data-val-length-max="1"'),
        THESIS_FORM.replace('id="SearchKey"', 'id="SearchKey" data-val-length-min="8"'),
        THESIS_FORM.replace('id="SearchKey"', 'id="SearchKey" data-val-regex-pattern="[a-z]+"'),
        f"<fieldset disabled>{THESIS_FORM}</fieldset>",
        f'<fieldset aria-disabled="true">{THESIS_FORM}</fieldset>',
        THESIS_FORM.replace("btnSearch", "btnOther"),
        THESIS_FORM.replace("IsAdvisor", "other"),
        THESIS_FORM.replace('type="checkbox"', 'type="checkbox" checked', 1),
        THESIS_FORM.replace('value="false"', 'value="true"', 1),
        THESIS_FORM.replace("</form>", '<input type="hidden" name="extra" value="private"></form>'),
        f'<base href="https://example.invalid/">{THESIS_FORM}',
        f"<div hidden>{THESIS_FORM}</div>",
    ],
)
def test_unrecognised_form_never_sends_keywords(form):
    client, requests = _client(form=form)
    with pytest.raises(AppError) as exc:
        client.search_thesis_base(query="示例")
    assert exc.value.code == "thesis_search_form_changed"
    assert "private" not in json.dumps(exc.value.to_result())
    assert requests[-1].url.path == _BASE + "/EasySearch"
    assert all(request.method == "GET" for request in requests)


@pytest.mark.parametrize("status", [302, 403, 404])
def test_failed_form_load_cannot_submit(status):
    client, requests = _client(form_status=status)
    with pytest.raises(AppError) as exc:
        client.search_thesis_base(query="示例")
    assert exc.value.code == ("urp_fetch_failed" if status == 404 else "needs_browser_sso")
    assert not any(request.method == "POST" for request in requests)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (200, "thesis_search_failed"),
        (302, "needs_browser_sso"),
        (401, "needs_browser_sso"),
        (429, "urp_fetch_failed"),
        (503, "urp_fetch_failed"),
        ("timeout", "network_error"),
    ],
)
def test_keyword_failure_is_not_retried_or_switched_to_category(status, code):
    client, requests = _client(result="對不起，網路問題", status=status)
    with pytest.raises(AppError) as exc:
        client.search_thesis_base(query="示例")
    assert exc.value.code == code
    assert [request.method for request in requests if request.url.path.endswith("/SearchResult")] == ["POST"]


_HEADER = _TABLE.split("</tr>", 1)[0] + "</tr>"


@pytest.mark.parametrize(
    "html",
    [
        '<div class="alert alert-danger">對不起，網路問題</div>' + _TABLE,
        _TABLE + '<div role="alert">系统错误</div>',
        _TABLE + "<p>Search failed. Please try again later.</p>",
        _TABLE + "<p>Network  \n <strong>error</strong></p>",
        _TABLE + '<p role="alert">網 <b>路</b> 問題，請重試</p>',
        '<p role="alert">網路問題</p><h2>檢索結果</h2>' + _TABLE,
        "<h2>檢索結果</h2><strong>系統錯誤</strong>" + _TABLE,
        "<h2>檢索結果：查詢失敗</h2>" + _TABLE,
        _TABLE.replace("<tr>", "<caption>查詢失敗</caption><tr>", 1),
        _HEADER + '<tr><td colspan="4">對不起，網路問題</td></tr></table>',
        _HEADER + '<tr><td colspan="4">查詢失敗</td></tr></table>',
    ],
)
def test_visible_source_error_wins_over_old_or_empty_table(html):
    with pytest.raises(AppError) as exc:
        parse_thesis_search_result_html(html)
    assert exc.value.code == "thesis_search_failed"


@pytest.mark.parametrize(
    "html",
    [
        _TABLE.rsplit("<tr>", 1)[0] + "<tr><td>截斷</td></tr></table>",
        _TABLE.rsplit("<td>2026", 1)[0],
        _TABLE.removesuffix("</table>"),
        "共 3 筆<table><tr><td>頁首</td></tr></table>" + _TABLE.rsplit("26</td>", 1)[0],
        _TABLE.removesuffix("</table>") + "<!-- </table> -->",
        _TABLE.removesuffix("</table>") + "<script>let example = '</table>';</script>",
        _TABLE.replace("虛構研究 1", ""),
        _TABLE.replace("虛構研究 1", " &#8203; "),
        _HEADER + '<tr><td colspan="4">內容格式已更新</td></tr></table>',
        _TABLE.replace("<td>Demo</td>", '<td colspan="2">Demo</td>', 1),
        _TABLE.replace("<td>Demo</td>", "<td>Demo</td><td>extra</td>", 1),
        _TABLE * 2,
    ],
)
def test_partial_or_ambiguous_table_cannot_be_a_successful_subset(html):
    with pytest.raises(AppError) as exc:
        parse_thesis_search_result_html(html)
    assert exc.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "href",
    [
        "/TopicDetail/1abc",
        "/TopicDetail/1/2",
        "/TopicDetail/0",
        "https://example.invalid/TopicDetail/1",
        "https://urp.cityu.edu.mo@other.invalid/TopicDetail/1",
        "/redirect?next=/TopicDetail/1",
        "javascript:open('/TopicDetail/1')",
    ],
)
def test_invalid_detail_target_is_not_reinterpreted_as_a_valid_id(href):
    html = _TABLE.replace(f"{_BASE}/TopicDetail/1", href)
    with pytest.raises(AppError) as exc:
        parse_thesis_search_result_html(html)
    assert exc.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "href",
    [
        "/TopicDetail/17",
        "TopicDetail/17",
        f"{_BASE}/TopicDetail/17?x2z=synthetic",
        f"{_ORIGIN}{_BASE}/TopicDetail/17#part",
    ],
)
def test_valid_local_detail_routes_preserve_only_the_identifier(href):
    parsed = parse_thesis_search_result_html(_TABLE.replace(f"{_BASE}/TopicDetail/1", href))
    assert parsed["results"][0]["thesis_id"] == 17
    assert "synthetic" not in json.dumps(parsed)


@pytest.mark.parametrize("notice", ["查無資料", "没有符合条件的记录", "No matching records found"])
def test_explicit_empty_placeholder_is_an_empty_table(notice):
    parsed = parse_thesis_search_result_html(_HEADER + f'<tr><td colspan="4">{notice}</td></tr></table>')
    assert parsed["total_results"] == 0 and parsed["results"] == []
    assert parsed["coverage"]["complete"] is True


def test_legacy_header_only_table_is_empty_but_does_not_prove_upstream_coverage():
    client, _ = _client(result=_HEADER + "</table>")
    result = client.search_thesis_base(query="示例")
    assert result["total_results"] == 0
    assert result["coverage"]["complete"] is None


@pytest.mark.parametrize(
    ("declaration", "expected"),
    [("共300筆", 300), ("共 1,234 条", 1234), ("Showing 1 to 3 of 350 entries", 350)],
)
def test_upstream_paging_survives_local_filter_and_never_triggers_auto_fetch(declaration, expected):
    html = f'{declaration}<a rel="next" href="?p=2&amp;x2z=synthetic">下一頁</a>' + _TABLE
    parsed = parse_thesis_search_result_html(html)
    assert parsed["coverage"]["complete"] is False
    assert parsed["coverage"]["reported_total"] == expected
    client, requests = _client(result=html)
    result = client.search_thesis_base(query="示例", local_keyword="研究 2")
    assert (result["total_results"], result["count"]) == (1, 1)
    assert result["local_search"]["next_offset"] is None
    coverage = result["coverage"]
    assert coverage["fetched_count"] == 3 and coverage["reported_total"] == expected
    assert coverage["complete"] is False and coverage["has_next_page"] is True
    assert "upstream_next_page" in coverage["issues"]
    assert "reported_total_mismatch" in coverage["issues"]
    assert "synthetic" not in json.dumps(result)
    assert sum(request.url.path.endswith("SearchResult") for request in requests) == 1


def test_real_title_text_and_hidden_banners_do_not_become_transport_errors_or_page_counts():
    html = (
        '<div style="display:none">對不起，網路問題，共 500 筆</div>'
        + '<script>let status = "Search failed";</script>'
        + _TABLE.replace("虛構研究 1", "網路問題與查詢失敗的研究，共300筆")
    )
    client, _ = _client(result=html)
    answer = client.search_thesis_base(query="示例")
    assert answer["total_results"] == 3
    assert answer["coverage"]["reported_total"] is None
    assert answer["coverage"]["complete"] is None


def test_category_count_mismatch_visible_without_local_filter():
    category = f'<a href="{_BASE}/SearchResult?searchId=DEMO&searchKey=Demo&searchType=Sdept">Demo [300]</a>'
    client, requests = _client(form=category)
    answer = client.search_thesis_base(faculty="Demo")
    assert answer["coverage"]["category_count"] == 300
    assert answer["coverage"]["fetched_count"] == 3
    assert answer["coverage"]["complete"] is False
    assert "category_count_mismatch" in answer["coverage"]["issues"]
    assert all(r.method == "GET" for r in requests)


@pytest.mark.parametrize(
    ("caption", "issue"),
    [
        ("共300筆", "reported_total_mismatch"),
        ('<a rel="next">第二頁</a>', "upstream_next_page"),
        ("第 1 頁，共 5 頁", "upstream_next_page"),
        ("Page 3 of 3", "upstream_previous_page"),
    ],
)
def test_page_declarations_in_caption_are_kept_separate_from_the_rows(caption, issue):
    table = _TABLE.replace("<tr>", f"<caption>{caption}</caption><tr>", 1)
    parsed = parse_thesis_search_result_html(table, include_coverage=True)
    assert parsed["coverage"]["complete"] is False
    assert issue in parsed["coverage"]["issues"]
    assert parsed["total_results"] == 3


@pytest.mark.parametrize(
    "heading",
    [
        "網路問題檢索結果",
        "網路問題 查詢結果",
        "網絡問題的检索结果",
        "系統錯誤的檢索結果",
        "「查詢失敗」搜尋結果",
        "<strong>Network error</strong> search results",
    ],
)
def test_search_topic_in_heading_is_not_a_reported_error(heading):
    html = (
        f"<h2>{heading}</h2>共 3 筆"
        '<div aria-disabled="true"><a rel="next">下一頁</a></div>'
        "<button disabled>下一頁</button>" + _TABLE
    )
    parsed = parse_thesis_search_result_html(html, include_coverage=True)
    assert parsed["coverage"]["complete"] is True
    assert parsed["coverage"]["issues"] == []


def test_conflicting_declared_totals_do_not_confirm_the_whole_table():
    parsed = parse_thesis_search_result_html("共3筆 " + _TABLE + "共300筆")
    assert parsed["coverage"]["reported_total"] is None
    assert parsed["coverage"]["complete"] is False
    assert "conflicting_reported_totals" in parsed["coverage"]["issues"]


def test_plain_title_is_preserved_without_fabricating_citation_id():
    html = _TABLE.replace(f'<a href="{_BASE}/TopicDetail/1">虛構研究 1</a>', "虛構研究 1")
    client, _ = _client(result=html)
    result = client.search_thesis_base(query="示例", citation_format="ris")
    assert result["results"][0]["thesis_id"] is None
    assert result["results"][0]["title"] == "虛構研究 1"
    assert result["citations"]["count"] == 2
    assert result["citations"]["skipped"][0]["fields"] == ["thesis_id"]


def test_explicit_empty_table_with_active_next_link_reports_the_paging_gap():
    parsed = parse_thesis_search_result_html(
        _HEADER + '<tr><td colspan="4">查無資料</td></tr></table><a rel="next">下一頁</a>'
    )
    assert parsed["total_results"] == 0 and parsed["results"] == []
    assert parsed["coverage"]["complete"] is False
    assert parsed["coverage"]["issues"] == ["upstream_next_page"]
