"""Offline regressions for Issue #14 BUG-22 library hours branch parsing."""

from __future__ import annotations

from cityu_tronclass_mcp.library_public import parse_library_hours_html


def test_bug22_standalone_no_colon_headings_start_branches() -> None:
    html = """
    <div class="enter-content">
      <h3>氹仔校區圖書館</h3>
      <p>星期一至五 08:30 - 21:00</p>
      <p>星期六 09:00 - 17:00</p>
      <p>研究生圖書資訊服務中心（金龍校區）</p>
      <p>星期一至五 09:00 - 18:30</p>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一至五 08:30 - 21:00 星期六 09:00 - 17:00",
        },
        {
            "location": "研究生圖書資訊服務中心（金龍校區）",
            "schedule": "星期一至五 09:00 - 18:30",
        },
    ]


def test_bug22_nested_li_block_children_do_not_duplicate_branches() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>
          <p>圖書館（氹仔校區）：星期一至五 08:30 - 21:00</p>
          <p>星期六 09:00 - 17:00</p>
        </li>
        <li>
          <h4>研究生圖書資訊服務中心（金龍校區）</h4>
          <p>星期一至五 09:00 - 18:30</p>
        </li>
        <li>
          <table>
            <tr><td>學習共享空間（氹仔校區）</td><td>每日 08:30 - 22:00</td></tr>
          </table>
        </li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "圖書館（氹仔校區）",
            "schedule": "星期一至五 08:30 - 21:00 星期六 09:00 - 17:00",
        },
        {
            "location": "研究生圖書資訊服務中心（金龍校區）",
            "schedule": "星期一至五 09:00 - 18:30",
        },
        {
            "location": "學習共享空間（氹仔校區）",
            "schedule": "每日 08:30 - 22:00",
        },
    ]


def test_bug22_mixed_heading_styles_stop_at_next_heading_or_footnote() -> None:
    html = """
    <div class="enter-content">
      <h3>氹仔校區圖書館</h3>
      <p>星期一至五 08:30 - 21:00</p>
      <p>星期六 09:00 - 17:00</p>
      <p>研究生圖書資訊服務中心（金龍校區）：星期一至五 09:00 - 18:30</p>
      <p>星期日 閉館</p>
      <h4>學習共享空間（氹仔校區）</h4>
      <p>每日 08:30 - 22:00</p>
      <p>* 公眾假期開放時間另行公佈。</p>
      <h3>金龍校區圖書館</h3>
      <p>星期一至五 10:00 - 19:00</p>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一至五 08:30 - 21:00 星期六 09:00 - 17:00",
        },
        {
            "location": "研究生圖書資訊服務中心（金龍校區）",
            "schedule": "星期一至五 09:00 - 18:30 星期日 閉館",
        },
        {
            "location": "學習共享空間（氹仔校區）",
            "schedule": "每日 08:30 - 22:00",
        },
        {
            "location": "金龍校區圖書館",
            "schedule": "星期一至五 10:00 - 19:00",
        },
    ]


def test_bug22_pure_schedule_lines_with_campus_words_do_not_open_branch() -> None:
    html = """
    <div class="enter-content">
      <h3>氹仔校區圖書館</h3>
      <p>星期一至五 08:30 - 21:00（氹仔校區）</p>
      <p>08:30 - 17:00 金龍校區圖書館</p>
      <p>（氹仔校區）星期六 09:00 - 17:00</p>
      <p>每日 10:00 - 18:00 校區</p>
      <p>時間：星期一至五 08:30 - 21:00（氹仔校區）</p>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": (
                "星期一至五 08:30 - 21:00（氹仔校區） "
                "08:30 - 17:00 金龍校區圖書館 "
                "（氹仔校區）星期六 09:00 - 17:00 "
                "每日 10:00 - 18:00 校區 "
                "時間：星期一至五 08:30 - 21:00（氹仔校區）"
            ),
        }
    ]
