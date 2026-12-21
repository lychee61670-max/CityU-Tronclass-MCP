"""Regression tests for Issue #15 V-17: known text extensions must not be re-appended."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import config, materials
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

V17_EXTENSIONS = (".mdown", ".mkd", ".properties", ".text", ".vb")


@pytest.mark.parametrize("extension", V17_EXTENSIONS)
def test_v17_known_extensions_contains_all_five(extension: str) -> None:
    assert extension in materials.KNOWN_EXTENSIONS


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("notes.text", ".text"),
        ("NOTES.TEXT", ".text"),
        ("readme.mdown", ".mdown"),
        ("README.MDOWN", ".mdown"),
        ("readme.mkd", ".mkd"),
        ("config.properties", ".properties"),
        ("macro.vb", ".vb"),
        ("dir/sub/notes.text", ".text"),
    ],
)
def test_v17_filename_extension_recognizes_new_extensions(name: str, expected: str) -> None:
    assert materials._filename_extension(name) == expected


@pytest.mark.parametrize(
    ("name", "content_type"),
    [
        ("notes.text", "text/plain; charset=utf-8"),
        ("readme.mdown", "text/markdown; charset=utf-8"),
        ("readme.mkd", "text/markdown"),
        ("config.properties", "text/plain"),
        ("macro.vb", "text/plain"),
    ],
)
def test_v17_complete_filename_extension_does_not_duplicate_suffix(
    name: str, content_type: str
) -> None:
    headers = {"content-type": content_type}
    assert (
        materials._complete_filename_extension(
            name, headers, "https://tcmedia.cityu.edu.mo/signed/blob"
        )
        == name
    )
    assert (
        materials._complete_filename_extension(
            name,
            {
                "content-type": content_type,
                "content-disposition": f'attachment; filename="{name}"',
            },
            f"https://tcmedia.cityu.edu.mo/signed/{name}",
        )
        == name
    )


@pytest.mark.parametrize("extension", V17_EXTENSIONS)
def test_v17_new_extensions_are_not_pdf_expectations(extension: str) -> None:
    assert materials._expect_pdf_for_filename(f"sample{extension}") is False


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
        ("notes.txt", ".txt"),
        ("archive.tar.gz", ".gz"),
    ],
)
def test_v17_bug08_rejection_and_known_suffix_semantics_unchanged(
    name: str, expected: str
) -> None:
    assert materials._filename_extension(name) == expected


def test_v17_pdf_expectation_and_inference_logic_unchanged() -> None:
    assert materials._expect_pdf_for_filename("1. Syllabus") is None
    assert materials._expect_pdf_for_filename("extensionless") is None
    assert materials._expect_pdf_for_filename("notes.pdf") is True
    assert materials._expect_pdf_for_filename("syllabus.docx") is False
    assert materials._expect_pdf_for_filename("notes.txt") is False

    assert (
        materials._complete_filename_extension(
            "1. Syllabus",
            {"content-type": "application/pdf"},
            "https://tcmedia.cityu.edu.mo/signed/blob",
        )
        == "1. Syllabus.pdf"
    )
    assert (
        materials._complete_filename_extension(
            "Week 4 Notes",
            {"content-type": "text/plain; charset=utf-8"},
            "https://tcmedia.cityu.edu.mo/signed/blob",
        )
        == "Week 4 Notes.txt"
    )
    assert (
        materials._complete_filename_extension(
            "Week 4 Notes",
            {"content-type": "application/octet-stream"},
            "https://tcmedia.cityu.edu.mo/signed/blob",
            head_bytes=b"%PDF-1.7\n",
        )
        == "Week 4 Notes.pdf"
    )


def test_v17_download_preserves_known_text_extension(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-secret", domain=config.TRONCLASS_HOST)],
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
                            "title": "Files",
                            "uploads": [
                                {"id": 901, "name": "notes.text", "allow_download": True}
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/901/blob":
            return httpx.Response(
                200,
                content=b"plain text notes",
                headers={"Content-Type": "text/plain; charset=utf-8"},
            )
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(tc_handler))
    result = materials.download_and_read_upload(vault, 901, course_id=50, http_client=client)
    assert result["ok"] is True
    assert result["filename"] == "notes.text"
    cache_dir = config.resolve_paths().materials_cache_dir
    assert (cache_dir / "upload_901.text").is_file()
    assert not (cache_dir / "upload_901.txt").exists()
