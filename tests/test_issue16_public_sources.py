"""Regression tests for Issue #16 public library, calendar, and registry sources."""

from __future__ import annotations

from urllib.parse import quote

import httpx
import pytest

from cityu_tronclass_mcp import calendar_public
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_public import (
    get_library_hours,
    parse_library_announcements_html,
    parse_library_hours_html,
)
from cityu_tronclass_mcp.registry_public import (
    list_registry_forms,
    parse_registry_forms_html,
    parse_registry_post,
)


def test_lib01_spaced_times_weekday_colons_and_schedule_colons_do_not_merge_branches() -> None:
    html = """
    <div class="enter-content">
      <p>氹仔校區圖書館 08 : 30 - 21 : 00</p>
      <p>金龍校區圖書館 星期一：09 : 00 - 18 : 30</p>
      <p>學習共享空間（氹仔校區） 每日：08 : 30 - 22 : 00</p>
      <p>研究生圖書資訊服務中心（金龍校區） 星期一：09 : 00 - 18 : 30 星期二：09 : 00 - 17 : 00</p>
      <p>星期三 閉館</p>
      <p>圖書館（氹仔校區）：8 : 30 - 21 : 00</p>
    </div>
    """

    parsed = parse_library_hours_html(html)

    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "08 : 30 - 21 : 00",
        },
        {
            "location": "金龍校區圖書館",
            "schedule": "星期一：09 : 00 - 18 : 30",
        },
        {
            "location": "學習共享空間（氹仔校區）",
            "schedule": "每日：08 : 30 - 22 : 00",
        },
        {
            "location": "研究生圖書資訊服務中心（金龍校區）",
            "schedule": (
                "星期一：09 : 00 - 18 : 30 星期二：09 : 00 - 17 : 00 星期三 閉館"
            ),
        },
        {
            "location": "圖書館（氹仔校區）",
            "schedule": "8 : 30 - 21 : 00",
        },
    ]


def test_lib01_table_rows_keep_spaced_times_and_weekday_labels() -> None:
    html = """
    <div class="enter-content">
      <table>
        <tr><td>氹仔校區圖書館 星期一：8 : 30 - 21 : 00</td></tr>
        <tr><td>金龍校區圖書館 每日：9 : 00 - 18 : 30</td></tr>
      </table>
    </div>
    """

    parsed = parse_library_hours_html(html)

    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一：8 : 30 - 21 : 00",
        },
        {
            "location": "金龍校區圖書館",
            "schedule": "每日：9 : 00 - 18 : 30",
        },
    ]


def test_lib02_explicit_title_overrides_richer_filename_and_recomputes_metadata() -> None:
    encoded_name = quote("2025-26校曆-夜間四段制.pdf")
    pdf_url = f"https://www.cityu.edu.mo/wp-content/uploads/2025/09/{encoded_name}"
    html = f"""
    <html><body>
      <a href="{pdf_url}"><img src="/icon-pdf.svg" alt="" /></a>
      <a href="{pdf_url}">2026-2027 夜間四段制</a>
      <a href="{pdf_url}"><img src="/icon-pdf-2.svg" alt="" /></a>
    </body></html>
    """

    entries = calendar_public.parse_calendar_index_html(html)

    assert len(entries) == 1
    entry = entries[0]
    assert entry.title == "2026-2027 夜間四段制"
    assert entry.academic_year == "2026-2027"
    assert entry.track == "evening_4_term"
    assert entry.pdf_url == pdf_url
    assert (
        calendar_public._select_calendar(
            entries, academic_year="2026-2027", track="evening_4_term"
        ).pdf_url
        == pdf_url
    )


def test_lib02_explicit_titles_use_score_priority_without_filename_fallback_regression() -> None:
    pdf_url = "https://www.cityu.edu.mo/wp-content/uploads/2026/04/2026-2027_calendar.pdf"
    html = f"""
    <html><body>
      <a href="{pdf_url}"><img src="/icon-pdf.svg" alt="" /></a>
      <a href="{pdf_url}">下載</a>
      <a href="{pdf_url}">2026-2027 夜間四段制</a>
      <a href="{pdf_url}">下載</a>
    </body></html>
    """

    entries = calendar_public.parse_calendar_index_html(html)

    assert len(entries) == 1
    assert entries[0].title == "2026-2027 夜間四段制"
    assert entries[0].academic_year == "2026-2027"
    assert entries[0].track == "evening_4_term"


