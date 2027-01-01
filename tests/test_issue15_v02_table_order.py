"""Regression tests for Issue #15 V-02 URP table orientation ordering."""

from __future__ import annotations

import json

import pytest

from cityu_tronclass_mcp.urp_academic import (
    parse_thesis_plan_html,
    sanitize_table_cell_rows,
    sanitize_table_with_header_cells,
)
from cityu_tronclass_mcp.urp_records import parse_study_map_html


@pytest.mark.parametrize(
    ("headers", "data", "expected_data"),
    [
        (["姓名", ""], ["林樣例", "已提交"], ["<redacted>", "已提交"]),
        (
            ["姓名", "", "電郵", ""],
            ["林樣例", "查看", "fixture05@example.invalid", "編輯"],
            ["<redacted>", "查看", "<redacted>", "編輯"],
        ),
        (
            ["姓名", "電郵", "", "狀態"],
            ["林樣例", "fixture05@example.invalid", "查看", "已完成"],
            ["<redacted>", "<redacted>", "查看", "已完成"],
        ),
    ],
)
def test_horizontal_empty_th_operation_columns_redact_in_th_aware_apis(
    headers: list[str],
    data: list[str],
    expected_data: list[str],
) -> None:
    header_cells = [(text, True) for text in headers]
    data_cells = [(text, False) for text in data]
    expected_rows = [headers, expected_data]

    assert sanitize_table_cell_rows([header_cells, data_cells]) == expected_rows
    assert sanitize_table_with_header_cells(header_cells, [data_cells]) == (
        headers,
        [expected_data],
    )


@pytest.mark.parametrize(
    ("header_html", "data_html", "expected"),
    [
        (
            "<th>姓名</th><th></th>",
            "<td>林樣例</td><td>已提交</td>",
            [["姓名", ""], ["<redacted>", "已提交"]],
        ),
        (
            "<th>姓名</th><th></th><th>電郵</th><th></th>",
            "<td>林樣例</td><td>查看</td><td>fixture05@example.invalid</td><td>編輯</td>",
            [
                ["姓名", "", "電郵", ""],
                ["<redacted>", "查看", "<redacted>", "編輯"],
            ],
        ),
    ],
)
def test_issue15_v02_parsers_column_redact_horizontal_table(
    header_html: str,
    data_html: str,
    expected: list[list[str]],
) -> None:
    table_html = f"<table><tr>{header_html}</tr><tr>{data_html}</tr></table>"

    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"] == [{"headers": expected[0], "rows": [expected[1]]}]

    study_map = parse_study_map_html(
        f'<div id="content"><label>金融學學士</label>{table_html}</div>'
    )
    assert study_map["tables"] == [expected]

    dumped = json.dumps(plan, ensure_ascii=False) + json.dumps(study_map, ensure_ascii=False)
    assert "林樣例" not in dumped
    assert "fixture05@example.invalid" not in dumped


def test_banner_horizontal_table_with_empty_th_operation_columns_redacts() -> None:
    rows = [
        [("個人論文計劃", True)],
        [("姓名", True), ("", True), ("電郵", True), ("", True)],
        [
            ("林樣例", False),
            ("查看", False),
            ("fixture05@example.invalid", False),
            ("編輯", False),
        ],
    ]
    expected = [
        ["個人論文計劃"],
        ["姓名", "", "電郵", ""],
        ["<redacted>", "查看", "<redacted>", "編輯"],
    ]

    assert sanitize_table_cell_rows(rows) == expected
    headers, body = sanitize_table_with_header_cells(rows[0], rows[1:])
    assert headers == expected[0]
    assert body == expected[1:]


@pytest.mark.parametrize(
    ("label_tag", "value_tag"),
    [("th", "td"), ("td", "td"), ("th", "th"), ("td", "th")],
)
def test_vertical_empty_value_pair_rows_still_redact(
    label_tag: str,
    value_tag: str,
) -> None:
    label_is_th = label_tag == "th"
    value_is_th = value_tag == "th"
    rows = [
        [("備註", label_is_th), ("", value_is_th)],
        [("姓名", label_is_th), ("林樣例", value_is_th)],
        [("電郵", label_is_th), ("fixture05@example.invalid", value_is_th)],
    ]
    expected = [["備註", ""], ["姓名", "<redacted>"], ["電郵", "<redacted>"]]

    assert sanitize_table_cell_rows(rows) == expected
    headers, body = sanitize_table_with_header_cells(rows[0], rows[1:])
    assert headers == expected[0]
    assert body == expected[1:]


def test_vertical_keyword_first_row_all_th_table_still_redacts() -> None:
    rows = [
        [("修別", True), ("必修", True)],
        [("姓名", True), ("林樣例", True)],
        [("電郵", True), ("fixture05@example.invalid", True)],
    ]
    expected = [["修別", "必修"], ["姓名", "<redacted>"], ["電郵", "<redacted>"]]

    assert sanitize_table_cell_rows(rows) == expected
    headers, body = sanitize_table_with_header_cells(rows[0], rows[1:])
    assert headers == expected[0]
    assert body == expected[1:]


def test_vertical_all_th_table_still_redacts_in_parsers() -> None:
    table_html = """
    <table>
      <tr><th>姓名</th><th>林樣例</th></tr>
      <tr><th>電郵</th><th>fixture05@example.invalid</th></tr>
    </table>
    """
    expected = [["姓名", "<redacted>"], ["電郵", "<redacted>"]]

    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"] == [{"headers": expected[0], "rows": [expected[1]]}]

    study_map = parse_study_map_html(
        f'<div id="content"><label>金融學學士</label>{table_html}</div>'
    )
    assert study_map["tables"] == [expected]

    dumped = json.dumps(plan, ensure_ascii=False) + json.dumps(study_map, ensure_ascii=False)
    assert "林樣例" not in dumped
    assert "fixture05@example.invalid" not in dumped


@pytest.mark.parametrize("header_tag", ["th", "td"])
def test_horizontal_later_sensitive_word_does_not_flip_orientation(header_tag: str) -> None:
    table_html = f"""
    <table>
      <tr>
        <{header_tag}>狀態</{header_tag}>
        <{header_tag}>學生姓名</{header_tag}>
        <{header_tag}>電郵</{header_tag}>
      </tr>
      <tr><td>已完成</td><td>張三</td><td>fixture47@example.invalid</td></tr>
      <tr><td>電郵確認</td><td>李四</td><td>fixture50@example.invalid</td></tr>
    </table>
    """
    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"][0] == {
        "headers": ["狀態", "學生姓名", "電郵"],
        "rows": [
            ["已完成", "<redacted>", "<redacted>"],
            ["電郵確認", "<redacted>", "<redacted>"],
        ],
    }
