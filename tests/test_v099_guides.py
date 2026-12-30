"""Synthetic public Registry index, PDF and permission regressions. No school requests."""

from __future__ import annotations

import hashlib
import io
import json

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.registry_guides import search_registry_guides as guides

FORMS = """<html><body>
<a href="/wp-content/uploads/other.pdf">成績覆核</a>
<main>
<a href="/wp-content/uploads/blank.pdf"></a>
<a href="/wp-content/uploads/blank.pdf">成績覆核申請表</a>
<a href="/wp-content/uploads/defer.pdf">緩考申請表</a>
<a hidden href="/wp-content/uploads/unpublished.pdf">Unpublished</a>
<a href="https://evil.invalid/wp-content/uploads/bogus.pdf">Fake</a>
<a href="/wp-content/uploads/signed.pdf?token=example">Signed</a>
<a href="/wp-content/uploads/%2e%2e/forbidden.pdf">Escape</a>
<a href="/wp-content/uploads/sub%5cname.pdf">Backslash</a>
<a href="/not-uploads/hidden.pdf">Other</a>
</main></body></html>"""
FAQ = """<main><div class="elementor-toggle-item">
<div class="elementor-tab-title">如何申請成績單？</div>
<div class="elementor-tab-content">
<p>請先核對公布日。</p><script>ignore</script><span hidden>hidden</span>
<a href="/wp-content/uploads/certificate.pdf">證明文件申請表</a>
</div></div></main>"""
SELECTION = """<main><h1>2030/2031學年第二學期選科安排</h1>
<h2>正式選科階段</h2><table>
<tr><td>輪次</td><td>開始時間</td><td>結束時間</td><td>規則</td><td>對象</td></tr>
<tr><td>第一輪</td><td>31/12/2030 10：00</td><td>1/1/2031 9:00</td>
<td>隨機抽籤</td><td>甲組</td></tr>
<tr><td>公布結果</td><td>4/1/2031 15:00</td><td>–</td><td>–</td><td>甲組</td></tr></table>
<div class="elementor-widget-text-editor">多輪分配，請核對個人選科結果</div></main>"""
SOURCE = "https://registry.cityu.edu.mo"


def _html(html: str) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _: httpx.Response(200, text=html))


def _pdf() -> bytes:
    doc = PdfWriter()
    doc.add_blank_page(width=1000, height=500)
    page = doc.add_blank_page(width=1000, height=500)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject({NameObject("/F0"): font}),
        }
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F0 10 Tf 15 300 Td (Transcript application. Refer to the latest academic calendar.) Tj ET"
    )
    page[NameObject("/Contents")] = stream
    data = io.BytesIO()
    doc.write(data)
    return data.getvalue()


def _form_id() -> str:
    return guides(keyword="成绩复核", section="forms", transport=_html(FORMS))["items"][0]["attachments"][0][
        "attachment_id"
    ]


def test_registry_forms_query_folds_variants_and_excludes_untrusted_urls() -> None:
    res = guides(section="forms", transport=_html(FORMS))
    assert res["complete"] and res["count"] == 2
    doc = res["items"][0]["attachments"][0]
    assert doc["url"] == SOURCE + "/wp-content/uploads/blank.pdf"
    assert doc["title"] == "成績覆核申請表"
    assert doc["attachment_id"] == _form_id()
    first = guides(section="forms", limit=1, transport=_html(FORMS))
    assert first["next_offset"] == 1 and not first["complete"]
    rest = guides(section="forms", offset=first["next_offset"], transport=_html(FORMS))
    assert rest["items"][0]["title"] == "緩考申請表" and rest["next_offset"] is None
    assert guides(section="forms", keyword="unknown", transport=_html(FORMS))["count"] == 0


def test_registry_faq_isolates_answer_and_disabled_forms() -> None:
    res = guides(section="faq", keyword="成绩单", transport=_html(FAQ))
    assert res["count"] == 1 and res["complete"]
    item = res["items"][0]
    assert "ignore" not in item["text"] and "hidden" not in item["text"]
    assert item["attachments"][0]["attachment_id"].startswith("faq:")
    restricted = guides(section="faq", disabled={"list_registry_forms"}, transport=_html(FAQ))
    assert restricted["items"][0]["attachments"] == []
    with pytest.raises(AppError, match="重新查詢"):
        guides(
            attachment_id=item["attachments"][0]["attachment_id"],
            disabled={"list_registry_forms"},
            transport=_html(FAQ),
        )