def test_lib04_library_announcements_skip_malformed_links_and_keep_valid_items() -> None:
    html = """
    <html><body>
      <div>2026/11/25 <a href="/announcement/328.html">正常公告</a></div>
      <div><a href="https://[invalid]/announcement/998.html">壞連結</a></div>
      <div><a href="https://lib.cityu.edu.mo:bad/announcement/997.html">壞埠連結</a></div>
      <div><a href="https://evil.example.com/announcement/999.html">外部連結</a></div>
    </body></html>
    """

    items = parse_library_announcements_html(html)

    assert [item["announcement_id"] for item in items] == [328]


def test_lib04_calendar_index_skips_malformed_links_and_keeps_valid_items() -> None:
    encoded_name = quote("2026-2027校曆.pdf")
    html = f"""
    <html><body>
      <a href="https://[invalid]/2026-2027.pdf">2026-2027 校曆</a>
      <a href="https://www.cityu.edu.mo:bad/2026-2027.pdf">2026-2027 校曆</a>
      <a href="https://www.cityu.edu.mo/uploads/2025-26.pdf">2025-2026 校曆</a>
      <a href="https://www.cityu.edu.mo/uploads/{encoded_name}">2026-2027 校曆</a>
    </body></html>
    """

    entries = calendar_public.parse_calendar_index_html(html)

    assert {entry.academic_year for entry in entries} == {"2025-2026", "2026-2027"}
    assert {entry.title for entry in entries} == {"2025-2026 校曆", "2026-2027 校曆"}


def test_lib04_registry_forms_and_post_attachments_skip_malformed_links() -> None:
    html = """
    <html><body>
      <a href="https://[invalid]/bad.pdf">壞連結</a>
      <a href="https://registry.cityu.edu.mo:bad/bad.pdf">壞埠連結</a>
      <a href="/wp-content/uploads/%E7%B7%A9%E8%80%83.pdf">緩考申請表</a>
      <a href="https://registry.cityu.edu.mo/wp-content/uploads/appeal.pdf">成績覆核申請表</a>
    </body></html>
    """

    forms = parse_registry_forms_html(html)
    assert [form["title"] for form in forms] == ["緩考申請表", "成績覆核申請表"]

    parsed = parse_registry_post(
        {
            "id": 100,
            "link": "https://registry.cityu.edu.mo/2026/11/25/notice/",
            "content": {"rendered": html},
        }
    )
    assert [item["title"] for item in parsed["attachments"]] == ["緩考申請表", "成績覆核申請表"]


def test_lib05_library_malformed_redirect_url_raises_controlled_error() -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(302, headers={"Location": "https://[invalid]/next"})
    )

    with pytest.raises(AppError) as exc_info:
        get_library_hours(transport=transport)

    assert exc_info.value.code == "invalid_redirect"


def test_lib05_calendar_malformed_redirect_port_raises_controlled_error() -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            302,
            headers={"Location": "https://www.cityu.edu.mo:bad/2026-2027.pdf"},
        )
    )

    with pytest.raises(AppError) as exc_info:
        calendar_public.fetch_calendar_index(transport=transport)

    assert exc_info.value.code == "invalid_redirect"


def test_lib05_registry_malformed_redirect_url_raises_controlled_error() -> None:
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(302, headers={"Location": "https://[invalid]/next"})
    )

    with pytest.raises(AppError) as exc_info:
        list_registry_forms(transport=transport)

    assert exc_info.value.code == "invalid_redirect"


@pytest.mark.parametrize(
    ("raw_id", "expected"),
    [
        (9344, 9344),
        ("9344", 9344),
        (None, 0),
        ("", 0),
        ("not-a-number", 0),
        (True, 0),
        (False, 0),
        ([], 0),
        ({}, 0),
        ({"nested": 1}, 0),
    ],
)
def test_lib07_parse_registry_post_id_handles_bad_values(raw_id: object, expected: int) -> None:
    parsed = parse_registry_post(
        {
            "id": raw_id,
            "link": "https://registry.cityu.edu.mo/2026/11/25/notice/",
        }
    )

    assert parsed["id"] == expected


def test_lib01_english_weekday_abbreviations_are_supported() -> None:
    parsed = parse_library_hours_html(
        """
        <div class="enter-content">
          <p>氹仔校區圖書館 Mon:08:30-21:00</p>
          <p>金龍校區圖書館 Sun:10:00-18:00</p>
        </div>
        """
    )
    assert parsed["branches"] == [
        {"location": "氹仔校區圖書館", "schedule": "Mon:08:30-21:00"},
        {"location": "金龍校區圖書館", "schedule": "Sun:10:00-18:00"},
    ]
