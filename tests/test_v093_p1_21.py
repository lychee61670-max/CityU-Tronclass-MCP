"""Regression tests for audit v0.9.2 P1-21: encoded/Chinese/evening/year-only calendars."""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

import httpx
import pytest

from cityu_tronclass_mcp import calendar_public, cli
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionVault

_BASE = "https://www.cityu.edu.mo/wp-content/uploads/2026/04/"
_REGULAR_ENCODED = quote("2026-2027校曆.pdf")
_EVENING_ENCODED = quote("2026-2027校曆-夜間4段.pdf")
_GENERIC_REGULAR_ENCODED = quote("2026-2027校曆-下載.pdf")
_GENERIC_EVENING_ENCODED = quote("2026-2027校曆-夜間4段-下載.pdf")

SAMPLE_HTML = f"""
<html><body>
  <a href="{_BASE}{_REGULAR_ENCODED}"></a>
  <a href="{_BASE}{_EVENING_ENCODED}"></a>
  <a href="{_BASE}{_GENERIC_REGULAR_ENCODED}">下載</a>
  <a href="{_BASE}{_GENERIC_EVENING_ENCODED}">下載</a>
  <a href="{_BASE}simplified.pdf">2026-2027 校历</a>
  <a href="{_BASE}year-only.pdf">2025-2026 學年</a>
  <a href="{_BASE}english-evening.pdf">2026-2027 Evening Calendar</a>
  <a href="{_BASE}english-4-term.pdf">2026-2027 4-Term Calendar</a>
  <a href="{_BASE}simplified-evening.pdf">2026-2027 校历-夜间4段</a>
  <a href="{_BASE}map.pdf">校園地圖</a>
  <a href="{_BASE}brochure.pdf">下載</a>
</body></html>
"""


def _decoded_basename(url: str) -> str:
    return unquote(Path(urlparse(url).path).name)


def test_p1_21_decodes_paths_falls_back_to_filenames_and_classifies_tracks() -> None:
    entries = calendar_public.parse_calendar_index_html(SAMPLE_HTML)
    by_filename = {_decoded_basename(entry.pdf_url): entry for entry in entries}

    assert set(by_filename) == {
        "2026-2027校曆.pdf",
        "2026-2027校曆-夜間4段.pdf",
        "2026-2027校曆-下載.pdf",
        "2026-2027校曆-夜間4段-下載.pdf",
        "simplified.pdf",
        "year-only.pdf",
        "english-evening.pdf",
        "english-4-term.pdf",
        "simplified-evening.pdf",
    }
    assert all(entry.track in {"regular", "evening_4_term"} for entry in entries)

    encoded_regular = by_filename["2026-2027校曆.pdf"]
    assert encoded_regular.title == "2026-2027校曆.pdf"
    assert encoded_regular.academic_year == "2026-2027"
    assert encoded_regular.track == "regular"

    encoded_evening = by_filename["2026-2027校曆-夜間4段.pdf"]
    assert encoded_evening.title == "2026-2027校曆-夜間4段.pdf"
    assert encoded_evening.academic_year == "2026-2027"
    assert encoded_evening.track == "evening_4_term"

    generic_regular = by_filename["2026-2027校曆-下載.pdf"]
    assert generic_regular.title == "下載"
    assert generic_regular.academic_year == "2026-2027"
    assert generic_regular.track == "regular"

    generic_evening = by_filename["2026-2027校曆-夜間4段-下載.pdf"]
    assert generic_evening.academic_year == "2026-2027"
    assert generic_evening.track == "evening_4_term"

    assert by_filename["simplified.pdf"].academic_year == "2026-2027"
    assert by_filename["simplified.pdf"].track == "regular"

    year_only = by_filename["year-only.pdf"]
    assert year_only.academic_year == "2025-2026"
    assert year_only.track == "regular"

    assert by_filename["english-evening.pdf"].track == "evening_4_term"
    assert by_filename["english-4-term.pdf"].track == "evening_4_term"
    assert by_filename["simplified-evening.pdf"].track == "evening_4_term"


def test_p1_21_explicit_unavailable_track_never_falls_back() -> None:
    entries = calendar_public.parse_calendar_index_html(SAMPLE_HTML)

    assert (
        calendar_public._select_calendar(entries, academic_year="2026-2027", track="regular").track
        == "regular"
    )
    assert (
        calendar_public._select_calendar(
            entries, academic_year="2026-2027", track="evening_4_term"
        ).track
        == "evening_4_term"
    )
    assert (
        calendar_public._select_calendar(entries, academic_year="2025-2026", track="regular").track
        == "regular"
    )

    # 2025-2026 only has a regular calendar: requesting evening must fail, not fall back.
    with pytest.raises(AppError) as missing_evening:
        calendar_public._select_calendar(
            entries, academic_year="2025-2026", track="evening_4_term"
        )
    assert missing_evening.value.code == "calendar_not_found"

    with pytest.raises(AppError) as unknown_track:
        calendar_public._select_calendar(entries, academic_year="2026-2027", track="other")
    assert unknown_track.value.code == "calendar_not_found"


def test_p1_21_listed_encoded_calendars_are_readable_end_to_end(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index_url = "https://www.cityu.edu.mo/calendar"
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if request.url.path == "/calendar":
            return httpx.Response(200, text=SAMPLE_HTML)
        return httpx.Response(200, content=b"%PDF-1.4 fake calendar")

    class FakePage:
        def extract_text(self) -> str:
            return "Academic calendar text " * 5

    class FakeReader:
        def __init__(self, _path: str) -> None:
            self.pages = [FakePage()]

    monkeypatch.setattr(calendar_public, "PdfReader", FakeReader)

    for track in ("regular", "evening_4_term"):
        res = calendar_public.read_calendar_pdf(
            academic_year="2026-2027",
            track=track,
            cache_dir=tmp_path / track,
            index_url=index_url,
            transport=httpx.MockTransport(handler),
        )
        assert res["ok"] is True
        assert res["calendar"]["academic_year"] == "2026-2027"
        assert res["calendar"]["track"] == track

    with pytest.raises(AppError) as missing_evening:
        calendar_public.read_calendar_pdf(
            academic_year="2025-2026",
            track="evening_4_term",
            cache_dir=tmp_path / "missing",
            index_url=index_url,
            transport=httpx.MockTransport(handler),
        )
    assert missing_evening.value.code == "calendar_not_found"
    assert not any("2025-2026" in url for url in requested_urls)


def test_p1_21_mcp_and_cli_keep_regular_evening_track_contract(isolated_env: Path) -> None:
    server = build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))
    tools = asyncio.run(server.list_tools())
    read_tool = next(tool for tool in tools if tool.name == "read_academic_calendar")
    assert read_tool.input_schema["properties"]["track"]["enum"] == [
        "regular",
        "evening_4_term",
    ]

    parser = cli._build_parser()
    assert parser.parse_args(["calendar", "read", "--track", "regular"]).track == "regular"
    assert (
        parser.parse_args(["calendar", "read", "--track", "evening_4_term"]).track
        == "evening_4_term"
    )
    with pytest.raises(SystemExit):
        parser.parse_args(["calendar", "read", "--track", "other"])