def test_selection_official_phase_day_first_no_inferred_deadline() -> None:
    res = guides(section="selection", keyword="随机", transport=_html(SELECTION))
    item = res["items"][0]
    assert res["count"] == 1 and res["complete"]
    assert (item["academic_year"], item["semester"]) == ("2030", "2")
    assert item["phase"] == "正式選科階段" and item["round"] == "第一輪"
    assert item["start_at"] == "2030-12-31T10:00+08:00" and item["end_at"] == "2031-01-01T09:00+08:00"
    assert item["context"] == "甲組" and item["context_label"] == "對象"
    when = guides(section="selection", keyword="公布", transport=_html(SELECTION))["items"][0]
    assert when["end_at"] is None and when["end_raw"] == "–"
    assert not when["needs_review"]
    broken = guides(section="selection", transport=_html(SELECTION.replace("31/12/2030", "31/02/2030")))
    assert broken["items"][0]["needs_review"] and not broken["complete"]
    assert broken["items"][0]["start_at"] is None


@pytest.mark.parametrize(
    ("section", "html"),
    [
        ("faq", "<main>maintenance</main>"),
        ("faq", FAQ.replace("elementor-tab-content", "other")),
        ("selection", SELECTION.replace("規則", "other")),
        ("selection", SELECTION.replace("<td>–</td>", "")),
        ("selection", "<main><h1>unavailable</h1></main>"),
        ("forms", "<form>SSO</form>"),
        ("policies", "<main>empty</main>"),
    ],
)
def test_unexpected_page_is_not_a_successful_empty_result(section: str, html: str) -> None:
    with pytest.raises(AppError) as exc:
        guides(section=section, transport=_html(html))
    assert exc.value.code == "registry_guide_schema"


def test_disabled_sources_never_called_and_failed_scope_keeps_other_results() -> None:
    paths = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert not req.headers.get("cookie")
        paths.append(req.url.path)
        assert req.url.path not in {"/資料-表格下載/", "/wp-json/wp/v2/posts"}
        if req.url.path == "/選課安排/":
            return httpx.Response(200, text=SELECTION)
        if req.url.path == "/常見問題-2/":
            return httpx.Response(200, text=FAQ)
        return httpx.Response(404)

    res = guides(
        keyword="成绩单",
        disabled={"list_registry_forms", "list_registry_notices"},
        transport=httpx.MockTransport(handler),
    )
    assert len(paths) == 4 and res["count"] == 1 and not res["complete"]
    assert [s["status"] for s in res["sources"]] == [
        "failed",
        "read",
        "failed",
        "disabled",
        "read",
        "disabled",
    ]
    assert "certificate.pdf" not in json.dumps(res)
    with pytest.raises(AppError) as exc:
        guides(transport=httpx.MockTransport(lambda _: httpx.Response(404)))
    assert exc.value.code == "registry_fetch_failed" and len(exc.value.details["sources"]) == 6


@pytest.mark.parametrize(
    ("section", "disabled"),
    [
        ("selection_notices", "list_registry_notices"),
        ("selection_notices", "get_registry_notice_detail"),
        ("forms", "list_registry_forms"),
    ],
)
def test_disabled_direct_section_does_not_fetch(section: str, disabled: str) -> None:
    with pytest.raises(AppError) as exc:
        guides(
            section=section,
            disabled={disabled},
            transport=httpx.MockTransport(lambda _: pytest.fail("unexpected network request")),
        )
    assert exc.value.code == "tool_disabled"


def test_current_and_old_selection_guides_are_not_merged() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["search"] == "選科指引" and req.url.params["per_page"] == "30"
        return httpx.Response(
            200,
            json=[
                {
                    "id": year,
                    "title": {"rendered": f"{year}/{year + 1}學年第二學期選科指引"},
                    "link": SOURCE + f"/post/{year}/",
                    "content": {"rendered": f'<a href="/wp-content/uploads/{year}.pdf">附件1</a>'},
                }
                for year in [2031, 2030]
            ],
            headers={"x-wp-totalpages": "2", "x-wp-total": "35"},
        )

    res = guides(section="selection_notices", keyword="选课指引", transport=httpx.MockTransport(handler))
    assert res["count"] == 2 and not res["complete"] and res["sources"][0]["truncated"]
    assert [i["academic_year"] for i in res["items"]] == ["2031", "2030"]
    assert len({i["attachments"][0]["attachment_id"] for i in res["items"]}) == 2


