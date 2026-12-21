"""Regression tests for P2-28 single-cell table rows in library opening hours."""

from __future__ import annotations

from cityu_tronclass_mcp.library_public import parse_library_hours_html


def test_p2_28_single_cell_row_with_colon_schedule_keeps_schedule_clean() -> None:
    html = """
    <div class="enter-content">
      <table>
        <tr><td>圖書館（氹仔校區）：星期一至五 8:30-21:00</td></tr>
        <tr><td>星期六 9:00-17:00</td></tr>
        <tr><td>星期日及公眾假期 閉館</td></tr>
      </table>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "圖書館（氹仔校區）",
            "schedule": "星期一至五 8:30-21:00 星期六 9:00-17:00 星期日及公眾假期 閉館",
        }
    ]


def test_p2_28_single_cell_row_with_space_schedule_is_not_dropped() -> None:
    html = """
    <div class="enter-content">
      <table>
        <tr><td>學習共享空間（氹仔校區） 星期一至五 8:30-22:00</td></tr>
        <tr><td>週末 10:00-18:00</td></tr>
      </table>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "學習共享空間（氹仔校區）",
            "schedule": "星期一至五 8:30-22:00 週末 10:00-18:00",
        }
    ]


def test_p2_28_single_cell_branch_heading_still_collects_continuations() -> None:
    html = """
    <div class="enter-content">
      <table>
        <tr><td>研究生圖書資訊服務中心（金龍校區）</td></tr>
        <tr><td>星期一至五 9:00-18:30</td></tr>
        <tr><td>星期日 閉館</td></tr>
      </table>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "研究生圖書資訊服務中心（金龍校區）",
            "schedule": "星期一至五 9:00-18:30 星期日 閉館",
        }
    ]
