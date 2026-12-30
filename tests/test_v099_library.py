"""Synthetic cases for dated hours and the public library resource directory."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from cityu_tronclass_mcp import library_public, server
from cityu_tronclass_mcp.config import LIBRARY_HOST
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_public import search_library_catalog, search_library_resources
from cityu_tronclass_mcp.library_spaces import find_library_spaces

HOURS = """
<main>
  <p>圖書館（氹仔校區）:</p>
  <p>星期一至五 8:30-21:00 (借閱區) 8:30-22:00 (學習共享空間 )</p>
  <p>星期六及星期日 9:00-18:00</p>
  <p>公眾假期 閉館</p>
  <p>研究生圖書資訊服務中心（金龍校區）:</p>
  <p>星期一至五 9:00-13:00, 14:00-18:30 (藏書 區) 9:00-22:00 (學習共享空間 )</p>
  <p>星期六、日及公眾假期 閉館</p>
  <p>圖書資訊服務中心（保怡校區）：星期一至日 9:00-22:00 公眾假期 閉館</p>
  <p>學習共享空間 (未知): 星期一至日 約於午間開放</p>
</main>
"""
LISTING = """
<div>2026/11/10 <a href="/announcement/10.html">開館及閉館通知</a></div>
<div>2026/11/10 <a href="/announcement/11.html">圖書館講座</a></div>
<div>2026/07/01 <a href="/announcement/12.html">保怡暫停開放</a></div>
<div>2026/06/01 <a href="/announcement/13.html">服務時間調整</a></div>
"""
NOTICE = """
<main>
  <p>圖書館（氹仔校區）將於複習考試週期間（2026年11月30日至12月16日）延長開館時間</p>
  <table>
    <tr><td>星期一至五</td><td>08:30-22:00</td></tr>
    <tr><td>星期六和星期日</td><td>09:00-22:00</td></tr>
  </table>
  <p>另外，圖書館（氹仔校區）及研究生圖書資訊服務中心（金龍校區）將於下列公眾假期閉館：</p>
  <table>
    <tr><th>閉館日期</th><th>事由</th></tr>
    <tr><td>2026/12/08 (星期二)</td><td>假日</td></tr>
    <tr><td>2026/12/31 下午 (星期四)</td><td>假日</td></tr>
    <tr><td>2027/01/01-02 (星期五至六)</td><td>假日</td></tr>
  </table>
</main>
"""
MAINTENANCE = """
<main>圖書資訊服務中心（保怡校區）將於2026年7月20日至7月30日進行維修工程，施工期間暫停開放。</main>
"""
SUMMER = """
<main>
  <table>
    <tr><th>校區</th><th>日期</th><th>星期</th><th>開放時間</th></tr>
    <tr><td>圖書館（氹仔校區）</td><td>2026/06/01-08/31</td><td>星期一至五</td><td>10:00-18:00</td></tr>
    <tr><td>星期六、日及公眾假期</td><td>閉館</td></tr>
    <tr><td>研究生圖書館資訊服務中心（金龍校區）</td><td>2026/06/01-06/14</td><td>星期一至五</td><td>09:00-17:00</td></tr>
    <tr><td>星期六、日及公眾假期</td><td>閉館</td></tr>
    <tr><td>2026/06/15-08/23</td><td>星期一至日及公眾假期</td><td>閉館</td></tr>
  </table>
