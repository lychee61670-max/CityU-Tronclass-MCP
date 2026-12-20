"""Offline tests for TronClass courseware download, host guard, and text extraction."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.materials import download_and_read_upload, extract_document_text
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def test_extract_pptx_docx_and_txt(tmp_path: Path) -> None:
    docx = pytest.importorskip("docx")
    pp = pytest.importorskip("pptx")
    Presentation = pp.Presentation
    pptx_path = tmp_path / "lecture1.pptx"
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Monetary Policy"
    slide.placeholders[1].text = "Interest rate channel"
    slide.notes_slide.notes_text_frame.text = "Explain Taylor rule"
    prs.save(str(pptx_path))

    pptx_text, pptx_meta = extract_document_text(pptx_path)
    assert pptx_meta["format"] == "pptx"
    assert pptx_meta["total_slides"] == 1
    assert "Monetary Policy" in pptx_text
    assert "Explain Taylor rule" in pptx_text

    docx_path = tmp_path / "syllabus.docx"
    doc = docx.Document()
    doc.add_heading("Course Syllabus", level=1)
    doc.add_paragraph("Midterm counts for 30%.")
    table = doc.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Week 1"
    table.rows[0].cells[1].text = "Introduction"
    doc.save(str(docx_path))

    docx_text, docx_meta = extract_document_text(docx_path)
    assert docx_meta["format"] == "docx"
    assert "Midterm counts for 30%." in docx_text
    assert "Week 1 | Introduction" in docx_text

    txt_path = tmp_path / "notes.txt"
    txt_path.write_text("Line 1\nLine 2", encoding="utf-8")
    txt_content, txt_meta = extract_document_text(txt_path)
    assert txt_meta["format"] == "txt"
    assert "Line 2" in txt_content


def test_download_and_read_upload_cookieless_redirect_and_host_guard(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-secret", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Handouts",
                            "uploads": [
                                {"id": 10, "name": "handout.txt", "allow_download": True},
                                {"id": 99, "name": "evil.txt", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/10/blob":
            return httpx.Response(302, headers={"Location": "https://tcmedia.cityu.edu.mo/signed/handout.txt"})
        if request.url.path == "/api/uploads/99/blob":
            return httpx.Response(302, headers={"Location": "https://evil.example.com/payload.txt"})
        return httpx.Response(404)

    def media_handler(request: httpx.Request) -> httpx.Response:
        assert "cookie" not in {k.lower() for k in request.headers}
        return httpx.Response(
            200,
            content=b"ABCDEFGHIJ0123456789",
            headers={"Content-Disposition": 'attachment; filename="handout.txt"'},
        )

    http_client = TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(tc_handler))
    media_transport = httpx.MockTransport(media_handler)

    res1 = download_and_read_upload(
        vault,
        10,
        course_id=50,
        offset=0,
        max_chars=10,
        http_client=http_client,
        media_transport=media_transport,
    )
    assert res1["ok"] is True
    assert res1["from_cache"] is False
    assert res1["text"] == "ABCDEFGHIJ"
    assert res1["has_more"] is True
    assert res1["next_offset"] == 10

    # Second read re-checks the current allow_download policy but reuses the cached blob/text.
    res2 = download_and_read_upload(
        vault,
        10,
        course_id=50,
        offset=10,
        max_chars=10,
        http_client=http_client,
        media_transport=media_transport,
    )
    assert res2["from_cache"] is True
    assert res2["text"] == "0123456789"
    assert res2["has_more"] is False

    with pytest.raises(AppError) as exc_info:
        download_and_read_upload(
            vault,
            99,
            course_id=50,
            http_client=http_client,
            media_transport=media_transport,
        )
    assert exc_info.value.code == "disallowed_media_host"
