"""Offline tests for CityU Macau public academic calendar parsing."""

from __future__ import annotations

import httpx

from cityu_tronclass_mcp.calendar_public import fetch_calendar_index, parse_calendar_index_html

SAMPLE_HTML = """
<html><body>
  <a href="https://www.cityu.edu.mo/wp-content/uploads/2026/04/a.pdf">2026-2027 校曆</a>
  <a href="https://www.cityu.edu.mo/wp-content/uploads/2026/04/b.pdf">2026-2027 校曆-學士夜間4段</a>
  <a href="https://www.cityu.edu.mo/wp-content/uploads/2025/09/c.pdf">2025-2026 校曆</a>
  <a href="https://www.cityu.edu.mo/wp-content/uploads/2025/09/c.pdf">2025-2026 校曆</a>
  <a href="https://www.cityu.edu.mo/wp-content/uploads/2025/09/unrelated.pdf">校園地圖</a>
</body></html>
"""


def test_parse_calendar_index_html() -> None:
    entries = parse_calendar_index_html(SAMPLE_HTML)
    assert len(entries) == 3
    assert entries[0].academic_year == "2026-2027"
    assert entries[0].track == "regular"
    assert entries[1].academic_year == "2026-2027"
    assert entries[1].track == "evening_4_term"
    assert entries[2].academic_year == "2025-2026"


def test_fetch_calendar_index_with_mock_transport() -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=SAMPLE_HTML))
    res = fetch_calendar_index(transport=transport)
    assert res["ok"] is True
    assert res["count"] == 3
