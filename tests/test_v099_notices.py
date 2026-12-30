"""Synthetic public-site fixtures. No live school connection."""

from __future__ import annotations

import json

import httpx
import pytest

from cityu_tronclass_mcp import campus_notices as notices
from cityu_tronclass_mcp.errors import AppError

_SAO = "https://sao.cityu.edu.mo/list-18"
_BUSINESS = "https://fob.cityu.edu.mo/notice"


def _index(base=_SAO, title="宿舍請假流程", when="2030/12/11", *, extra="", page=1):
    return f"""
    <div id="content"><div class="list-layout">
      <div>
        <a href="{base}/42"><img alt="image link duplicates the item"></a>
        <p class="title"><a href="{base}/42">{title}</a></p>
        <span class="date">{when}</span>
      </div>
      <p class="title" hidden><a href="{base}/43">HIDDEN</a></p>
      {extra}
    </div></div>
    <div class="pagination"><li class="active">{page}</li><a class="next" href="/ignored">下一頁</a></div>
    <div class="pagination-count">共 3 頁，顯示 1 - 1 個</div>"""


def _article(body, title="宿舍請假流程"):
    return f"""<div id="content"><h2 class="page-title">{title}</h2>
        <article class="enter-content">{body}</article></div>"""


def _mock(*responses):
    seen = []

    def serve(request):
        assert request.method == "GET"
        assert "cookie" not in request.headers and "authorization" not in request.headers
        seen.append(str(request.url))
        response = responses[len(seen) - 1]
        if isinstance(response, Exception):
            raise response
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, text=response, headers={"set-cookie": "guest=unused; Path=/"})

    return httpx.MockTransport(serve), seen


def test_title_filter_is_local_search_and_retains_precision():
    transport, seen = _mock(_index(page=2))
    result = notices.search_campus_notices(transport=transport, keyword="请假", page=2)
    assert seen == [_SAO + "?p=2"]
    assert (result["scanned"], result["count"], result["total_pages"]) == (1, 1, 3)
    assert result["has_next_page"]
    assert result["notices"] == [
        {
            "id": "42",
            "title": "宿舍請假流程",
            "url": _SAO + "/42",
            "published": "2030-12-11",
            "date_precision": "day",
            "title_signals": ["housing"],
        }
    ]
    assert result["related_pages"]["forms"].startswith("https://sao.cityu.edu.mo/")


@pytest.mark.parametrize(
    ("source", "section", "when", "precision", "value"),
    [
        (
            "sao_news",
            "list-16",
            '<div class="month">12</div><div class="year">2030</div>',
            "month",
            "2030-12",
        ),
        ("sao_events", "list-14", "", "unknown", None),
        ("sao_housing", "list-29", "2030/02/29", "unknown", None),
    ],
)
def test_missing_or_partial_publication_date(source, section, when, precision, value):
    url = "https://sao.cityu.edu.mo/" + section
    transport, _ = _mock(_index(url, "【活動預告】現正接受報名", when))
    item = notices.search_campus_notices(source=source, transport=transport)["notices"][0]
    assert (item["date_precision"], item["published"]) == (precision, value)
    assert item["title_signals"] == ["preview", "registration_invitation"]
    assert "registration_status" not in item and "event_date" not in item


def test_news_detail_separates_evidence_from_posters_and_keeps_only_public_local_documents():
    detail = _article("""
        <img src="/poster.jpg"><p>01 活動對象：</p><p>宿生</p>
        <p>活動時間：十月一日 12:00</p>
        <p>enquiries@example.test https://outside.example/secret?token=hidden</p>
        <p style="display:none">HIDDEN</p><script>HIDDEN</script>
        <a href="/uploads/notice.pdf">宣傳單</a><a href="/uploads/notice.pdf">宣傳單</a>
        <a href="/uploads/notice.pdf?token=hidden">驗證</a>
        <a href="/uploads/xx%2F..%2Fbad.pdf">略</a>
        <a href="https://user@evil.test/uploads/file.pdf">略</a>""")
    transport, seen = _mock(_index(), detail)
    result = notices.search_campus_notices(notice_id="42", transport=transport)
    assert seen == [_SAO, _SAO + "/42"]
    item = result["notices"][0]
    assert item["has_images"] and not item["truncated"]
    assert item["activity_evidence"] == [
        {"label": "活動對象", "text": "宿生"},
        {"label": "活動時間", "text": "十月一日 12:00"},
    ]
    assert item["attachments"] == [{"title": "宣傳單", "url": "https://sao.cityu.edu.mo/uploads/notice.pdf"}]
    serialized = json.dumps(result).lower()
    assert all(
        value not in serialized for value in ("hidden", "example.test", "user@evil", "outside.example")
    )


