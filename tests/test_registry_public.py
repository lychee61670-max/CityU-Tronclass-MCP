"""Offline tests for CityU Macau Registry (教務處) notices and forms."""

from __future__ import annotations

import httpx
import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.registry_public import (
    get_registry_notice_detail,
    list_registry_forms,
    list_registry_notices,
    parse_registry_forms_html,
)

SAMPLE_POST = {
    "id": 9344,
    "date": "2026-11-09T12:41:47",
    "modified": "2026-11-10T10:33:14",
    "link": "https://registry.cityu.edu.mo/2026/11/09/elementor-9344/",
    "categories": [22],
    "title": {"rendered": "2026/2027學年第二學期&#8211;選科指引"},
    "excerpt": {"rendered": "<p>選科時間安排與注意事項。</p>"},
    "content": {
        "rendered": (
            '<p>請下載<a href="/wp-content/uploads/guide.pdf">選科時間表 PDF</a></p>'
            '<p><a href="https://evil.example.com/phish.pdf">外部連結應忽略</a></p>'
        )
    },
}

SAMPLE_FORMS_HTML = """
<html><body>
  <a href="/wp-content/uploads/sites/5/2025/12/defer.pdf">緩考申請表</a>
  <a href="/wp-content/uploads/sites/5/2025/12/appeal.pdf">成績覆核申請表</a>
  <a href="/about/">普通頁面連結</a>
  <a href="https://evil.example.com/fake.pdf">外部假表格</a>
</body></html>
"""


def test_list_registry_notices_and_out_of_range_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/wp-json/wp/v2/posts":
            if request.url.params.get("page") == "99":
                return httpx.Response(400, json={"code": "rest_post_invalid_page_number"})
            assert request.url.params.get("categories") == "22"
            return httpx.Response(
                200,
                json=[SAMPLE_POST],
                headers={"X-WP-Total": "64", "X-WP-TotalPages": "7"},
            )
        if request.url.path == "/wp-json/wp/v2/posts/9344":
            return httpx.Response(200, json=SAMPLE_POST)
        if request.url.path == "/wp-json/wp/v2/posts/404":
            return httpx.Response(404, json={"code": "rest_post_invalid_id"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    res = list_registry_notices(keyword="選科", language="zh", page=1, transport=transport)
    assert res["ok"] is True
    assert res["total"] == 64
    assert res["total_pages"] == 7
    assert res["notices"][0]["id"] == 9344
    assert res["notices"][0]["attachments"] == [
        {
            "title": "選科時間表 PDF",
            "file_type": "pdf",
            "url": "https://registry.cityu.edu.mo/wp-content/uploads/guide.pdf",
        }
    ]

    empty_page = list_registry_notices(page=99, transport=transport)
    assert empty_page["ok"] is True
    assert empty_page["notices"] == []

    detail = get_registry_notice_detail(9344, transport=transport)
    assert "請下載" in detail["notice"]["content_text"]

    with pytest.raises(AppError) as missing:
        get_registry_notice_detail(404, transport=transport)
    assert missing.value.code == "notice_not_found"

    with pytest.raises(AppError) as bad_lang:
        list_registry_notices(language="fr", transport=transport)
    assert bad_lang.value.code == "invalid_language"


def test_parse_registry_forms_filters_domain_and_keyword() -> None:
    forms = parse_registry_forms_html(SAMPLE_FORMS_HTML)
    assert len(forms) == 2
    assert [f["title"] for f in forms] == ["緩考申請表", "成績覆核申請表"]

    filtered = parse_registry_forms_html(SAMPLE_FORMS_HTML, keyword="緩考")
    assert len(filtered) == 1
    assert filtered[0]["file_type"] == "pdf"

    def form_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=SAMPLE_FORMS_HTML)

    res = list_registry_forms(keyword="覆核", transport=httpx.MockTransport(form_handler))
    assert res["ok"] is True
    assert res["count"] == 1
    assert res["forms"][0]["title"] == "成績覆核申請表"
