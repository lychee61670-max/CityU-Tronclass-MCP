"""Regression tests for audit v0.9.2 P2-27: calendar academic-year extraction."""

from __future__ import annotations

from urllib.parse import quote

import pytest

from cityu_tronclass_mcp import calendar_public
from cityu_tronclass_mcp.errors import AppError

_BASE = "https://www.cityu.edu.mo/wp-content/uploads/2026/04/"


def test_p2_27_extract_year_only_accepts_consecutive_academic_years() -> None:
    assert calendar_public._extract_year("2026-2027 校曆") == "2026-2027"
    assert calendar_public._extract_year("2026-27 校曆") == "2026-2027"
    assert calendar_public._extract_year("2026／27 校曆") == "2026-2027"
    assert calendar_public._extract_year("2026—2027 校曆") == "2026-2027"

    assert calendar_public._extract_year("2025-30 校曆") == ""
    assert calendar_public._extract_year("2025-2030 校曆") == ""
    assert calendar_public._extract_year("2026-2028 校曆") == ""
    assert calendar_public._extract_year("2026-2026 校曆") == ""
    assert calendar_public._extract_year("2027-2026 校曆") == ""


def test_p2_27_extract_year_skips_dates_and_falls_back_to_later_valid_match() -> None:
    assert calendar_public._extract_year("2026-04-15 2026-2027 校曆") == "2026-2027"
    assert calendar_public._extract_year("2026-04-15 校曆") == ""
    assert calendar_public._extract_year("2025-30 2025-2026 校曆") == "2025-2026"
    assert calendar_public._extract_year("2026-04-15 2025-2030 2027-28 校曆") == "2027-2028"
    assert calendar_public._extract_year("2025-30 2026-04-15 校曆") == ""


def test_p2_27_parse_calendar_handles_date_prefix_and_misleading_range() -> None:
    encoded_regular = quote("2026-2027校曆.pdf")
    encoded_evening = quote("2026-2027校曆-夜間4段.pdf")
    html = f"""
    <html><body>
      <a href="{_BASE}date-prefix.pdf">2026-04-15 2026-2027 校曆</a>
      <a href="{_BASE}colloquial-range.pdf">2025-30 2025-2026 校曆</a>
      <a href="{_BASE}date-only.pdf">2026-04-15 下載</a>
      <a href="{_BASE}{encoded_regular}">2026-04-15 下載</a>
      <a href="{_BASE}{encoded_evening}"></a>
    </body></html>
    """

    entries = calendar_public.parse_calendar_index_html(html)
    by_path = {entry.pdf_url.rsplit("/", 1)[-1]: entry for entry in entries}

    date_prefixed = by_path["date-prefix.pdf"]
    assert date_prefixed.academic_year == "2026-2027"
    assert date_prefixed.track == "regular"

    colloquial = by_path["colloquial-range.pdf"]
    assert colloquial.academic_year == "2025-2026"
    assert colloquial.track == "regular"

    filename_fallback = by_path[encoded_regular]
    assert filename_fallback.title == "2026-04-15 下載"
    assert filename_fallback.academic_year == "2026-2027"
    assert filename_fallback.track == "regular"

    decoded_evening = by_path[encoded_evening]
    assert decoded_evening.title == "2026-2027校曆-夜間4段.pdf"
    assert decoded_evening.academic_year == "2026-2027"
    assert decoded_evening.track == "evening_4_term"

    assert "date-only.pdf" not in by_path
    assert all(entry.academic_year != "2025-2030" for entry in entries)


def test_p2_27_select_calendar_does_not_normalize_invalid_range() -> None:
    html = f'<a href="{_BASE}valid.pdf">2025-2026 校曆</a>'
    entries = calendar_public.parse_calendar_index_html(html)
    assert entries[0].academic_year == "2025-2026"
    assert calendar_public._select_calendar(entries, academic_year="2025-2026").academic_year == "2025-2026"

    with pytest.raises(AppError) as missing:
        calendar_public._select_calendar(entries, academic_year="2025-30")
    assert missing.value.code == "calendar_not_found"
