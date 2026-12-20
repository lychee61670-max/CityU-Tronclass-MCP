"""Regression tests for Issue #13 P2-15 (materials) and P2-17 (download tickets)."""

from __future__ import annotations

import codecs
import json
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import httpx
import pytest

from cityu_tronclass_mcp import config, materials
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault(vault: SessionVault) -> None:
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-secret", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )


def _write_corrupt_deflated_zip(path: Path) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "word/document.xml",
            b"<w:document>" + b"compressible-payload-" * 1024 + b"</w:document>",
        )
    raw = bytearray(path.read_bytes())
    assert raw[:4] == b"PK\x03\x04"
    name_len = int.from_bytes(raw[26:28], "little")
    extra_len = int.from_bytes(raw[28:30], "little")
    compressed_offset = 30 + name_len + extra_len
    raw[compressed_offset] ^= 0xFF
    path.write_bytes(raw)


def test_p2_15_office_archive_corrupt_deflate_is_wrapped(tmp_path: Path) -> None:
    archive_path = tmp_path / "corrupt.docx"
    _write_corrupt_deflated_zip(archive_path)

    with pytest.raises(AppError) as exc_info:
        materials._validate_office_archive(archive_path)

    assert exc_info.value.code == "document_parse_failed"


def test_p2_15_office_archive_eof_error_is_wrapped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive_path = tmp_path / "truncated.docx"
    archive_path.write_bytes(b"PK\x03\x04")

    class _TruncatedMember:
        def __enter__(self) -> _TruncatedMember:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def read(self, _size: int) -> bytes:
            raise EOFError("truncated deflate stream")

    class _FakeArchive:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> _FakeArchive:
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def infolist(self) -> list[SimpleNamespace]:
            return [SimpleNamespace(is_dir=lambda: False, file_size=128)]

        def open(self, _info: object) -> _TruncatedMember:
            return _TruncatedMember()

    monkeypatch.setattr(
        materials,
        "zipfile",
        SimpleNamespace(ZipFile=_FakeArchive, BadZipFile=zipfile.BadZipFile),
    )

    with pytest.raises(AppError) as exc_info:
        materials._validate_office_archive(archive_path)

    assert exc_info.value.code == "document_parse_failed"


def test_p2_15_pptx_extracts_text_and_tables_inside_nested_group_shapes(tmp_path: Path) -> None:
    pytest.importorskip("pptx")
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    top_box = slide.shapes.add_textbox(Inches(1), Inches(0.5), Inches(3), Inches(0.6))
    top_box.text_frame.text = "Top Level Text"

    outer_group = slide.shapes.add_group_shape()
    inner_group = outer_group.shapes.add_group_shape()
    nested_box = inner_group.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1))
    nested_box.text_frame.text = "Nested Group Text"

    table_shape = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(2))
    table = table_shape.table
    table.cell(0, 0).text = "Course"
    table.cell(0, 1).text = "Credits"
    table.cell(1, 0).text = "COMP1010"
    table.cell(1, 1).text = "3"
    # python-pptx has no GroupShapes.add_table(); move a table shape into the nested group.
    inner_group.shapes._spTree.append(table_shape._element)

    pptx_path = tmp_path / "grouped.pptx"
    prs.save(str(pptx_path))

    text, meta = materials.extract_document_text(pptx_path)

    assert meta["format"] == "pptx"
    assert "Top Level Text" in text
    assert "Nested Group Text" in text
    assert "Course | Credits" in text
    assert "COMP1010 | 3" in text


@pytest.mark.parametrize("suffix", [".txt", ".csv"])
@pytest.mark.parametrize(
    ("encoding", "bom"),
    [
        ("utf-16-le", codecs.BOM_UTF16_LE),
        ("utf-16-be", codecs.BOM_UTF16_BE),
        ("utf-32-le", codecs.BOM_UTF32_LE),
        ("utf-32-be", codecs.BOM_UTF32_BE),
    ],
)
def test_p2_15_text_and_csv_decode_utf16_and_utf32_bom_first(
    tmp_path: Path,
    suffix: str,
    encoding: str,
    bom: bytes,
) -> None:
    content = "課程,出席率\nCOMP1010,95%\n備註：😀"
    text_path = tmp_path / f"lecture-{encoding}{suffix}"
    text_path.write_bytes(bom + content.encode(encoding))

    decoded, meta = materials.extract_document_text(text_path)

    assert decoded == content
    assert meta["format"] == suffix.lstrip(".")


def test_p2_15_cache_meta_validation_and_zero_ttl_boundary(tmp_path: Path) -> None:
    target = tmp_path / "materials"
    target.mkdir()
    cached = target / "upload_41.txt"
    cached.write_text("cached content", encoding="utf-8")
    meta_path = target / "upload_41.meta.json"
    meta_path.write_text(
        json.dumps(
            {
                "filename": cached.name,
                "cached_file": cached.name,
                "cached_at": time.time() + 3600,
            }
        ),
        encoding="utf-8",
    )

    assert materials._load_fresh_cached_upload(target, 41, cache_ttl_seconds=0) is None
    loaded = materials._load_fresh_cached_upload(target, 41, cache_ttl_seconds=3600)
    assert loaded is not None
    assert loaded[0] == cached

    invalid_meta_documents = [
        "{broken",
        "[]",
        '"nan"',
        '{"cached_file":"upload_41.txt","cached_at":NaN}',
        '{"cached_file":"upload_41.txt","cached_at":Infinity}',
        '{"cached_file":"upload_41.txt","cached_at":"nan"}',
        '{"cached_file":"upload_41.txt","cached_at":[]}',
    ]
    for document in invalid_meta_documents:
        meta_path.write_text(document, encoding="utf-8")
        assert materials._load_fresh_cached_upload(target, 41, cache_ttl_seconds=3600) is None


def test_p2_15_purge_removes_invalid_or_nonfinite_meta_entries(tmp_path: Path) -> None:
    target = tmp_path / "materials"
    target.mkdir()
    entries = {
        51: "[]",
        52: '{"cached_file":"upload_52.txt","extracted_file":"upload_52.extracted.txt","cached_at":"nan"}',
        53: '{"cached_file":"upload_53.txt","cached_at":Infinity}',
    }
    for upload_id, meta_document in entries.items():
        (target / f"upload_{upload_id}.txt").write_text("cached", encoding="utf-8")
        (target / f"upload_{upload_id}.meta.json").write_text(meta_document, encoding="utf-8")
    (target / "upload_52.extracted.txt").write_text("cached text", encoding="utf-8")

    removed = materials.purge_expired_material_cache(target, 3600)

    assert removed == 7
    assert not list(target.glob("upload_*"))


def test_p2_17_duplicate_ticket_overflow_replaces_earliest_expiring_ticket(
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
    now = [1000.0]
    broker = DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        max_pending=2,
        ttl_seconds=15,
        clock=lambda: now[0],
    )
    try:
        tokens: list[str] = []
        for _ in range(4):
            issued = broker.issue(upload_id=7, course_id=5, filename="slides.pdf")
            tokens.append(urlparse(issued["download_url"]).path.rsplit("/", 1)[-1])
            now[0] += 1.0

        for stale_token in tokens[:2]:
            with pytest.raises(AppError) as exc_info:
                broker.consume(stale_token)
            assert exc_info.value.code == "download_ticket_invalid"

        assert broker.consume(tokens[2]).upload_id == 7
        assert broker.consume(tokens[3]).upload_id == 7
    finally:
        broker.close()
