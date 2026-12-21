"""Regression tests for Issue #15 V-03 thesis plan placeholder tables with headers."""

from __future__ import annotations

from cityu_tronclass_mcp.urp_academic import parse_thesis_plan_html


def test_issue15_v03_normal_header_placeholder_table_is_not_a_plan() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <thead><tr><th>論文題目</th><th>狀態</th></tr></thead>
            <tbody><tr><td colspan="2">目前暫無計畫</td></tr></tbody>
          </table>
        </div>
        """
    )

    assert plan == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }


def test_issue15_v03_body_nonempty_cells_only_need_to_match_markers() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <tr><th>論文題目</th><th>狀態</th></tr>
            <tr><td>目前暫無計畫</td><td></td></tr>
          </table>
        </div>
        """
    )

    assert plan["has_plan"] is False
    assert plan["tables"] == []


def test_issue15_v03_placeholder_is_detected_before_sensitive_header_redaction() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <thead><tr><th>姓名</th><th>論文題目</th><th>狀態</th></tr></thead>
            <tbody><tr><td colspan="3">目前暫無計畫</td></tr></tbody>
          </table>
        </div>
        """
    )

    assert plan == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }


def test_issue15_v03_header_only_placeholder_still_uses_original_header_check() -> None:
    placeholder = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table><tr><th>目前暫無計畫</th></tr></table>
        </div>
        """
    )
    assert placeholder == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }

    sensitive_header_placeholder = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table><tr><th>姓名：目前暫無計畫</th></tr></table>
        </div>
        """
    )
    assert sensitive_header_placeholder == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }

    header_only = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table><tr><th>論文題目</th><th>狀態</th></tr></table>
        </div>
        """
    )
    assert header_only == {
        "has_plan": True,
        "message": "已取得論文計劃資料",
        "tables": [{"headers": ["論文題目", "狀態"], "rows": []}],
        "links": [],
    }


def test_issue15_v03_real_plan_table_wins_over_stray_no_plan_copy() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <p>目前暫無計畫（僅為範例說明）</p>
          <table>
            <tr><th>論文題目</th><th>狀態</th></tr>
            <tr><td>畢業論文 A</td><td>進行中</td></tr>
          </table>
        </div>
        """
    )

    assert plan == {
        "has_plan": True,
        "message": "已取得論文計劃資料",
        "tables": [
            {
                "headers": ["論文題目", "狀態"],
                "rows": [["畢業論文 A", "進行中"]],
            }
        ],
        "links": [],
    }


def test_issue15_v03_table_with_real_body_cell_is_not_skipped_as_placeholder() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <tr><th>論文題目</th><th>狀態</th></tr>
            <tr><td>畢業論文 A</td><td>進行中</td></tr>
            <tr><td>目前暫無計畫</td><td></td></tr>
          </table>
        </div>
        """
    )

    assert plan["has_plan"] is True
    assert plan["tables"] == [
        {
            "headers": ["論文題目", "狀態"],
            "rows": [
                ["畢業論文 A", "進行中"],
                ["目前暫無計畫", ""],
            ],
        }
    ]


def test_issue15_v03_nested_placeholder_table_is_skipped_independently() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <thead><tr><th>論文題目</th><th>狀態</th></tr></thead>
            <tbody>
              <tr>
                <td>畢業論文 A</td>
                <td>
                  進行中
                  <table>
                    <thead><tr><th>論文題目</th><th>狀態</th></tr></thead>
                    <tbody><tr><td colspan="2">目前暫無計畫</td></tr></tbody>
                  </table>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        """
    )

    assert plan == {
        "has_plan": True,
        "message": "已取得論文計劃資料",
        "tables": [
            {
                "headers": ["論文題目", "狀態"],
                "rows": [["畢業論文 A", "進行中"]],
            }
        ],
        "links": [],
    }
