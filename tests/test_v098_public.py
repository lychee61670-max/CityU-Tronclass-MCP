"""Regression tests for public links and nested library hours."""

import pytest

from cityu_tronclass_mcp.library_public import (
    parse_library_announcements_html,
    parse_library_hours_html,
)
from cityu_tronclass_mcp.registry_public import parse_registry_forms_html, parse_registry_post


def test_announcement_links_validate_authority_before_deduplication() -> None:
    html = """
        <a href="https://example.org@lib.cityu.edu.mo/announcement/11.html">Bad userinfo</a>
        <a href="//lib.cityu.edu.mo:8443/announcement/12.html">Bad port</a>
        <a href="https://cityumo.primo.exlibrisgroup.com/announcement/13.html">Catalog</a>
        <a href="/announcement/11.html">Notice</a>
        <a href="https://lib.cityu.edu.mo:443/announcement/12.html">Update</a>
    """
    entries = parse_library_announcements_html(html)
    assert [(item["title"], item["url"]) for item in entries] == [
        ("Notice", "https://lib.cityu.edu.mo/announcement/11.html"),
        ("Update", "https://lib.cityu.edu.mo:443/announcement/12.html"),
    ]


def test_registry_forms_and_notice_attachments_validate_authority() -> None:
    html = """
        <a href="https://fixture-user:fixture-only@registry.cityu.edu.mo/bad.pdf">Bad userinfo</a>
        <a href="//@registry.cityu.edu.mo/bad.pdf">Empty userinfo</a>
        <a href="https://registry.cityu.edu.mo:8443/bad.docx">Bad port</a>
        <a href="/application.pdf">Application</a>
        <a href="https://registry.cityu.edu.mo:443/file.xlsx?v=2">Sheet</a>
    """
    forms = parse_registry_forms_html(html)
    post = parse_registry_post({"content": {"rendered": html}})
    assert [form["url"] for form in forms] == [
        "https://registry.cityu.edu.mo/application.pdf",
        "https://registry.cityu.edu.mo:443/file.xlsx?v=2",
    ]
    assert post["attachments"] == forms


@pytest.mark.parametrize("tag", ["div", "section", "h1", "h2", "h5", "h6"])
def test_nested_list_wrappers_keep_hours_with_their_branch(tag: str) -> None:
    html = f"""
        <main><ul>
          <li>氹仔校區圖書館<ul><li>每日 08:00</li></ul></li>
          <li>
            <{tag}><strong>金龍</strong>校區圖書館</{tag}>
            <script>錯誤校區</script>
            <nav>首頁</nav><footer>頁尾</footer>
            <div><ul><li>每日 10:00</li></ul></div>
          </li>
        </ul></main>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == ["氹仔校區圖書館", "每日 08:00", "金龍校區圖書館", "每日 10:00"]
    assert parsed["branches"] == [
        {"location": "氹仔校區圖書館", "schedule": "每日 08:00"},
        {"location": "金龍校區圖書館", "schedule": "每日 10:00"},
    ]


def test_wrapped_heading_separates_direct_and_nested_schedule_text() -> None:
    parsed = parse_library_hours_html(
        "<main><ul><li><div>金龍校區圖書館</div>平日 09:00"
        "<ul><li>星期日 閉館</li></ul></li></ul></main>"
    )
    assert parsed["branches"] == [
        {"location": "金龍校區圖書館", "schedule": "平日 09:00 星期日 閉館"}
    ]
