"""Regression tests for issue 27: avoid calendar title track false positives."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp import calendar_public


@pytest.mark.parametrize(
    "title",
    [
        "2023-2024 Term 1 Academic Calendar",
        "2024-2025 Term 1 Academic Calendar",
        "2013-2014 Term 2 Calendar",
        "2024 Term 1 Academic Calendar",
    ],
)
def test_issue27_year_ending_four_does_not_imply_evening_track(title: str) -> None:
    entry = calendar_public.parse_calendar_index_html(f'<a href="/calendar.pdf">{title}</a>')[0]

    assert entry.track == "regular"


def test_issue27_year_ending_four_in_filename_does_not_imply_evening_track() -> None:
    entry = calendar_public.parse_calendar_index_html(
        '<a href="/2023-2024-term-1-calendar.pdf">Academic Calendar</a>'
    )[0]

    assert entry.title == "Academic Calendar"
    assert entry.academic_year == "2023-2024"
    assert entry.track == "regular"


@pytest.mark.parametrize(
    "title",
    [
        "2026-2027 4-Term Calendar",
        "2026-2027 4 term calendar",
        "2026-2027 4term calendar",
        "2026-2027 Four-term academic calendar",
        "2026-2027 Four term calendar",
        "2023-2024 Four-Term Academic Calendar",
        "2026-2027 四學期制校曆",
        "2026-2027 四学期制校历",
    ],
)
def test_issue27_explicit_four_term_titles_are_evening_track(title: str) -> None:
    entry = calendar_public.parse_calendar_index_html(f'<a href="/calendar.pdf">{title}</a>')[0]

    assert entry.track == "evening_4_term"


@pytest.mark.parametrize(
    ("title", "expected_track"),
    [
        ("2026-2027 Academic Calendar", "regular"),
        ("2026-2027 Winter Term 1 Calendar", "regular"),
        ("2026-2027 Academic Calendar (Term 4)", "regular"),
        ("2026-2027 第四學期校曆", "regular"),
        ("2026-2027 Evening Calendar", "evening_4_term"),
        ("2026-2027 夜間4段校曆", "evening_4_term"),
        ("2026-2027 校曆-夜間四段", "evening_4_term"),
    ],
)
def test_issue27_existing_regular_and_evening_classifications_are_preserved(
    title: str, expected_track: str
) -> None:
    entry = calendar_public.parse_calendar_index_html(f'<a href="/calendar.pdf">{title}</a>')[0]

    assert entry.track == expected_track


def test_issue27_duplicate_titles_use_real_markers_for_selection_and_default() -> None:
    html = """
    <html><body>
      <a href="/regular.pdf">2026-2027 Academic Calendar</a>
      <a href="/regular.pdf">2023-2024 Term 1 Academic Calendar</a>
      <a href="/evening.pdf">2026-2027 校曆</a>
      <a href="/evening.pdf">2026-2027 四學期制校曆</a>
    </body></html>
    """

    entries = calendar_public.parse_calendar_index_html(html)

    assert [entry.track for entry in entries] == ["regular", "evening_4_term"]
    regular, evening = entries
    assert regular.title == "2026-2027 Academic Calendar"
    assert regular.academic_year == "2026-2027"
    assert regular.pdf_url.endswith("/regular.pdf")
    assert evening.title == "2026-2027 四學期制校曆"
    assert evening.academic_year == "2026-2027"
    assert evening.pdf_url.endswith("/evening.pdf")

    default_selected = calendar_public._select_calendar(entries, academic_year="2026-2027")
    evening_selected = calendar_public._select_calendar(
        entries, academic_year="2026-2027", track="evening_4_term"
    )
    assert default_selected.pdf_url.endswith("/regular.pdf")
    assert evening_selected.pdf_url.endswith("/evening.pdf")
