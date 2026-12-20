"""Offline regressions for Issue #13 P2-28 and P2-29."""

from __future__ import annotations

import httpx

from cityu_tronclass_mcp import library_public, registry_public


def test_p2_28_first_str_and_str_list_skip_none_and_empty_values() -> None:
    assert library_public._first_str([None, "", "   ", " 創意經濟學 ", None]) == "創意經濟學"
    assert library_public._first_str([None, {}, []]) == ""
    assert library_public._first_str(None) == ""
    assert library_public._str_list([None, "", "  甲  ", None, "乙"]) == ["甲", "乙"]
    assert library_public._str_list(None) == []


def test_p2_28_catalog_fields_do_not_turn_none_into_literal_text() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "info": {"total": 1},
                "docs": [
                    {
                        "pnx": {
                            "control": {"recordid": [None, "alma991000210899707551"]},
                            "display": {
                                "title": [None, "", " 創意經濟學 "],
                                "creator": [None, "", "王作者"],
                                "language": [None, "chi"],
                            },
                        }
                    }
                ],
            },
        )

    result = library_public.search_library_catalog(
        "經濟學",
        transport=httpx.MockTransport(handler),
    )
    item = result["items"][0]
    assert item["record_id"] == "alma991000210899707551"
    assert item["title"] == "創意經濟學"
    assert item["creators"] == ["王作者"]
    assert item["language"] == ["chi"]
    assert "None" not in item["title"]


def test_p2_28_opening_hours_preserve_continuations_and_avoid_time_colon_split() -> None:
    html = """
    <html><body><div class="enter-content">
      <p>圖書館（氹仔校區）：星期一至五 8:30-21:00</p>
      <p>星期六 9:00-17:00</p>
      <p>星期日及公眾假期 閉館</p>
      <p>研究生圖書資訊服務中心（金龍校區）:8:30-18:30</p>
      <p>星期日 閉館</p>
      <p>學習共享空間（氹仔校區） 星期一至五 8:30-22:00</p>
      <p>週末 10:00-18:00</p>
    </div></body></html>
    """
    parsed = library_public.parse_library_hours_html(html)
    branches = parsed["branches"]
    assert len(branches) == 3
    assert branches[0] == {
        "location": "圖書館（氹仔校區）",
        "schedule": "星期一至五 8:30-21:00 星期六 9:00-17:00 星期日及公眾假期 閉館",
    }
    assert branches[1] == {
        "location": "研究生圖書資訊服務中心（金龍校區）",
        "schedule": "8:30-18:30 星期日 閉館",
    }
    assert branches[2] == {
        "location": "學習共享空間（氹仔校區）",
        "schedule": "星期一至五 8:30-22:00 週末 10:00-18:00",
    }


def test_p2_28_opening_hours_parse_table_even_with_footnote_paragraphs() -> None:
    html = """
    <html><body><div class="enter-content">
      <table>
        <tr><th>館別</th><th>開放時間</th></tr>
        <tr>
          <td>圖書館（氹仔校區）</td>
          <td>星期一至五 8:30-21:00<br>星期六 9:00-17:00</td>
        </tr>
        <tr>
          <td>學習共享空間（氹仔校區）</td>
          <td>每日 8:30-22:00</td>
        </tr>
      </table>
      <p>* 公眾假期開放時間另行公佈。</p>
      <p>註：考試週延長開放。</p>
      <p>資料更新日期：2026年12月。</p>
    </div></body></html>
    """
    parsed = library_public.parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "圖書館（氹仔校區）",
            "schedule": "星期一至五 8:30-21:00 星期六 9:00-17:00",
        },
        {
            "location": "學習共享空間（氹仔校區）",
            "schedule": "每日 8:30-22:00",
        },
    ]
    assert any("考試週延長開放" in line for line in parsed["lines"])


def test_p2_29_library_announcement_icon_link_does_not_hide_title() -> None:
    html = """
    <html><body>
      <div class="news-list">
        <div>2026/12/01 <a href="/announcement/500.html"><img src="/icon.png" alt="公告"></a></div>
        <div><a href="/announcement/500.html">考試週延長開館通知</a></div>
        <div>2026/12/02 <a href="/announcement/501.html"><img src="/icon.png"></a></div>
        <div><a href="/announcement/501.html">公眾假期閉館通知</a></div>
      </div>
    </body></html>
    """
    limited = library_public.parse_library_announcements_html(html, limit=1)
    assert len(limited) == 1
    assert limited[0]["announcement_id"] == 500
    assert limited[0]["title"] == "考試週延長開館通知"
    assert limited[0]["date"] == "2026/12/01"

    all_items = library_public.parse_library_announcements_html(html, limit=10)
    assert [(item["announcement_id"], item["title"]) for item in all_items] == [
        (500, "考試週延長開館通知"),
        (501, "公眾假期閉館通知"),
    ]


def test_p2_29_registry_form_icon_link_does_not_break_keyword_title() -> None:
    html = """
    <html><body>
      <a href="/wp-content/uploads/sites/5/2025/12/defer.pdf"><img src="/pdf.svg"></a>
      <a href="/wp-content/uploads/sites/5/2025/12/defer.pdf">緩考申請表</a>
      <a href="/wp-content/uploads/sites/5/2025/12/appeal.pdf">成績覆核申請表</a>
      <a href="/wp-content/uploads/sites/5/2025/12/appeal.pdf">重複連結</a>
    </body></html>
    """
    forms = registry_public.parse_registry_forms_html(html)
    assert len(forms) == 2
    assert [form["title"] for form in forms] == ["緩考申請表", "成績覆核申請表"]

    filtered = registry_public.parse_registry_forms_html(html, keyword="緩考")
    assert len(filtered) == 1
    assert filtered[0]["title"] == "緩考申請表"


def test_p2_29_registry_out_of_range_reads_wp_headers() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"code": "rest_post_invalid_page_number", "message": "Invalid page number."},
            headers={"X-WP-Total": "64", "X-WP-TotalPages": "7"},
        )

    result = registry_public.list_registry_notices(
        page=99,
        transport=httpx.MockTransport(handler),
    )
    assert result["ok"] is True
    assert result["out_of_range"] is True
    assert result["total"] == 64
    assert result["total_pages"] == 7
    assert result["count"] == 0
    assert result["notices"] == []


def test_p2_29_registry_out_of_range_missing_headers_are_none() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"code": "rest_post_invalid_page_number"})

    result = registry_public.list_registry_notices(
        page=99,
        transport=httpx.MockTransport(handler),
    )
    assert result["out_of_range"] is True
    assert result["total"] is None
    assert result["total_pages"] is None
    assert result["notices"] == []


def test_p2_29_registry_normal_response_is_not_marked_out_of_range() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[],
            headers={"X-WP-Total": "0", "X-WP-TotalPages": "0"},
        )

    result = registry_public.list_registry_notices(
        page=1,
        transport=httpx.MockTransport(handler),
    )
    assert result["out_of_range"] is False
    assert result["total"] == 0
    assert result["total_pages"] == 0
