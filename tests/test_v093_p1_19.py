"""Regression tests for Issue #13 P1-19 thesis category matching and filter validation."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from test_v099_thesis_followup import THESIS_FORM, THESIS_INDEX

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

THESIS_CATEGORIES_HTML = """
<a href="/thesisManagement/ThesBase/SearchResult?searchId=9-1&searchKey=%E6%95%B8%E6%93%9A%E7%A7%91%E5%AD%B8&searchType=AcademicSubjectGroup">數據科學 [446]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=FDS&searchKey=%E6%95%B8%E6%93%9A%E7%A7%91%E5%AD%B8%E5%AD%B8%E9%99%A2&searchType=Sdept">數據科學學院 [556]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=SAME-SUB&searchKey=%E9%87%91%E8%9E%8D%E5%AD%B8&searchType=AcademicSubjectGroup">金融學 [30]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=SAME-DEPT&searchKey=%E9%87%91%E8%9E%8D%E5%AD%B8&searchType=Sdept">金融學 [70]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=BIZ-SUBSTR&searchKey=%E5%9C%8B%E9%9A%9B%E5%95%86%E5%AD%B8%E7%A2%A9%E5%A3%AB&searchType=Sdept">國際商學碩士 [10]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=BIZ-EXACT&searchKey=%E5%9C%8B%E9%9A%9B%E5%95%86%E5%AD%B8&searchType=Sdept">國際商學 [80]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=BIZ-SHORT&searchKey=%E5%95%86%E5%AD%B8&searchType=Sdept">商學 [20]</a>
<a href="/thesisManagement/ThesBase/SearchResult?searchId=SUBJ-MGMT&searchKey=%E6%9C%8D%E5%8B%99%E6%A5%AD%E7%AE%A1%E7%90%86&searchType=AcademicSubjectGroup">服務業管理 [43]</a>
"""

THESIS_RESULT_HTML = """
<table id="tblList">
  <tr>
    <th>序號</th><th>論文題目</th><th>作者</th><th>指導教授</th>
    <th>年度</th><th>學位</th><th>電子全文</th>
  </tr>
  <tr>
    <td>1</td>
    <td><a href="/thesisManagement/ThesBase/TopicDetail/11643">論文 A</a></td>
    <td>作者甲</td><td>指導乙</td><td>2026</td><td>碩士</td><td>下載</td>
  </tr>