def test_no_distribution_of_result_rosters():
    base = "https://fds.cityu.edu.mo/upcoming_events"
    transport, _ = _mock(
        _index(base, "比賽"),
        _article(
            '<p>獲獎名單</p><p>PERSON_A</p><a href="/uploads/awards.pdf">下載</a>',
            "比賽",
        ),
    )
    item = notices.search_campus_notices(source="data_science", notice_id="42", transport=transport)[
        "notices"
    ][0]
    assert item["content_withheld"] and not item["content_text"] and not item["attachments"]
    assert "PERSON_A" not in str(item)


def test_dated_evidence_keeps_label_scope_and_flags_disagreement_without_sharing_access_details():
    article = _article("""
        <p>活動時間：2030年1月1日（星期五）18:00</p>
        <p>日期：</p><p>2030年1月1日（周二）</p>
        <p>01 截止申请日期为</p><p>2030年2月30日</p>
        <p>領票時間：12月1日起</p>
        <p>会议ID: EXAMPLE MEETING</p><p>密碼：</p><p>HIDDEN</p>
        <p>領票地點：前台</p>
    """)
    transport, _ = _mock(_index(), article)
    item = notices.search_campus_notices(transport=transport, notice_id="42")["notices"][0]
    fields = item["activity_evidence"]
    assert fields[0]["warning"] == "date_weekday_mismatch" and "date" not in fields[0]
    assert fields[1]["date"] == "2030-01-01"
    assert fields[2]["warning"] == "invalid_printed_date"
    assert fields[3] == {"label": "領票時間", "text": "12月1日起"}
    assert fields[4]["text"] == "前台"
    assert "EXAMPLE" not in str(item) and "HIDDEN" not in str(item)


def test_important_archive_only_links_to_weather_sources():
    url = "https://www.cityu.edu.mo/zh/old-notice/"
    index = f"""
      <div class="news-item"><div class="title"><div class="time">
        <time class="entry-date">2020-01-01</time></div><a href="{url}">暴雨安排</a>
      </div></div>
      <div class="pagination"><span class="current">2</span></div>"""
    article = '<h1 class="entry-title-single">暴雨安排</h1><div class="entry-content">僅供測試</div>'
    transport, seen = _mock(index, index, article)
    result = notices.search_campus_notices(source="important", page=2, transport=transport)
    entry = result["notices"][0]
    assert entry["published"] == "2020-01-01" and entry["title_signals"] == ["weather"]
    detail = notices.search_campus_notices(
        source="important", page=2, notice_id=entry["id"], transport=transport
    )
    assert detail["notices"][0]["content_text"] == "僅供測試"
    assert seen[0].endswith("/page/2/") and seen == [seen[0], seen[0], url]
    assert "歷史" in detail["weather"]["warning"] and "dsmg.gov.mo" in detail["weather"]["observatory_url"]


@pytest.mark.parametrize(
    "query",
    [
        {"page": True},
        {"page": -1},
        {"page": 101},
        {"source": "https://outside.test"},
        {"notice_id": "../42"},
        {"notice_id": "42", "keyword": "foo"},
        {"keyword": "x" * 121},
        {"exam_programme": "BBA", "source": "business"},
        {"exam_programme": "MBA", "notice_id": "42"},
    ],
)
def test_invalid_queries_never_make_requests(query):
    transport, seen = _mock()
    with pytest.raises(AppError):
        notices.search_campus_notices(**query, transport=transport)
    assert not seen


def test_other_section_or_unknown_id_never_followed():
    extra = """<div class="title">
       <a href="https://sao.cityu.edu.mo/list-16/11">另一個欄目</a>
       <a href="https://sao.cityu.edu.mo/list-18/%2e%2e/logout">錯誤</a>
       <a href="https://example.test/12">外站</a>
    </div>"""
    transport, seen = _mock(_index(extra=extra), _index(extra=extra))
    result = notices.search_campus_notices(transport=transport, keyword="沒有命中")
    assert result["skipped"] == 3 and result["scanned"] == 1 and result["count"] == 0
    with pytest.raises(AppError) as exc:
        notices.search_campus_notices(notice_id="11", transport=transport)
    assert exc.value.code == "notice_not_found"
    assert seen == [_SAO, _SAO]


