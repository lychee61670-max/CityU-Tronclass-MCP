"""Regression tests for Issue #13 P1-10: extensionless/empty-name courseware downloads."""

from __future__ import annotations

import asyncio
import json
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from cityu_tronclass_mcp import config, materials
from cityu_tronclass_mcp.download_links import DownloadLinkBroker, get_download_broker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def _make_pdf(text: str = "P1-10 PDF content") -> bytes:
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


def test_p1_10_extensionless_pdf_redirect_is_validated_inferred_and_extracted(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _make_pdf("P1-10 extensionless PDF")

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
                                {"id": 310, "name": "Week 1 Lecture", "allow_download": True}
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/310/blob":
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/signed/blob-310"},
            )
        return httpx.Response(404)

    def media_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    first = materials.download_and_read_upload(
        vault,
        310,
        course_id=50,
        http_client=client,
        media_transport=httpx.MockTransport(media_handler),
    )
    assert first["filename"] == "Week 1 Lecture.pdf"
    assert first["format"] == "pdf"
    assert "P1-10 extensionless PDF" in first["text"]
    assert first["from_cache"] is False
    cache_dir = config.resolve_paths().materials_cache_dir
    assert (cache_dir / "upload_310.pdf").is_file()
    assert not list(cache_dir.glob("upload_310.bin"))

    second = materials.download_and_read_upload(
        vault,
        310,
        course_id=50,
        http_client=client,
        media_transport=httpx.MockTransport(media_handler),
    )
    assert second["from_cache"] is True
    assert second["filename"] == "Week 1 Lecture.pdf"
    assert "P1-10 extensionless PDF" in second["text"]


