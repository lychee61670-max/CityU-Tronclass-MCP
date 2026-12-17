"""Offline tests for CityU Macau Library Primo VE search, hours, and notices."""

from __future__ import annotations

import httpx
import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_public import (
    get_library_hours,
    list_library_announcements,
    parse_library_announcement_detail_html,
    parse_library_announcements_html,
    parse_library_hours_html,
    read_library_announcement,
    search_library_catalog,
)

SAMPLE_HOURS_HTML = """
<html><body>
<div class="enter-content">
  <p><strong>圖書館（氹仔校區）</strong>: 星期一至五 8:30-21:00</p>
  <p><strong>研究生圖書資訊服務中心（金龍校區）</strong>: 星期一至五 9:00-18:30</p>
  <p>公眾假期 閉館</p>
</div>
</body></html>
"""

SAMPLE_LIST_HTML = """
<html><body>
  <div class="news-list">
    <div>2026/11/25 <a href="/announcement/328.html">考試週延長開館及公眾假期閉館通知</a></div>
    <div>2026/10/26 <a href="/announcement/327.html">追思節閉館通知</a></div>
    <div>2026/10/26 <a href="https://evil.example.com/announcement/999.html">惡意外部連結</a></div>
    <div>2026/11/25 <a href="/announcement/328.html">重複連結</a></div>
  </div>
</body></html>
"""

SAMPLE_DETAIL_HTML = """
<html><head><title>圖書館公告</title></head><body>
  <h4 class="list-page-title">考試週延長開館及公眾假期閉館通知</h4>
  <span class="time">2026/11/25</span>
  <div class="enter-content">
    <p>複習考試週期間延長開館時間。</p>
    <table>
      <tr><th>閉館日期</th><th>事由</th></tr>
      <tr><td>2026/12/08</td><td>聖母無原罪瞻禮</td></tr>
    </table>
  </div>
</body></html>
"""


def test_search_library_catalog_parses_holdings_and_validates_inputs() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "cityumo.primo.exlibrisgroup.com"
        assert request.url.params["vid"] == "853CUM_INST:cityu"
        assert request.url.params["tab"] == "book"
        return httpx.Response(
            200,
            json={
                "info": {"total": 1},
                "docs": [
                    {
                        "context": "L",
                        "pnx": {
                            "control": {"recordid": ["alma991000210899707551"]},
                            "display": {
                                "title": ["創意經濟學"],
                                "creator": ["王作者"],
                                "creationdate": ["2024"],
                                "publisher": ["商務印書館"],
                                "type": ["book"],
                                "language": ["chi"],
                                "identifier": ["9787100000000"],
                                "description": ["X" * 450],
                            },
                        },
                        "delivery": {
                            "availability": ["not_restricted"],
                            "holding": [
                                {
                                    "libraryCode": "cityulib",
                                    "mainLocation": "氹仔校區圖書館",
                                    "subLocation": "主書庫",
                                    "callNumber": "HD53 .W364",
                                    "availabilityStatus": "available",
                                }
                            ],
                        },
                    }
                ],
            },
        )

    res = search_library_catalog("經濟學", scope="books", limit=5, transport=httpx.MockTransport(handler))
    assert res["ok"] is True
    assert res["total_results"] == 1
    item = res["items"][0]
    assert item["title"] == "創意經濟學"
    assert item["holdings"][0]["call_number"] == "HD53 .W364"
    assert len(item["description"]) == 400
    assert "docid=alma991000210899707551" in item["permalink"]

    with pytest.raises(AppError) as empty_exc:
        search_library_catalog("   ")
    assert empty_exc.value.code == "invalid_query"

    with pytest.raises(AppError) as scope_exc:
        search_library_catalog("python", scope="unknown")
    assert scope_exc.value.code == "invalid_scope"


def test_library_blocks_disallowed_redirect_and_parses_hours_and_notices() -> None:
    def bad_redirect(_: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example.com/lib"})

    with pytest.raises(AppError) as redir_exc:
        search_library_catalog("python", transport=httpx.MockTransport(bad_redirect))
    assert redir_exc.value.code == "disallowed_library_host"

    hours = parse_library_hours_html(SAMPLE_HOURS_HTML)
    assert len(hours["branches"]) == 2
    assert hours["branches"][0]["location"] == "圖書館（氹仔校區）"

    listed = parse_library_announcements_html(SAMPLE_LIST_HTML, limit=10)
    assert [x["announcement_id"] for x in listed] == [328, 327]
    assert listed[0]["date"] == "2026/11/25"

    detail = parse_library_announcement_detail_html(SAMPLE_DETAIL_HTML)
    assert detail["title"] == "考試週延長開館及公眾假期閉館通知"
    assert detail["published_date"] == "2026/11/25"
    assert detail["tables"][0][1] == ["2026/12/08", "聖母無原罪瞻禮"]

    def html_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/services/openinghours1.html":
            return httpx.Response(200, text=SAMPLE_HOURS_HTML)
        if request.url.path == "/announcement.html":
            return httpx.Response(200, text=SAMPLE_LIST_HTML)
        if request.url.path == "/announcement/328.html":
            return httpx.Response(200, text=SAMPLE_DETAIL_HTML)
        return httpx.Response(404)

    transport = httpx.MockTransport(html_handler)
    assert get_library_hours(transport=transport)["branches"][0]["location"] == "圖書館（氹仔校區）"
    assert list_library_announcements(transport=transport)["count"] == 2
    assert read_library_announcement(328, transport=transport)["announcement_id"] == 328

    with pytest.raises(AppError) as bad_id:
        read_library_announcement(0, transport=transport)
    assert bad_id.value.code == "invalid_announcement_id"