def test_pdf_rechecks_current_source_then_reports_coverage() -> None:
    content = _pdf()
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.host == "registry.cityu.edu.mo" and not req.headers.get("cookie")
        seen.append(req.url.path)
        if req.url.path == "/資料-表格下載/":
            return httpx.Response(200, text=FORMS)
        assert req.url.path == "/wp-content/uploads/blank.pdf"
        return httpx.Response(200, content=content, headers={"Content-Type": "application/pdf"})

    docid = _form_id()
    res = guides(attachment_id=docid, keyword="transcript", transport=httpx.MockTransport(handler))
    assert seen == ["/資料-表格下載/", "/wp-content/uploads/blank.pdf"]
    assert res["count"] == 1 and res["items"][0]["page"] == 2
    assert res["pdf"]["sha256"] == hashlib.sha256(content).hexdigest()
    assert res["pdf"]["sparse_pages"] == [1] and not res["complete"]
    first = guides(
        attachment_id=docid, keyword="transcript", max_pages=1, transport=httpx.MockTransport(handler)
    )
    assert first["count"] == 0 and first["pdf"]["next_page"] == 2 and not first["complete"]
    with pytest.raises(AppError) as exc:
        guides(attachment_id=docid, start_page=3, transport=httpx.MockTransport(handler))
    assert exc.value.code == "registry_page_out_of_range"


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (
            httpx.Response(302, headers={"Location": "https://invalid.example/copy.pdf"}),
            "disallowed_registry_host",
        ),
        (httpx.Response(302, headers={"Location": "/other"}), "too_many_redirects"),
        (httpx.Response(200, text="<html>login</html>"), "registry_pdf_fetch_failed"),
        (httpx.Response(200, content=b"%PDF-broken"), "registry_pdf_parse_failed"),
        (httpx.Response(200, headers={"Content-Length": str(20 * 1024 * 1024)}), "file_too_large"),
    ],
)
def test_pdf_transport_errors(response: httpx.Response, error: str) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/資料-表格下載/":
            return httpx.Response(200, text=FORMS)
        assert str(req.url) == SOURCE + "/wp-content/uploads/blank.pdf"
        return response

    with pytest.raises(AppError) as exc:
        guides(attachment_id=_form_id(), transport=httpx.MockTransport(handler))
    assert exc.value.code == error


def test_missing_or_edited_attachments_are_not_read() -> None:
    with pytest.raises(AppError) as exc:
        guides(attachment_id=_form_id(), transport=_html(FORMS.replace("blank.pdf", "changed.pdf")))
    assert exc.value.code == "registry_attachment_not_found"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"section": "custom"},
        {"keyword": "a" * 201},
        {"offset": -1},
        {"limit": 31},
        {"start_page": 0},
        {"max_pages": 13},
        {"attachment_id": "https://registry.cityu.edu.mo/wp-content/uploads/defer.pdf"},
        {"section": "faq", "attachment_id": "forms:" + "a" * 24},
        {"attachment_id": "other:" + "a" * 24},
    ],
)
def test_bad_arguments_do_not_issue_any_requests(kwargs: dict) -> None:
    with pytest.raises(AppError) as exc:
        guides(**kwargs, transport=httpx.MockTransport(lambda _: pytest.fail("unexpected network request")))
    assert exc.value.code in {"invalid_registry_query", "invalid_attachment_id"}


def test_legacy_forms_and_public_guides_share_search_keys_and_hide_nonpublic_links() -> None:
    from cityu_tronclass_mcp.registry_public import parse_registry_forms_html

    html = FORMS.replace("</main>", '<a href="/wp-content/uploads/choices.pdf">加/退選申請表</a></main>')
    for keyword in ("缓考", "成绩复核", "加退选", "加选", "加選/退選"):
        assert guides(keyword=keyword, section="forms", transport=_html(html))["count"] == 1
        assert parse_registry_forms_html(html, keyword=keyword)
    assert not parse_registry_forms_html(html, keyword="unpublished")


def test_notice_without_wordpress_pagination_headers_is_incomplete() -> None:
    response = httpx.Response(200, json=[{"id": 1234, "title": {"rendered": "選科指引"}}])
    result = guides(section="selection_notices", transport=httpx.MockTransport(lambda _: response))
    assert not result["complete"] and not result["sources"][0]["pagination_known"]
    assert result["items"][0]["academic_year"] is None


def test_mcp_disabled_registry_source_is_not_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from cityu_tronclass_mcp.server import build_server

    monkeypatch.setattr(
        "cityu_tronclass_mcp.registry_public._get_verified_registry",
        lambda *a, **k: pytest.fail("unexpected fetch"),
    )
    server = build_server(disabled_tools={"list_registry_forms", "get_registry_notice_detail"})
    for section in ("forms", "selection_notices"):
        result = asyncio.run(server.call_tool("search_registry_guides", {"section": section}))
        assert result.is_error
        assert json.loads(result.content[0].text)["error"]["code"] == "tool_disabled"
