"""Regression tests for Issue #14 BUG-08: dotted titles misread as file extensions."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from cityu_tronclass_mcp import config, materials
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _make_pdf(text: str = "BUG-08 PDF content") -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    font_ref = writer._add_object(font)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode("latin-1"))
    page[NameObject("/Contents")] = writer._add_object(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _seed_vault(vault: SessionVault) -> None:
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-secret", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("1. Syllabus", ""),
        ("1.Syllabus", ""),
        ("1.  Syllabus", ""),
        ("Week 1. Introduction", ""),
        ("Lecture.Notes", ""),
        ("file.custom", ""),
        ("file.", ""),
        (".hidden", ""),
        ("123.456", ""),
        ("1. Syllabus.pdf", ".pdf"),
        ("NOTES.PDF", ".pdf"),
        ("syllabus.docx", ".docx"),
        ("lecture1.pptx", ".pptx"),
        ("notes.txt", ".txt"),
        ("archive.tar.gz", ".gz"),
    ],
)
def test_bug08_filename_extension_requires_known_suffix(name: str, expected: str) -> None:
    assert materials._filename_extension(name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("1. Syllabus", None),
        ("1.Syllabus", None),
        ("extensionless", None),
        ("notes.pdf", True),
        ("syllabus.docx", False),
        ("lecture1.pptx", False),
        ("notes.txt", False),
    ],
)
def test_bug08_pdf_expectation_ignores_dotted_titles(name: str, expected: bool | None) -> None:
    assert materials._expect_pdf_for_filename(name) is expected


def test_bug08_complete_extension_restores_pdf_for_dotted_title() -> None:
    headers = {"content-type": "application/pdf"}
    assert (
        materials._complete_filename_extension(
            "1. Syllabus", headers, "https://tcmedia.cityu.edu.mo/signed/blob"
        )
        == "1. Syllabus.pdf"
    )
    assert (
        materials._complete_filename_extension(
            "1.Syllabus", headers, "https://tcmedia.cityu.edu.mo/signed/blob"
        )
        == "1.Syllabus.pdf"
    )
    assert (
        materials._complete_filename_extension(
            "1. Syllabus",
            {"content-disposition": 'attachment; filename="1. Syllabus.pdf"'},
            "https://tcmedia.cityu.edu.mo/signed/blob",
        )
        == "1. Syllabus.pdf"
    )
    assert (
        materials._complete_filename_extension(
            "handout.docx", headers, "https://tcmedia.cityu.edu.mo/signed/blob"
        )
        == "handout.docx"
    )


def test_bug08_download_and_read_upload_extracts_dotted_title_pdf(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _make_pdf("BUG-08 dotted title PDF")

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Week 1",
                            "uploads": [
                                {"id": 401, "name": "1. Syllabus", "allow_download": True}
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/401/blob":
            return httpx.Response(200, content=pdf_bytes, headers={"Content-Type": "application/pdf"})
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    result = materials.download_and_read_upload(vault, 401, course_id=50, http_client=client)
    assert result["filename"] == "1. Syllabus.pdf"
    assert result["format"] == "pdf"
    assert result["meta"]["supported_text"] is True
    assert "BUG-08 dotted title PDF" in result["text"]
    cache_dir = config.resolve_paths().materials_cache_dir
    assert (cache_dir / "upload_401.pdf").is_file()
    assert not list(cache_dir.glob("upload_401.bin"))

    cached = materials.download_and_read_upload(vault, 401, course_id=50, http_client=client)
    assert cached["from_cache"] is True
    assert cached["filename"] == "1. Syllabus.pdf"
    assert cached["format"] == "pdf"


def test_bug08_materials_rejects_html_denied_with_pdf_content_type_for_dotted_title(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Week 1",
                            "uploads": [
                                {"id": 402, "name": "1. Syllabus", "allow_download": True}
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/402/blob":
            return httpx.Response(
                200,
                content=b"<html><body>Access Denied</body></html>",
                headers={"Content-Type": "application/pdf"},
            )
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    with pytest.raises(AppError) as exc_info:
        materials.download_and_read_upload(vault, 402, course_id=50, http_client=client)
    assert exc_info.value.code == "not_authenticated"
    cache_dir = config.resolve_paths().materials_cache_dir
    assert not list(cache_dir.glob("upload_402.*"))


def test_bug08_external_broker_rejects_html_denied_for_dotted_title_and_infers_pdf(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _make_pdf("BUG-08 external PDF")
    state = {
        "response": httpx.Response(
            200,
            content=b"<html><body>Access Denied</body></html>",
            headers={"Content-Type": "application/pdf"},
        )
    }

    http_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    broker = DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
    )
    broker.media_transport = httpx.MockTransport(lambda _request: state["response"])
    try:
        link = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/download?sig=1",
            filename="1. Syllabus",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=False,
        )
        token = urlparse(link["download_url"]).path.rsplit("/", 1)[-1]
        with pytest.raises(AppError) as exc_info:
            broker.consume_and_prepare(token)
        assert exc_info.value.code == "not_authenticated"
        assert not list(tmp_path.glob(".agent_ext_*.part"))

        state["response"] = httpx.Response(
            200,
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )
        link2 = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/download?sig=2",
            filename="1. Syllabus",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=False,
        )
        token2 = urlparse(link2["download_url"]).path.rsplit("/", 1)[-1]
        prepared = broker.consume_and_prepare(token2)
        try:
            assert prepared.filename == "1. Syllabus.pdf"
            assert prepared.path.read_bytes() == pdf_bytes
        finally:
            prepared.path.unlink(missing_ok=True)
    finally:
        broker.close()
