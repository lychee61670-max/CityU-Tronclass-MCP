"""Regression tests for Issue #15 V-11: parenthesized schedule labels in branch names."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp import library_public
from cityu_tronclass_mcp.library_public import parse_library_hours_html


def test_v11_parenthesized_schedule_labels_open_branches() -> None:
    html = """
    <div class="enter-content">
      <p>氹仔校區圖書館（平日）</p>
      <p>08:30 - 21:00</p>
      <p>學習共享空間（週末）</p>
      <p>09:00 - 17:00</p>
      <p>金龍校區圖書館（週一至週五）：09:00 - 18:30</p>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["lines"] == [
        "氹仔校區圖書館（平日）",
        "08:30 - 21:00",
        "學習共享空間（週末）",
        "09:00 - 17:00",
        "金龍校區圖書館（週一至週五）：09:00 - 18:30",
    ]
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館（平日）",
            "schedule": "08:30 - 21:00",
        },
        {
            "location": "學習共享空間（週末）",
            "schedule": "09:00 - 17:00",
        },
        {
            "location": "金龍校區圖書館（週一至週五）",
            "schedule": "09:00 - 18:30",
        },
    ]


@pytest.mark.parametrize(
    "name",
    [
        "氹仔校區圖書館（平日）",
        "學習共享空間（週末）",
        "金龍校區圖書館（週一至週五）",
        "氹仔校區圖書館(平日)",
    ],
)
def test_v11_is_branch_name_checks_schedule_on_parenthesis_free_core(name: str) -> None:
    assert library_public._is_branch_name(name) is True


@pytest.mark.parametrize(
    "name",
    [
        "",
        "（氹仔校區）",
        "（氹仔校區）星期六 09:00 - 17:00",
        "星期一至五（氹仔校區）",
        "每日 08:30 - 22:00（氹仔校區）",
        "08:30 - 17:00 金龍校區圖書館",
        "平日的氹仔校區圖書館",
    ],
)
def test_v11_is_branch_name_rejects_pure_schedule_and_empty_core(name: str) -> None:
    assert library_public._is_branch_name(name) is False


def test_v11_pure_schedule_and_parenthesized_campus_line_do_not_open_branch() -> None:
    html = """
    <div class="enter-content">
      <p>氹仔校區圖書館（平日）</p>
      <p>星期一至五 08:30 - 21:00（氹仔校區）</p>
      <p>（氹仔校區）星期六 09:00 - 17:00</p>
      <p>每日 10:00 - 18:00 校區</p>
      <p>（平日）08:30 - 17:00 金龍校區圖書館</p>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館（平日）",
            "schedule": (
                "星期一至五 08:30 - 21:00（氹仔校區） "
                "（氹仔校區）星期六 09:00 - 17:00 "
                "每日 10:00 - 18:00 校區 "
                "（平日）08:30 - 17:00 金龍校區圖書館"
            ),
        }
    ]


def test_v11_mixed_colon_and_no_colon_headings_keep_schedules() -> None:
    html = """
    <div class="enter-content">
      <p>氹仔校區圖書館（平日） 星期一至五 08:30 - 21:00</p>
      <p>星期六 09:00 - 17:00</p>
      <p>學習共享空間（週末）：星期六 09:00 - 17:00</p>
      <p>星期日 閉館</p>
      <p>金龍校區圖書館（週一至週五）</p>
      <p>星期一至五 09:00 - 18:30</p>
    </div>
    """
    parsed = parse_library_hours_html(html)
    assert parsed["branches"] == [
        {
            "location": "氹仔校區圖書館（平日）",
            "schedule": "星期一至五 08:30 - 21:00 星期六 09:00 - 17:00",
        },
        {
            "location": "學習共享空間（週末）",
            "schedule": "星期六 09:00 - 17:00 星期日 閉館",
        },
        {
            "location": "金龍校區圖書館（週一至週五）",
            "schedule": "星期一至五 09:00 - 18:30",
        },
    ]


def test_v11_parenthesized_labels_work_with_nested_li_and_table_rows() -> None:
    nested_html = """
    <div class="enter-content">
      <ul>
        <li>氹仔校區圖書館（平日）<ul><li>星期一至五 08:30 - 21:00</li></ul></li>
        <li>學習共享空間（週末）<p>星期六 09:00 - 17:00</p></li>
      </ul>
    </div>
    """
    nested = parse_library_hours_html(nested_html)
    assert nested["branches"] == [
        {
            "location": "氹仔校區圖書館（平日）",
            "schedule": "星期一至五 08:30 - 21:00",
        },
        {
            "location": "學習共享空間（週末）",
            "schedule": "星期六 09:00 - 17:00",
        },
    ]

    table_html = """
    <div class="enter-content">
      <table>
        <tr><td>金龍校區圖書館（週一至週五）</td></tr>
        <tr><td>09:00 - 18:30</td></tr>
      </table>
    </div>
    """
    table = parse_library_hours_html(table_html)
    assert table["branches"] == [
        {
            "location": "金龍校區圖書館（週一至週五）",
            "schedule": "09:00 - 18:30",
        }
    ]