def test_p1_10_extensionless_pdf_direct_response_infers_pdf(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _make_pdf("P1-10 direct PDF")

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Slides",
                            "uploads": [
                                {"id": 311, "name": "Week 2 Slides", "allow_download": True},
                                {"id": 317, "name": "", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/311/blob":
            return httpx.Response(
                200,
                content=pdf_bytes,
                headers={"Content-Type": "application/pdf"},
            )
        if request.url.path == "/api/uploads/317/blob":
            return httpx.Response(
                200,
                content=pdf_bytes,
                headers={"Content-Type": "application/pdf"},
            )
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    result = materials.download_and_read_upload(vault, 311, course_id=50, http_client=client)
    assert result["filename"] == "Week 2 Slides.pdf"
    assert result["format"] == "pdf"
    assert "P1-10 direct PDF" in result["text"]
    assert (config.resolve_paths().materials_cache_dir / "upload_311.pdf").is_file()

    empty_name = materials.download_and_read_upload(vault, 317, course_id=50, http_client=client)
    assert empty_name["filename"] == "upload_317.pdf"
    assert empty_name["format"] == "pdf"
    assert "P1-10 direct PDF" in empty_name["text"]


def test_p1_10_extensionless_pdf_magic_is_rejected_without_pdf_header(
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
                            "title": "Files",
                            "uploads": [
                                {"id": 312, "name": "Week 3 Handout", "allow_download": True}
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/312/blob":
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/signed/blob-312"},
            )
        return httpx.Response(404)

    def media_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"this is not a PDF payload",
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": 'attachment; filename="Week 3 Handout.pdf"',
            },
        )

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    with pytest.raises(AppError) as exc_info:
        materials.download_and_read_upload(
            vault,
            312,
            course_id=50,
            http_client=client,
            media_transport=httpx.MockTransport(media_handler),
        )
    assert exc_info.value.code == "download_failed"
    cache_dir = config.resolve_paths().materials_cache_dir
    assert not list(cache_dir.glob("upload_312.*"))


def test_p1_10_extensionless_manifest_and_text_are_not_treated_as_pdf(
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
                            "title": "Files",
                            "uploads": [
                                {"id": 313, "name": "manifest", "allow_download": True},
                                {"id": 314, "name": "Week 4 Notes", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/313/blob":
            return httpx.Response(
                200,
                content=b'{"name": "manifest", "ok": true}',
                headers={"Content-Type": "application/manifest+json"},
            )
        if request.url.path == "/api/uploads/314/blob":
            return httpx.Response(
                200,
                content=b"plain text course notes",
                headers={"Content-Type": "text/plain; charset=utf-8"},
            )
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    manifest = materials.download_and_read_upload(vault, 313, course_id=50, http_client=client)
    assert manifest["filename"] == "manifest.json"
    assert manifest["format"] == "json"
    assert "manifest" in manifest["text"]
    assert (config.resolve_paths().materials_cache_dir / "upload_313.json").is_file()

    notes = materials.download_and_read_upload(vault, 314, course_id=50, http_client=client)
    assert notes["filename"] == "Week 4 Notes.txt"
    assert notes["format"] == "txt"
    assert notes["text"] == "plain text course notes"
    assert (config.resolve_paths().materials_cache_dir / "upload_314.txt").is_file()
    assert not list(config.resolve_paths().materials_cache_dir.glob("upload_31*.pdf"))


def test_p1_10_pdf_suffix_completed_from_final_url_and_content_disposition(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _make_pdf("P1-10 suffix sources")

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Files",
                            "uploads": [
                                {"id": 315, "name": "Week 5 Reading", "allow_download": True},
                                {"id": 316, "name": "Week 6 Reading", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/315/blob":
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/files/Week%205%20Reading.pdf"},
            )
        if request.url.path == "/api/uploads/316/blob":
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/files/blob-316"},
            )
        return httpx.Response(404)

    def media_handler(request: httpx.Request) -> httpx.Response:
        headers = {"Content-Type": "application/octet-stream"}
        if request.url.path.endswith("blob-316"):
            headers["Content-Disposition"] = 'attachment; filename="Week 6 Reading.pdf"'
        return httpx.Response(200, content=pdf_bytes, headers=headers)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    from_url = materials.download_and_read_upload(
        vault,
        315,
        course_id=50,
        http_client=client,
        media_transport=httpx.MockTransport(media_handler),
    )
    assert from_url["filename"] == "Week 5 Reading.pdf"
    assert from_url["format"] == "pdf"
    assert "P1-10 suffix sources" in from_url["text"]

    from_cd = materials.download_and_read_upload(
        vault,
        316,
        course_id=50,
        http_client=client,
        media_transport=httpx.MockTransport(media_handler),
    )
    assert from_cd["filename"] == "Week 6 Reading.pdf"
    assert from_cd["format"] == "pdf"
    assert "P1-10 suffix sources" in from_cd["text"]
    cache_dir = config.resolve_paths().materials_cache_dir
    assert (cache_dir / "upload_315.pdf").is_file()
    assert (cache_dir / "upload_316.pdf").is_file()


def test_p1_10_server_empty_name_fallback_resolves_pdf_extension(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _make_pdf("P1-10 upload fallback")

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Files",
                            "uploads": [{"id": 320, "name": "", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/320/blob":
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/signed/320"},
            )
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    srv = build_server(
        paths=config.resolve_paths(),
        vault=vault,
        http_client=client,
        tronclass=TronClassClient(client),
        download_base_url="http://127.0.0.1:8765",
        allow_local_download_server=False,
    )
    broker = get_download_broker(srv)
    assert broker is not None
    broker.media_transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            content=pdf_bytes,
            headers={"Content-Type": "application/pdf"},
        )
    )
    try:
        issued = asyncio.run(
            srv.call_tool("get_course_file_download_link", {"upload_id": 320, "course_id": 50})
        )
        assert issued.is_error is False
        payload = _tool_payload(issued)
        assert payload is not None
        # The listing/tool fallback name stays unchanged; only the download result gets the suffix.
        assert payload["filename"] == "upload_320"
        token = urlparse(payload["download_url"]).path.rsplit("/", 1)[-1]
        prepared = broker.consume_and_prepare(token)
        try:
            assert prepared.filename == "upload_320.pdf"
            assert prepared.path.read_bytes() == pdf_bytes
        finally:
            prepared.path.unlink(missing_ok=True)
    finally:
        broker.close()


def test_p1_10_external_link_extensionless_pdf_manifest_and_bad_pdf(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _make_pdf("P1-10 external PDF")
    state = {"response": httpx.Response(200, content=pdf_bytes, headers={"Content-Type": "application/pdf"})}

    def http_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    http_client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(http_handler))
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
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret-download?sig=1",
            filename="Graduation Certificate",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=False,
        )
        token = urlparse(link["download_url"]).path.rsplit("/", 1)[-1]
        prepared = broker.consume_and_prepare(token)
        try:
            assert prepared.filename == "Graduation Certificate.pdf"
            assert prepared.path.read_bytes() == pdf_bytes
        finally:
            prepared.path.unlink(missing_ok=True)

        state["response"] = httpx.Response(
            200,
            content=b'{"name": "manifest", "ok": true}',
            headers={"Content-Type": "application/manifest+json"},
        )
        link2 = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret-download?sig=2",
            filename="manifest",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=False,
        )
        token2 = urlparse(link2["download_url"]).path.rsplit("/", 1)[-1]
        prepared2 = broker.consume_and_prepare(token2)
        try:
            assert prepared2.filename == "manifest.json"
            assert prepared2.path.read_bytes().startswith(b'{"name"')
        finally:
            prepared2.path.unlink(missing_ok=True)

        state["response"] = httpx.Response(
            200,
            content=b"not a PDF",
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": 'attachment; filename="Handout.pdf"',
            },
        )
        link3 = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret-download?sig=3",
            filename="Handout",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=False,
        )
        token3 = urlparse(link3["download_url"]).path.rsplit("/", 1)[-1]
        with pytest.raises(AppError) as bad_pdf:
            broker.consume_and_prepare(token3)
        assert bad_pdf.value.code == "download_failed"
        assert not list(tmp_path.glob(".agent_ext_*.part"))
    finally:
        broker.close()
