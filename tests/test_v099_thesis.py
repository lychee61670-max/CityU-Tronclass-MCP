"""Synthetic checks for URP result scope, publication years and safe citation text."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from retained.clients import UrpServicesClient
from retained.fixtures import AdapterFixture
from test_v099_thesis_followup import THESIS_FORM, THESIS_INDEX

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.thesis_search import citations, refine_theses
from cityu_tronclass_mcp.urp_academic import parse_thesis_detail_html

_CATEGORIES = """
<a href="/thesisManagement/ThesBase/SearchResult?searchId=A&amp;searchKey=數據科學學院&amp;searchType=Sdept">數據科學學院 [6]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=B&amp;searchKey=數據科學&amp;searchType=AcademicSubjectGroup">數據科學 [8]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=C&amp;searchKey=数据科学&amp;searchType=AcademicSubjectGroup">数据科学 [2]</a>
"""
_ROW = {
    "thesis_id": 1,
    "title": "測試 AI",
    "author": "Example Author",
    "advisor": "Example Advisor",
    "year": "2026",
    "degree": "碩士",
}


def _html_row(identifier, title, year="2026"):
    return (
        f'<tr><td><a href="/TopicDetail/{identifier}">{title}</a></td><td>Example Author</td>'
        f"<td>Example Advisor</td><td>{year}</td><td>碩士</td></tr>"
    )


def _detail(publication="論文出版年", language="語言別", pages="論文頁數"):
    fields = {
        "作者": "Example Author",
        "論文中文題目": "測試 AI",
        "學位類別": "碩士",
        "畢業學年度": "2025",
        publication: "2026",
        language: "中文",
        pages: "120",
    }
    return (
        '<div class="rwdtable topic">'
        + "".join(
            f'<div class="tr"><div class="th">{label}</div><div class="td">{value}</div></div>'
            for label, value in fields.items()
        )
        + "</div>"
    )


@pytest.fixture
def source(monkeypatch):
    client = UrpServicesClient(transport=httpx.MockTransport(lambda _: pytest.fail("Unexpected HTTP request")))
    calls = []

    def read(_, url):
        parsed = urlparse(url)
        calls.append(parsed)
        if parsed.path.endswith("/EasySearch"):
            html = THESIS_FORM + _CATEGORIES
        elif parsed.path.endswith("/SearchResult"):
            html = (
                '<table id="tblList"><tr><th>論文題目</th><th>作者</th><th>指導教授</th>'
                "<th>年度</th><th>學位</th></tr>"
                + _html_row(1, "不匹配")
                + _html_row(2, "測試", year="2025")
                + _html_row(3, "測試 AI")
                + _html_row(3, "測試 AI")
                + _html_row(4, "測試 AI")
                + "</table>"
            )
        elif parsed.path.endswith("/TopicDetail/3"):
            html = _detail()
        else:
            raise AssertionError("Unexpected request")
        return httpx.Response(200, text=html, request=httpx.Request("GET", url))

    monkeypatch.setattr(client, "_session_client", lambda: nullcontext(None))
    index_url = "https://urp.cityu.edu.mo/thesisManagement/ThesBase?x2z=temporary"
    index = httpx.Response(200, text=THESIS_INDEX, request=httpx.Request("GET", index_url))
    monkeypatch.setattr(client, "_open_thesis_base", lambda _: ("temporary", index))
    monkeypatch.setattr(client, "_follow_urp_url", read)
    monkeypatch.setattr(client, "_request_get", lambda c, url, **_: read(c, url))
    return client, calls


@pytest.mark.parametrize(
    ("key", "value", "category"), [("faculty", "数据科学", "A"), ("subject", "數據科學", "B")]
)
def test_retained_search_filters_visible_table_before_paging_and_keeps_original_category(
    source, key, value, category
):
    client, calls = source
    server = AdapterFixture(urp_services=client)
    args = {key: value, "local_keyword": "测试 ＡＩ", "year": 2026, "citation_format": "bibtex", "limit": 1}
    result = asyncio.run(server.invoke("search_thesis_base", args))
    answer = json.loads(result.content[0].text)
    assert not result.is_error
    assert [row["thesis_id"] for row in answer["results"]] == [3]
    assert (answer["count"], answer["total_results"]) == (1, 2)
    local = answer["local_search"]
    assert local["scope"] == "fetched_result_table"
    assert local["scanned_count"] == 5
    assert local["category_count"] == (6 if category == "A" else 8)
    assert local["count_matches_category"] is False
    assert (local["duplicate_count"], local["next_offset"]) == (1, 1)
    assert answer["citations"]["count"] == 1
    assert "@misc{CityUThesis3," in answer["citations"]["text"]
    assert "temporary" not in result.content[0].text
    assert len(calls) == 2
    params = parse_qs(calls[1].query)
    assert params["searchId"] == [category]
    assert "數據科學" in params["searchKey"][0]
    assert "测试" not in str(params)
    second = client.search_thesis_base(**args, offset=local["next_offset"])
    assert [row["thesis_id"] for row in second["results"]] == [4]
    assert second["local_search"]["next_offset"] is None


def test_legacy_no_options_preserves_duplicates_and_offset(source):
    client, _ = source
    result = client.search_thesis_base(faculty="數據科學", offset=2, limit=2)
    assert [row["thesis_id"] for row in result["results"]] == [3, 3]
    assert result["total_results"] == 5
    assert "local_search" not in result and "citations" not in result


@pytest.mark.parametrize(
    "kwargs",
    [{"year": 99}, {"year": "2026"}, {"citation_format": "pdf"}, {"local_keyword": "x" * 121}],
)
def test_bad_local_options_do_not_make_requests(source, kwargs):
    client, calls = source
    with pytest.raises(AppError) as error:
        client.search_thesis_base(faculty="數據科學", **kwargs)
    assert error.value.code == "invalid_query"
    assert not calls


def test_upstream_failure_reports_scope_without_silently_changing_query(source, monkeypatch):
    client, calls = source
    monkeypatch.setattr(client, "_request_post", lambda *_a, **_kw: httpx.Response(200, text="對不起"))
    monkeypatch.setattr(client, "_ensure_urp_session_response", lambda *_a, **_kw: None)
    with pytest.raises(AppError) as error:
        client.search_thesis_base(query="測試")
    assert error.value.code == "thesis_search_failed"
    assert "local_keyword" in error.value.hint
    assert error.value.details == {"scope": "urp_keyword_search", "results_available": False}
    assert len(calls) == 1


@pytest.mark.parametrize(
    "labels",
    [
        ("論文出版年", "語言別", "論文頁數"),
        ("论文出版年", "语言别", "论文页数"),
        ("Publication year", "Language", "Page count"),
    ],
)
def test_thesis_detail_preserves_both_years(labels):
    data = parse_thesis_detail_html(_detail(*labels))
    assert data["graduation_year"] == "2025"
    assert data["publication_year"] == "2026"
    assert data["language"] == "中文" and data["page_count"] == "120"


def test_mcp_detail_uses_publication_year_without_extra_fetch(source):
    client, calls = source
    server = build_server(urp_services=client)
    result = asyncio.run(server.call_tool("get_thesis_detail", {"thesis_id": 3, "citation_format": "ris"}))
    assert not result.is_error
    output = json.loads(result.content[0].text)["citations"]
    assert output["year_source"] == "publication_year"
    assert "PY  - 2026\r\n" in output["text"] and "2025" not in output["text"]
    assert len(calls) == 1


def test_conflicting_ids_survive_and_no_id_or_ambiguous_year_does_not_create_citations():
    items = [
        _ROW,
        dict(_ROW, title="第二版"),
        dict(_ROW, thesis_id=None),
        dict(_ROW, thesis_id=3, year="2026/27"),
    ]
    answer = refine_theses(items, local_keyword="", year=None, citation_format="ris", limit=5, offset=0)
    assert answer["results"] == items
    assert answer["local_search"]["conflicting_id_count"] == 1
    assert answer["local_search"]["missing_or_invalid_year_count"] == 1
    assert answer["citations"]["count"] == 0
    assert len(answer["citations"]["skipped"]) == 4
    assert answer["citations"]["text"] == ""


def test_each_distinct_version_is_kept_once_even_when_its_other_fields_match():
    revision = dict(_ROW, fulltext_status="限制")
    answer = refine_theses(
        [_ROW, revision, revision.copy(), _ROW.copy()],
        local_keyword="advisor",
        year=None,
        citation_format="bibtex",
        limit=3,
        offset=0,
        category_count=4,
    )
    assert answer["results"] == [_ROW, revision]
    assert answer["local_search"]["duplicate_count"] == 2
    assert answer["local_search"]["count_matches_category"] is True
    assert answer["citations"]["count"] == 0
    assert all(row["reason"] == "conflicting_metadata" for row in answer["citations"]["skipped"])


def test_citation_never_falls_back_to_graduation_year_or_embeds_urls():
    row = dict(_ROW, graduation_year="2024", url="https://example.invalid/?x2z=temp")
    missing = citations([row], citation_format="bibtex", year_field="publication_year")
    assert missing["count"] == 0 and missing["skipped"][0]["fields"] == ["publication_year"]
    for fmt in ("ris", "bibtex"):
        text = citations([row], citation_format=fmt, year_field="year")["text"]
        assert "2024" not in text and "x2z" not in text


def test_unsafe_text_cannot_create_extra_ris_records_or_tex_commands():
    row = dict(_ROW, title="title}\r\nER  - \nTY  - BOOK\r\\input{test} $ # 10% &_^~")
    ris = citations([row], citation_format="ris", year_field="year")["text"]
    assert sum(line.startswith("TY  - ") for line in ris.splitlines()) == 1
    assert sum(line.startswith("ER  - ") for line in ris.splitlines()) == 1
    bib = citations([row], citation_format="bibtex", year_field="year")["text"]
    assert r"\input" not in bib and r"\textbackslash{}input" in bib
    assert r"10\% \&\_" in bib and bib.count("{") == bib.count("}")


def test_zero_matches_reports_bounded_scope_and_does_not_infer_an_empty_library(source):
    client, _ = source
    answer = client.search_thesis_base(subject="數據科學", year=1999, citation_format="ris")
    assert answer["results"] == [] and answer["citations"]["count"] == 0
    assert answer["local_search"]["scanned_count"] == 5
    assert answer["local_search"]["category_count"] == 8
    assert answer["local_search"]["next_offset"] is None