def test_mismatch_empty_and_pagination_are_not_interchangeable():
    out_of_range = _index().replace('<li class="active">1</li>', "")
    transport, _ = _mock(_index(), _article("text", "changed"), _index(), "<html>login</html>", out_of_range)
    with pytest.raises(AppError) as exc:
        notices.search_campus_notices(notice_id="42", transport=transport)
    assert exc.value.code == "notice_content_mismatch"
    with pytest.raises(AppError) as exc:
        notices.search_campus_notices(page=2, transport=transport)
    assert exc.value.code == "notice_page_mismatch"
    with pytest.raises(AppError) as exc:
        notices.search_campus_notices(transport=transport)
    assert exc.value.code == "unexpected_upstream_schema"
    out = notices.search_campus_notices(page=4, transport=transport)
    assert out["out_of_range"] and not out["notices"] and not out["has_next_page"]


def test_missing_rows_are_visible_and_last_page_ignores_disabled_next_button():
    html = _index(page=3).replace("顯示 1 - 1 個", "顯示 21 - 23 個")
    transport, _ = _mock(html)
    out = notices.search_campus_notices(page=3, transport=transport)
    assert out["skipped"] == 2 and out["scanned"] == 1 and not out["has_next_page"]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"location": "https://example.test"}),
        httpx.Response(429),
        httpx.Response(403),
        httpx.Response(200, content=b"x" * (1024**2 + 1)),
        httpx.Response(200, content=b"\xff"),
    ],
)
def test_refusal_redirect_invalid_encoding_and_size_guard(response):
    transport, seen = _mock(response)
    with pytest.raises(AppError):
        notices.search_campus_notices(transport=transport)
    assert seen == [_SAO]


def test_one_retry_for_transient_reads_and_opaque_error():
    timeout = httpx.ReadTimeout("do not echo")
    transport, seen = _mock(timeout, _index(), timeout, timeout)
    assert notices.search_campus_notices(transport=transport)["count"] == 1
    with pytest.raises(AppError) as exc:
        notices.search_campus_notices(transport=transport)
    assert len(seen) == 4 and "do not echo" not in str(exc.value)


def test_business_requires_a_unique_local_exam_link_and_preserves_notice_on_parser_error():
    title = "2030-2031學年第二學期期末考試時間表"
    link = (
        '<a href="/uploads/ueditor/file/20310201/1234567890.pdf">2030-2031學年第二學期BBA期末考試表.pdf</a>'
    )
    query = {"source": "business", "notice_id": "42", "exam_programme": "BBA"}
    index = _index(_BUSINESS, title)
    transport, seen = _mock(index, _article(link + link.replace("7890", "7891"), title))
    result = notices.search_campus_notices(transport=transport, **query)
    assert result["exam_schedule"]["reason"] == "no_unique_exam_attachment" and len(seen) == 2
    transport, seen = _mock(index, _article(link, title), httpx.Response(200, content=b"not a PDF"))
    result = notices.search_campus_notices(transport=transport, **query)
    assert result["notices"][0]["title"] == title
    assert result["exam_schedule"]["reason"] == "exam_layout_unverified"
    assert result["exam_schedule"]["status"] == "unverified" and len(seen) == 3


@pytest.mark.parametrize(
    ("when", "start", "end", "expected", "uncertain"),
    [
        ("2030/12/11", "2030-12-11", "2030-12-11", 1, 0),
        ("2030/12/11", "2030-12-12", "2031-01-01", 0, 0),
        ("", "2030-01-01", "", 0, 1),
        ('<b class="year">2030</b><b class="month">12</b>', "2030-01-01", "2030-12-31", 1, 0),
        ('<b class="year">2030</b><b class="month">12</b>', "2030-01-01", "2030-12-23", 0, 1),
        ('<b class="year">2030</b><b class="month">12</b>', "2031-01-01", "", 0, 0),
    ],
)
def test_local_filters_separate_uncertain_dates_and_never_send_interests(when, start, end, expected, uncertain):
    transport, seen = _mock(_index(when=when))
    result = notices.search_campus_notices(
        transport=transport,
        interests=["请假", "Example"],
        keyword="宿舍",
        category="housing",
        published_from=start,
        published_until=end,
    )
    assert seen == [_SAO]
    assert result["count"] == expected
    assert len(result["filter_scope"]["unverified_publication_dates"]) == uncertain
    assert "Example" not in json.dumps(result)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"category": "unknown"},
        {"published_from": "2030-02-29"},
        {"published_until": "20301211"},
        {"published_from": "2030-12-11", "published_until": "2030-12-10"},
        {"interests": [" "]},
        {"interests": ["x"] * 11},
        {"notice_id": "42", "category": "exam"},
    ],
)
def test_invalid_notice_filters_stop_before_network(kwargs):
    transport, seen = _mock()
    with pytest.raises(AppError):
        notices.search_campus_notices(transport=transport, **kwargs)
    assert not seen