</table>
"""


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


class _ThesisTc:
    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        if "論文庫" in keywords:
            return f"https://{config.URP_HOST}/thesisManagement/ThesBase?x2z=THESIS_TOK"
        return None


def _make_client(
    requested_paths: list[str],
    search_queries: list[dict[str, str]],
) -> UrpServicesClient:
    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/thesisManagement/ThesBase":
            return httpx.Response(200, text=THESIS_INDEX)
        if request.url.path == "/thesisManagement/ThesBase/EasySearch":
            return httpx.Response(200, text=THESIS_FORM + THESIS_CATEGORIES_HTML)
        if request.url.path == "/thesisManagement/ThesBase/SearchResult":
            search_queries.append(
                {key: request.url.params.get(key, "") for key in ("searchId", "searchKey", "searchType")}
            )
            return httpx.Response(200, text=THESIS_RESULT_HTML)
        return httpx.Response(404)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_ThesisTc(),  # type: ignore[arg-type]
    )


def test_p1_19_faculty_prefers_sdept_substring_before_subject_exact(
    isolated_env: Any,
) -> None:
    requested: list[str] = []
    queries: list[dict[str, str]] = []
    client = _make_client(requested, queries)

    result = client.search_thesis_base(faculty="數據科學", limit=5)

    assert queries == [
        {
            "searchId": "FDS",
            "searchKey": "數據科學學院",
            "searchType": "Sdept",
        }
    ]
    assert result["faculty"] == "數據科學學院"
    assert result["search_type"] == "Sdept"
    assert "subject" not in result
    assert result["matched_category"] == {
        "label": "數據科學學院",
        "count": 556,
        "search_id": "FDS",
        "search_key": "數據科學學院",
        "search_type": "Sdept",
    }
    assert result["count"] == 1


def test_p1_19_subject_prefers_academic_subject_group(
    isolated_env: Any,
) -> None:
    requested: list[str] = []
    queries: list[dict[str, str]] = []
    client = _make_client(requested, queries)

    result = client.search_thesis_base(subject="數據科學", limit=5)

    assert queries == [
        {
            "searchId": "9-1",
            "searchKey": "數據科學",
            "searchType": "AcademicSubjectGroup",
        }
    ]
    assert result["subject"] == "數據科學"
    assert result["search_type"] == "AcademicSubjectGroup"
    assert "faculty" not in result


def test_p1_19_preferred_type_is_primary_for_duplicate_labels(
    isolated_env: Any,
) -> None:
    requested: list[str] = []
    queries: list[dict[str, str]] = []
    client = _make_client(requested, queries)

    subject_result = client.search_thesis_base(subject="金融學", limit=5)
    faculty_result = client.search_thesis_base(faculty="金融學", limit=5)

    assert queries == [
        {
            "searchId": "SAME-SUB",
            "searchKey": "金融學",
            "searchType": "AcademicSubjectGroup",
        },
        {
            "searchId": "SAME-DEPT",
            "searchKey": "金融學",
            "searchType": "Sdept",
        },
    ]
    assert subject_result["subject"] == "金融學"
    assert subject_result["search_type"] == "AcademicSubjectGroup"
    assert faculty_result["faculty"] == "金融學"
    assert faculty_result["search_type"] == "Sdept"


def test_p1_19_matching_within_preferred_type_runs_exact_then_substring_then_reverse(
    isolated_env: Any,
) -> None:
    requested: list[str] = []
    queries: list[dict[str, str]] = []
    client = _make_client(requested, queries)

    exact_result = client.search_thesis_base(faculty="國際商學", limit=5)
    reverse_result = client.search_thesis_base(faculty="商學院", limit=5)

    assert queries == [
        {
            "searchId": "BIZ-EXACT",
            "searchKey": "國際商學",
            "searchType": "Sdept",
        },
        {
            "searchId": "BIZ-SHORT",
            "searchKey": "商學",
            "searchType": "Sdept",
        },
    ]
    assert exact_result["faculty"] == "國際商學"
    assert reverse_result["faculty"] == "商學"
    assert reverse_result["search_type"] == "Sdept"


@pytest.mark.parametrize("wanted", ["服務業管理", "服務業管理學系"])
def test_p1_19_cross_category_fallback_reports_actual_type(
    isolated_env: Any,
    wanted: str,
) -> None:
    requested: list[str] = []
    queries: list[dict[str, str]] = []
    client = _make_client(requested, queries)

    result = client.search_thesis_base(faculty=wanted, limit=5)

    assert queries == [
        {
            "searchId": "SUBJ-MGMT",
            "searchKey": "服務業管理",
            "searchType": "AcademicSubjectGroup",
        }
    ]
    assert result["faculty"] == "服務業管理"
    assert result["search_type"] == "AcademicSubjectGroup"
    assert "subject" not in result
    assert result["matched_category"]["search_type"] == "AcademicSubjectGroup"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"query": "數據", "faculty": "數據科學學院"},
        {"query": "數據", "subject": "數據科學"},
        {"faculty": "數據科學學院", "subject": "數據科學"},
        {"query": "數據", "faculty": "數據科學學院", "subject": "數據科學"},
    ],
)
def test_p1_19_mutually_exclusive_filters_fail_before_network(
    isolated_env: Any,
    kwargs: dict[str, str],
) -> None:
    requested: list[str] = []
    queries: list[dict[str, str]] = []
    client = _make_client(requested, queries)

    with pytest.raises(AppError) as err:
        client.search_thesis_base(**kwargs)

    assert err.value.code == "invalid_query"
    assert "一次只能提供一項" in err.value.message
    assert requested == []
    assert queries == []


def test_p1_19_single_filter_and_blank_secondary_filter_remain_compatible(
    isolated_env: Any,
) -> None:
    requested: list[str] = []
    queries: list[dict[str, str]] = []
    client = _make_client(requested, queries)

    faculty_result = client.search_thesis_base(
        faculty="數據科學",
        subject="   ",
        limit=5,
    )
    query_result = client.search_thesis_base(query="數據科學", limit=5)

    assert faculty_result["faculty"] == "數據科學學院"
    assert query_result["query"] == "數據科學"
    assert query_result["count"] == 1
    assert queries[0] == {
        "searchId": "FDS",
        "searchKey": "數據科學學院",
        "searchType": "Sdept",
    }
