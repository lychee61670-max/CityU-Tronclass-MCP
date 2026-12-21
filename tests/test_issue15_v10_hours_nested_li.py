"""Regression tests for Issue #15 V-10: nested block elements inside hours <li>."""

from __future__ import annotations

from cityu_tronclass_mcp.library_public import parse_library_hours_html


def test_v10_outer_li_with_nested_ul_keeps_branch_title_and_schedule() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>氹仔校區圖書館<ul><li>星期一至五 08:30 - 21:00</li></ul></li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == ["氹仔校區圖書館", "星期一至五 08:30 - 21:00"]
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一至五 08:30 - 21:00",
        }
    ]


def test_v10_outer_li_direct_text_is_not_merged_with_child_paragraph() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>分館<p>時間</p></li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == ["分館", "時間"]
    assert parsed["branches"] == []


def test_v10_outer_li_with_child_p_parses_branch() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>金龍校區圖書館<p>星期一至五 09:00 - 18:30</p></li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == ["金龍校區圖書館", "星期一至五 09:00 - 18:30"]
    assert parsed["branches"] == [
        {
            "location": "金龍校區圖書館",
            "schedule": "星期一至五 09:00 - 18:30",
        }
    ]


def test_v10_multiple_nested_branches_are_not_duplicated() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>氹仔校區圖書館
          <ul>
            <li>星期一至五 08:30 - 21:00</li>
            <li>星期六 09:00 - 17:00</li>
          </ul>
        </li>
        <li>金龍校區圖書館
          <p>星期一至五 09:00 - 18:30</p>
          <p>星期日 閉館</p>
        </li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == [
        "氹仔校區圖書館",
        "星期一至五 08:30 - 21:00",
        "星期六 09:00 - 17:00",
        "金龍校區圖書館",
        "星期一至五 09:00 - 18:30",
        "星期日 閉館",
    ]
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一至五 08:30 - 21:00 星期六 09:00 - 17:00",
        },
        {
            "location": "金龍校區圖書館",
            "schedule": "星期一至五 09:00 - 18:30 星期日 閉館",
        },
    ]


def test_v10_outer_li_with_h3_h4_and_table_children_keeps_direct_titles() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>氹仔校區圖書館<h3>星期一至五 08:30 - 21:00</h3></li>
        <li>研究生圖書資訊服務中心（金龍校區）<h4>星期一至五 09:00 - 18:30</h4></li>
        <li>學習共享空間（氹仔校區）<table><tr><td>每日 08:30 - 22:00</td></tr></table></li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一至五 08:30 - 21:00",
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


def test_v10_direct_text_includes_inline_markup_without_child_blocks() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li><strong>氹仔</strong><span>校區圖書館</span><p>星期一至五 08:30 - 21:00</p></li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == ["氹仔校區圖書館", "星期一至五 08:30 - 21:00"]
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一至五 08:30 - 21:00",
        }
    ]


def test_v10_direct_schedule_on_outer_li_combines_with_nested_li() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>氹仔校區圖書館：星期一至五 08:30 - 21:00<ul><li>星期六 09:00 - 17:00</li></ul></li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == [
        "氹仔校區圖書館：星期一至五 08:30 - 21:00",
        "星期六 09:00 - 17:00",
    ]
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館",
            "schedule": "星期一至五 08:30 - 21:00 星期六 09:00 - 17:00",
        }
    ]


def test_v10_block_only_outer_li_does_not_duplicate_child_lines() -> None:
    html = """
    <div class="enter-content">
      <ul>
        <li>
          <p>圖書館（氹仔校區）：星期一至五 08:30 - 21:00</p>
          <p>星期六 09:00 - 17:00</p>
        </li>
      </ul>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == [
        "圖書館（氹仔校區）：星期一至五 08:30 - 21:00",
        "星期六 09:00 - 17:00",
    ]
    assert parsed["branches"] == [
        {
            "location": "圖書館（氹仔校區）",
            "schedule": "星期一至五 08:30 - 21:00 星期六 09:00 - 17:00",
        }
    ]
