"""Regression tests for v0.9.4 BUG-13 thesis plan hidden/nested table parsing."""

from __future__ import annotations

from cityu_tronclass_mcp.urp_academic import parse_thesis_plan_html


def test_hidden_no_plan_and_hidden_table_or_link_are_stripped_before_parsing() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <div style="display: none">目前暫無計畫</div>
          <div hidden>
            <table><tr><td>隱藏表格</td></tr></table>
            <a href="/thesisManagement/Plan/Hidden">隱藏連結</a>
          </div>
          <table>
            <tr><th>階段</th><th>進度</th></tr>
            <tr><td>開題</td><td>進行中</td></tr>
          </table>
          <a href="/thesisManagement/Plan/Visible">查看計劃</a>
        </div>
        """
    )

    assert plan == {
        "has_plan": True,
        "message": "已取得論文計劃資料",
        "tables": [
            {
                "headers": ["階段", "進度"],
                "rows": [["開題", "進行中"]],
            }
        ],
        "links": [
            {
                "text": "查看計劃",
                "path": "/thesisManagement/Plan/Visible",
            }
        ],
    }


def test_visible_no_plan_without_nonempty_table_keeps_no_plan_state() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <h3>目前暫無計畫</h3>
          <table><tr><td></td></tr></table>
        </div>
        """
    )

    assert plan == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }


def test_nonempty_plan_table_wins_over_stray_visible_no_plan_text() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <p>目前暫無計畫（範例文字）</p>
          <table>
            <tr><th>階段</th><th>進度</th></tr>
            <tr><td>初稿</td><td>已提交</td></tr>
          </table>
        </div>
        """
    )

    assert plan["has_plan"] is True
    assert plan["message"] == "已取得論文計劃資料"
    assert plan["tables"] == [
        {
            "headers": ["階段", "進度"],
            "rows": [["初稿", "已提交"]],
        }
    ]


def test_nested_table_uses_direct_rows_and_cells_without_duplicate_flattening() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <thead>
              <tr><th>階段</th><th>進度</th></tr>
            </thead>
            <tbody>
              <tr>
                <td>開題</td>
                <td>初稿
                  <table>
                    <thead><tr><th>子階段</th><th>備註</th></tr></thead>
                    <tbody><tr><td>初稿</td><td>已完成</td></tr></tbody>
                  </table>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        """
    )

    assert plan["tables"] == [
        {
            "headers": ["階段", "進度"],
            "rows": [["開題", "初稿"]],
        },
        {
            "headers": ["子階段", "備註"],
            "rows": [["初稿", "已完成"]],
        },
    ]


def test_issue_repro_nested_table_is_not_flattened_into_outer_cells() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table>
            <tr><th>階段</th><th>進度</th></tr>
            <tr>
              <td>開題</td>
              <td>初稿<table><tr><td>初稿</td></tr></table></td>
            </tr>
          </table>
        </div>
        """
    )

    assert plan["tables"] == [
        {
            "headers": ["階段", "進度"],
            "rows": [["開題", "初稿"]],
        },
        {
            "headers": ["初稿"],
            "rows": [],
        },
    ]