</main>
"""
PAGES = {
    "/services/openinghours1.html": HOURS,
    "/announcement.html": LISTING,
    "/announcement/10.html": NOTICE,
    "/announcement/12.html": MAINTENANCE,
    "/announcement/13.html": SUMMER,
}


def _fixture_transport(*, changes=None, calls=None):
    sources = {**PAGES, **(changes or {})}

    def serve(request):
        assert request.method == "GET" and request.url.host == LIBRARY_HOST
        assert "cookie" not in request.headers and "authorization" not in request.headers
        path = request.url.path
        if calls is not None:
            calls.append(path)
        data = sources[path]
        if isinstance(data, int):
            return httpx.Response(data)
        return httpx.Response(200, text=data)

    return httpx.MockTransport(serve)


def test_calendar_filters_preserve_hours_and_distinguish_areas_and_breaks():
    params = {"date": "2026-12-30", "transport": _fixture_transport()}
    study = find_library_spaces(**params, start_time="21:30", end_time="22:00", purpose="study")
    assert study["count"] == 3
    assert len(study["branches"]) == 4 and study["lines"]
    assert study["spaces"][0]["matched_hours"] == [
        {"start_time": "08:30", "end_time": "22:00", "area": "學習共享空間"}
    ]
    assert study["excluded"][0]["reason"] == "unrecognized_hours"
    assert study["query"]["timezone"] == "Asia/Macau"
    assert study["announcement_coverage"]["complete"] is False
    assert find_library_spaces(**params, start_time="22:00")["count"] == 0
    params.update(location="金龙", purpose="collection")
    assert find_library_spaces(**params, start_time="12:30", end_time="13:00")["count"] == 1
    assert find_library_spaces(**params, start_time="12:30", end_time="14:30")["count"] == 0
    assert find_library_spaces(**params, start_time="14:00", end_time="18:30")["count"] == 1
    assert find_library_spaces(**params, start_time="18:30")["count"] == 0


def test_closure_dates_scopes_and_foreign_branches_are_independent():
    for day in ["2026-12-08", "2027-01-01", "2027-01-02"]:
        result = find_library_spaces(date=day, start_time="14:00", transport=_fixture_transport())
        assert [item["location"] for item in result["spaces"]] == ["圖書資訊服務中心（保怡校區）"]
        assert [item["reason"] for item in result["excluded"]][:2] == ["holiday", "holiday"]
        assert result["excluded"][0]["notice_evidence"][0]["announcement_id"] == 10


def test_partial_closure_does_not_invent_a_cutoff():
    for hour in ("10:30", "12:00", "16:00"):
        result = find_library_spaces(
            date="2026-12-31",
            start_time=hour,
            location="氹仔",
            transport=_fixture_transport(),
        )
        assert result["spaces"] == []
        branch = result["excluded"][0]
        assert (branch["status"], branch["reason"]) == ("uncertain", "partial_closure")
        assert "下午" in branch["notice_evidence"][0]["period"]
        assert branch["matched_hours"] == []


def test_exam_extension_and_explicit_closed_days():
    result = find_library_spaces(date="2026-12-06", start_time="20:00", transport=_fixture_transport())
    assert result["spaces"][0]["notice_evidence"][0]["kind"] == "exam_extension"
    assert result["spaces"][0]["matched_hours"][0]["end_time"] == "22:00"
    assert result["excluded"][0]["reason"] == "scheduled_closure"
    weekend = find_library_spaces(
        date="2026-12-27", location="氹仔", purpose="collection", transport=_fixture_transport()
    )
    assert weekend["excluded"][0]["reason"] == "area_not_specified"


def test_temporary_closure_and_seasonal_rowspan_schedule():
    result = find_library_spaces(date="2026-07-21", start_time="10:00", transport=_fixture_transport())
    assert result["count"] == 1
    assert result["spaces"][0]["notice_evidence"][0]["kind"] == "seasonal"
    assert result["spaces"][0]["matched_hours"][0]["end_time"] == "18:00"
    assert [place["reason"] for place in result["excluded"]][:2] == ["scheduled_closure", "temporary_closure"]


@pytest.mark.parametrize(
    ("disabled", "expected_requests"),
    [
        (["list_library_announcements"], ["/services/openinghours1.html"]),
        (["read_library_announcement"], ["/services/openinghours1.html", "/announcement.html"]),
    ],
)
def test_disabled_public_sources_never_called(disabled, expected_requests):
    calls = []
    result = find_library_spaces(
        date="2026-12-08",
        disabled_tools=disabled,
        transport=_fixture_transport(calls=calls),
    )
    assert calls == expected_requests
    assert "disabled" in result["announcement_coverage"].values()
    assert result["spaces"][0]["status"] == "candidate"


@pytest.mark.parametrize("failed", ["/announcement.html", "/announcement/10.html"])
def test_notice_failure_keeps_candidate_and_gap(failed):
    result = find_library_spaces(
        date="2026-12-08",
        location="金龍",
        transport=_fixture_transport(changes={failed: 404}),
    )
    assert result["count"] == 1
    assert "failed" in str(result["announcement_coverage"])
    assert "library_fetch_failed" in str(result["announcement_coverage"])


def test_notice_budget_and_ambiguous_closure():
    listing = "".join(
        f'<div>2026/11/01 <a href="/announcement/{n}.html">閉館日</a></div>' for n in range(10, 16)
    )
    changes = {
        "/announcement.html": listing,
        **{f"/announcement/{n}.html": NOTICE.replace("將於下列公眾假期閉館", "假日") for n in range(10, 13)},
    }
    result = find_library_spaces(date="2026-12-08", transport=_fixture_transport(changes=changes))
    assert result["announcement_coverage"]["potential_notices"] == 6
    assert len(result["announcement_coverage"]["details"]) == 3
    assert result["count"] == 0
    assert {item["reason"] for item in result["excluded"]} == {"unclear_scope"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"date": "2026-02-29"},
        {"date": "20261229"},
        {"start_time": "24:00"},
        {"start_time": "10:00", "end_time": "10:00"},
        {"end_time": "12:00"},
        {"purpose": "private"},
        {"location": "x" * 81},
    ],
)
def test_invalid_space_query_is_offline(kwargs):
    calls = []
    with pytest.raises(AppError):
        find_library_spaces(**kwargs, transport=_fixture_transport(calls=calls))
    assert not calls


def test_database_keyword_sent_to_allowlisted_library_only():
    html = """
    <table>
      <tr><td><p class="data-title"><a href="https://example.com/sso?token=bad">Research</a></p>
      <p class="data-detail">Data <b hidden>secret</b> series</p></td>
      <td>試用日期：明年</td></tr>
      <tr><td><p class="data-title">Other item</p></td></tr>
    </table>
    <div class="pagination"><span class="active">2</span><a class="next" href="https://example.com/x">Next</a></div>
    """

    def serve(request):
        assert request.url.host == LIBRARY_HOST and request.url.path == "/rial.html"
        assert dict(request.url.params) == {"p": "2", "keywords": "Data"}
        assert "cookie" not in request.headers and "authorization" not in request.headers
        return httpx.Response(200, text=html)

    result = search_library_resources(
        source="trials",
        keyword="Data",
        page=2,
        limit=1,
        transport=httpx.MockTransport(serve),
    )
    assert result["items"] == [
        {"title": "Research", "description": "Data series", "trial_period_text": "試用日期：明年"}
    ]
    assert result["truncated"] and result["next_page"] == 3
    assert "example.com" not in str(result)
    assert "Data" not in result["source_url"]


def test_subject_guide_excludes_staff_contacts_and_finds_simplified_keywords():
    guide = """
    <div class="enter-content">
      <p>學科服務</p>
      <table><tr><td>Staff Name</td><td>staff@example.com</td></tr></table>
      <p>學科導航</p>
      <table><tr><td>數據科學</td></tr></table>
      <p>帳號與密碼 sample</p>
    </div>
    """
    transport = _fixture_transport(changes={"/services/subject-service-01.html": guide})
    for keyword in ("", "数据科学"):
        result = search_library_resources(source="subject", keyword=keyword, transport=transport)
        assert result["search_scope"] == "local_page"
        assert "數據科學" in result["items"][0]["description"]
        assert "Staff" not in str(result) and "sample" not in str(result)
    assert search_library_resources(source="subject", keyword="absent", transport=transport)["count"] == 0


def test_lectures_keep_conflicting_dates_and_only_canonical_detail_links():
    boxes = ""
    for url in ["/activity/view/1.html", "https://bad.test/2", "/activity/view/2.html?token=bad"]:
        boxes += f"""
        <div class="box">
          <div class="title"><a href="{url}">學術</a></div>
          <div class="date">活動日期：2026/02/01</div>
          <div class="details">時間：2026年2月3日 13:00</div>
        </div>"""
    result = search_library_resources(
        source="lectures",
        keyword="学术",
        transport=_fixture_transport(changes={"/activity/2.html": boxes}),
    )
    assert all(row["date_conflict"] for row in result["items"])
    assert result["items"][0]["url"] == f"https://{LIBRARY_HOST}/activity/view/1.html"
    assert not any("url" in row for row in result["items"][1:])
    assert "bad" not in str(result)


def test_resource_empty_pages_vs_layout_drift_and_blocked_redirect():
    empty = '<div class="m_notice">暫時沒有添加資料！</div>'
    assert search_library_resources(transport=_fixture_transport(changes={"/buy.html": empty}))["count"] == 0
    with pytest.raises(AppError, match="資源清單"):
        search_library_resources(transport=_fixture_transport(changes={"/buy.html": "<p>Error</p>"}))
    redirect = httpx.MockTransport(lambda _: httpx.Response(302, headers={"Location": "https://bad.test"}))
    with pytest.raises(AppError) as err:
        search_library_resources(transport=redirect)
    assert err.value.code == "disallowed_library_host"


@pytest.mark.parametrize(
    "params",
    [
        {"source": "../credentials"},
        {"page": 101},
        {"source": "subject", "page": 2},
        {"limit": 0},
        {"keyword": "x" * 121},
    ],
)
def test_invalid_resource_inputs_are_offline(params):
    calls = []
    with pytest.raises(AppError):
        search_library_resources(**params, transport=_fixture_transport(calls=calls))
    assert not calls


def test_catalog_fallback_only_on_empty_first_page():
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"docs": [], "info": {"total": 0}}))
    result = search_library_catalog("missing", transport=transport)
    assert len(result["alternative_sources"]) == 2
    assert "alternative_sources" not in search_library_catalog("missing", offset=3, transport=transport)


def test_mcp_minimal_library_routes_and_disabled_sources(monkeypatch):
    calls = []
    original = library_public._get_verified_library_response

    def request(*args, **kwargs):
        kwargs["transport"] = _fixture_transport(
            calls=calls, changes={"/buy.html": '<table><tr><td class="data-title">Data</td></tr></table>'}
        )
        return original(*args, **kwargs)

    monkeypatch.setattr(library_public, "_get_verified_library_response", request)
    app = server.build_server(profile="minimal", disabled_tools=["list_library_announcements"])

    def call(name, **params):
        result = asyncio.run(app.call_tool(name, params))
        return json.loads(result.content[0].text)

    assert "search_library_resources" in call("get_capabilities")["public_tools"]
    assert call("search_library_resources")["items"][0]["title"] == "Data"
    assert len(call("get_library_hours")["branches"]) == 4
    result = call("get_library_hours", date="2026-12-08", purpose="study", start_time="14:00")
    assert result["announcement_coverage"]["list_status"] == "disabled"
    assert calls == ["/buy.html", "/services/openinghours1.html", "/services/openinghours1.html"]


def test_dated_notice_reads_are_bounded_and_do_not_retry_optional_pages():
    links = """
    <div>2026/10/01 <a href="/announcement/21.html">閉館通知 (10月1日、2日，11月2-3日)</a></div>
    <div>2026/11/10 <a href="/announcement/10.html">開館及閉館通知</a></div>
    """
    calls = []
    result = find_library_spaces(
        date="2026-12-08",
        transport=_fixture_transport(
            changes={"/announcement.html": links, "/announcement/10.html": 503},
            calls=calls,
        ),
    )
    assert calls == ["/services/openinghours1.html", "/announcement.html", "/announcement/10.html"]
    assert result["announcement_coverage"]["detail_status"] == "partial"
    assert result["announcement_coverage"]["details"][0]["status"] == "failed"


def test_resource_page_mismatch_detected_before_local_filter():
    content = '<div class="box"><div class="title"><a>Visible</a></div></div>'
    with pytest.raises(AppError) as err:
        search_library_resources(
            source="lectures",
            page=2,
            keyword="not found",
            transport=_fixture_transport(changes={"/activity/2.html": content}),
        )
    assert err.value.code == "library_page_mismatch"


def test_resource_allowlisted_redirect_is_not_a_different_collection():
    def serve(request):
        if request.url.path == "/buy.html":
            return httpx.Response(302, headers={"location": "/open.html"})
        return httpx.Response(200, text='<table><tr><td class="data-title">Unexpected</td></tr></table>')

    with pytest.raises(AppError) as err:
        search_library_resources(transport=httpx.MockTransport(serve))
    assert err.value.code == "library_page_mismatch"


def test_hidden_notice_content_is_not_a_closure_or_evidence():
    changes = {
        "/announcement/10.html": f"<body><div hidden>{NOTICE}</div></body>",
        "/announcement.html": LISTING + '<a style="display: none" href="/announcement/999.html">臨時閉館</a>',
    }
    result = find_library_spaces(date="2026-12-08", transport=_fixture_transport(changes=changes))
    assert result["count"] == 3
    assert result["announcement_coverage"]["details"][0]["status"] == "empty_or_unrecognized"
    assert result["announcement_coverage"]["detail_status"] == "partial"


def test_lecture_missing_or_multiple_dates_are_not_automatic_conflicts():
    html = "".join(
        f'<div class="box"><div class="title"><a>Test</a></div><div class="date">2026/07/01</div>'
        f'<div class="details">{details}</div></div>'
        for details in ["未知", "2026年6月31日", "2026年7月1日，2026年7月3日"]
    )
    result = search_library_resources(
        source="lectures", transport=_fixture_transport(changes={"/activity/2.html": html})
    )
    assert [row["date_conflict"] for row in result["items"]] == [None, None, False]
