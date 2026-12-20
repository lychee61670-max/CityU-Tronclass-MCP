"""Regression tests for Issue #13 P1-11: RFC 6266/5987 Content-Disposition filenames."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest
from pypdf import PdfWriter

from cityu_tronclass_mcp import config, materials
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _pdf_bytes() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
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


def _token_from_link(link: dict[str, str]) -> str:
    return urlparse(link["download_url"]).path.rsplit("/", 1)[-1]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (
            "attachment; filename=\"=?utf-8?B?5pyq6Kqy54mH?=\"; filename*=UTF-8''%E8%AC%9B%E7%BE%A9.pdf",
            "講義.pdf",
        ),
        (
            "attachment; filename*=UTF-8'zh-Hant'%E8%AC%9B%E7%BE%A9.pdf",
            "講義.pdf",
        ),
        (
            "attachment; filename=\"fallback.pdf\"; filename*=UTF-8''%E8%AC%9B%E7%BE%A9.pdf",
            "講義.pdf",
        ),
        (
            "attachment; filename*=UTF-8''%E8%AC%9B%E7%BE%A9.pdf; filename=\"fallback.pdf\"",
            "講義.pdf",
        ),
        (
            'attachment; filename="Part 1; Intro.pdf"',
            "Part 1; Intro.pdf",
        ),
        (
            "attachment; filename=\"Part 1; Intro.pdf\"; filename*=UTF-8''Part%202%3B%20Final.pdf",
            "Part 2; Final.pdf",
        ),
        (
            r'attachment; filename="Lab \"A\"; Notes.pdf"',
            'Lab "A"; Notes.pdf',
        ),
        (
            r'attachment; filename="Lab \\1; Notes.pdf"',
            r"Lab \1; Notes.pdf",
        ),
        (
            'attachment; filename="Lesson%201.pdf"',
            "Lesson%201.pdf",
        ),
        (
            "attachment; filename=Lesson%201.pdf",
            "Lesson%201.pdf",
        ),
        (
            "attachment; FILENAME*=iso-8859-1'fr'caf%E9.pdf",
            "café.pdf",
        ),
        (
            "attachment; filename=\"fallback.pdf\"; filename*=UTF-8''",
            "fallback.pdf",
        ),
        (
            'attachment; filename="fallback.pdf"; filename*=not-a-valid-ext-value',
            "fallback.pdf",
        ),
        (
            "attachment; filename=\"fallback.pdf\"; filename*=x-unknown''bad.pdf",
            "fallback.pdf",
        ),
        (
            'attachment; filename="Partial; Name.pdf"; size=12',
            "Partial; Name.pdf",
        ),
        ("inline", ""),
    ],
)
def test_p1_11_parse_content_disposition_rfc6266_and_5987(header: str, expected: str) -> None:
    assert materials._filename_from_content_disposition(header) == expected


def test_p1_11_materials_rfc5987_extension_and_quoted_semicolon_survive_p1_10_flow(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _pdf_bytes()

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Week 7",
                            "uploads": [
                                {"id": 411, "name": "", "allow_download": True},
                                {"id": 412, "name": "Week 7 Handout", "allow_download": True},
                                {"id": 413, "name": "", "allow_download": True},
                            ],
                        }
                    ]
                },
            )
        for upload_id in (411, 412, 413):
            if request.url.path == f"/api/uploads/{upload_id}/blob":
                return httpx.Response(
                    302,
                    headers={"Location": f"https://tcmedia.cityu.edu.mo/signed/blob-{upload_id}"},
                )
        return httpx.Response(404)

    def media_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("blob-411"):
            disposition = 'attachment; filename="Part 1; Intro.pdf"'
        elif request.url.path.endswith("blob-412"):
            disposition = (
                'attachment; filename="=?utf-8?B?V2VlayA3?="; '
                "filename*=UTF-8'zh-Hant'%E8%AC%9B%E7%BE%A9.pdf"
            )
        elif request.url.path.endswith("blob-413"):
            disposition = "attachment; filename*=UTF-8''%E8%AC%9B%E7%BE%A9.pdf"
        else:
            return httpx.Response(404)
        return httpx.Response(
            200,
            content=pdf_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": disposition,
            },
        )

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    media_transport = httpx.MockTransport(media_handler)

    semicolon = materials.download_and_read_upload(
        vault,
        411,
        course_id=50,
        http_client=client,
        media_transport=media_transport,
    )
    assert semicolon["filename"] == "Part 1; Intro.pdf"
    assert semicolon["format"] == "pdf"

    inferred = materials.download_and_read_upload(
        vault,
        412,
        course_id=50,
        http_client=client,
        media_transport=media_transport,
    )
    assert inferred["filename"] == "Week 7 Handout.pdf"
    assert inferred["format"] == "pdf"

    decoded = materials.download_and_read_upload(
        vault,
        413,
        course_id=50,
        http_client=client,
        media_transport=media_transport,
    )
    assert decoded["filename"] == "講義.pdf"
    assert decoded["format"] == "pdf"

    cache_dir = config.resolve_paths().materials_cache_dir
    for upload_id in (411, 412, 413):
        assert (cache_dir / f"upload_{upload_id}.pdf").is_file()
        assert not (cache_dir / f"upload_{upload_id}.bin").exists()


def test_p1_11_materials_non_pdf_rejected_when_filename_star_has_pdf_suffix(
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
                            "title": "Handout",
                            "uploads": [{"id": 414, "name": "", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/414/blob":
            return httpx.Response(
                302,
                headers={"Location": "https://tcmedia.cityu.edu.mo/signed/blob-414"},
            )
        return httpx.Response(404)

    def media_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"this is not a PDF payload",
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": ("attachment; filename*=UTF-8'zh-Hant'%E8%AC%9B%E7%BE%A9.pdf"),
            },
        )

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    with pytest.raises(AppError) as exc_info:
        materials.download_and_read_upload(
            vault,
            414,
            course_id=50,
            http_client=client,
            media_transport=httpx.MockTransport(media_handler),
        )
    assert exc_info.value.code == "download_failed"
    cache_dir = config.resolve_paths().materials_cache_dir
    assert not list(cache_dir.glob("upload_414.*"))


def test_p1_11_external_download_prioritizes_filename_star_and_preserves_plain_names(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    pdf_bytes = _pdf_bytes()
    state = {"disposition": ""}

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
    broker.media_transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            content=pdf_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": state["disposition"],
            },
        )
    )
    try:
        cases = [
            (
                "attachment; filename=\"=?utf-8?B?5pyq6Kqy54mH?=\"; filename*=UTF-8''%E8%AC%9B%E7%BE%A9.pdf",
                "講義.pdf",
            ),
            (
                'attachment; filename="Part 1; Intro.pdf"',
                "Part 1; Intro.pdf",
            ),
            (
                'attachment; filename="Lesson%201.pdf"',
                "Lesson%201.pdf",
            ),
            (
                'attachment; filename="ignored.pdf"; '
                "filename*=UTF-8'zh-Hant'%E8%AC%9B%E7%BE%A9%3B%E7%AC%AC1%E9%9B%86.pdf",
                "講義;第1集.pdf",
            ),
        ]
        for index, (disposition, expected_name) in enumerate(cases, start=1):
            state["disposition"] = disposition
            link = broker.issue_external_url(
                external_url=f"https://urp.cityu.edu.mo/Edurp.Web/download?sig={index}",
                filename="Graduation Certificate",
                allowed_hosts={config.URP_HOST},
                use_auth_cookies=False,
            )
            prepared = broker.consume_and_prepare(_token_from_link(link))
            try:
                assert prepared.filename == expected_name
                assert prepared.path.read_bytes() == pdf_bytes
            finally:
                prepared.path.unlink(missing_ok=True)
    finally:
        broker.close()


def test_p1_11_external_download_rejects_non_pdf_when_filename_star_has_pdf_suffix(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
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
    broker.media_transport = httpx.MockTransport(
        lambda _request: httpx.Response(
            200,
            content=b"not a PDF payload",
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": ("attachment; filename*=UTF-8'zh-Hant'%E8%AC%9B%E7%BE%A9.pdf"),
            },
        )
    )
    try:
        link = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/download?sig=bad",
            filename="Graduation Certificate",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=False,
        )
        with pytest.raises(AppError) as exc_info:
            broker.consume_and_prepare(_token_from_link(link))
        assert exc_info.value.code == "download_failed"
        assert not list(broker.cache_dir.glob(".agent_ext_*.part"))
    finally:
        broker.close()
