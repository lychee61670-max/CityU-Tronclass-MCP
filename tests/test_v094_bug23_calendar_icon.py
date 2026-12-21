"""Regression tests for audit v0.9.4 BUG-23: icon links must not block text links."""

from __future__ import annotations

from urllib.parse import quote

from cityu_tronclass_mcp import calendar_public

_BASE = "https://www.cityu.edu.mo/wp-content/uploads/2026/04/"
_EVENING_PDF = f"{_BASE}{quote('2026-2027_v2.pdf')}"
_EVENING_LABEL = "2026-2027 校曆-學士夜間4段"


def test_bug23_later_text_link_overrides_earlier_icon_link() -> None:
    html = f"""
    <html><body>
      <a href="{_EVENING_PDF}"><img src="/icon-pdf.png" alt="" /></a>
      <a href="{_EVENING_PDF}">{_EVENING_LABEL}</a>
    </body></html>
    """
    entries = calendar_public.parse_calendar_index_html(html)

    assert len(entries) == 1
    entry = entries[0]
    assert entry.pdf_url == _EVENING_PDF
    assert entry.title == _EVENING_LABEL
    assert entry.academic_year == "2026-2027"
    assert entry.track == "evening_4_term"
    assert (
        calendar_public._select_calendar(
            entries, academic_year="2026-2027", track="evening_4_term"
        ).pdf_url
        == _EVENING_PDF
    )


def test_bug23_later_empty_text_does_not_override_explicit_text() -> None:
    html = f"""
    <html><body>
      <a href="{_EVENING_PDF}"><img src="/icon-pdf.png" alt="" /></a>
      <a href="{_EVENING_PDF}">{_EVENING_LABEL}</a>
      <a href="{_EVENING_PDF}"><img src="/icon-pdf-2.png" alt="" /></a>
      <a href="{_EVENING_PDF}">   </a>
    </body></html>
    """
    entries = calendar_public.parse_calendar_index_html(html)

    assert len(entries) == 1
    assert entries[0].title == _EVENING_LABEL
    assert entries[0].academic_year == "2026-2027"
    assert entries[0].track == "evening_4_term"


def test_bug23_icon_only_link_keeps_filename_fallback() -> None:
    icon_only_pdf = f"{_BASE}{quote('2026-2027校曆-夜間4段.pdf')}"
    html = f"""
    <html><body>
      <a href="{icon_only_pdf}"><img src="/icon-pdf.png" alt="" /></a>
    </body></html>
    """
    entries = calendar_public.parse_calendar_index_html(html)

    assert len(entries) == 1
    entry = entries[0]
    assert entry.title == "2026-2027校曆-夜間4段.pdf"
    assert entry.academic_year == "2026-2027"
    assert entry.track == "evening_4_term"


def test_bug23_override_recomputes_academic_year_and_deduplicates() -> None:
    pdf_url = f"{_BASE}2025-26-v2.pdf"
    label = "2026-2027 校曆"
    html = f"""
    <html><body>
      <a href="{pdf_url}"><img src="/icon-pdf.png" alt="" /></a>
      <a href="{pdf_url}">{label}</a>
      <a href="{pdf_url}">{label}</a>
    </body></html>
    """
    entries = calendar_public.parse_calendar_index_html(html)

    assert len(entries) == 1
    assert entries[0].pdf_url == pdf_url
    assert entries[0].title == label
    assert entries[0].academic_year == "2026-2027"
    assert entries[0].track == "regular"
