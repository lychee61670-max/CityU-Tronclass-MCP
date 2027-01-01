"""Regression tests for v0.9.4 BUG-11 URP table orientation and redaction."""

from __future__ import annotations

import json

import pytest

from cityu_tronclass_mcp.urp_academic import (
    parse_thesis_plan_html,
    sanitize_table_cell_rows,
    sanitize_table_rows,
    sanitize_table_with_header_cells,
    sanitize_table_with_headers,
)
from cityu_tronclass_mcp.urp_records import parse_study_map_html


@pytest.mark.parametrize(
    "header",
    [
        ["備註", ""],
        ["修別", "必修"],
    ],
)
@pytest.mark.parametrize(
    ("label_tag", "value_tag"),
    [("th", "td"), ("td", "td"), ("th", "th")],
)
def test_vertical_empty_or_keyword_first_row_redacts_in_all_sanitize_apis(
    header: list[str],
    label_tag: str,
    value_tag: str,
) -> None:
    label_is_th = label_tag == "th"
    value_is_th = value_tag == "th"
    cell_rows = [
        [(header[0], label_is_th), (header[1], value_is_th)],
        [("姓名", label_is_th), ("林樣例", value_is_th)],
        [("電郵", label_is_th), ("fixture05@example.invalid", value_is_th)],
    ]
    expected_rows = [
        [header[0], header[1]],
        ["姓名", "<redacted>"],
        ["電郵", "<redacted>"],
    ]

    assert sanitize_table_cell_rows(cell_rows) == expected_rows
    assert sanitize_table_rows(
        [
            list(header),
            ["姓名", "林樣例"],
            ["電郵", "fixture05@example.invalid"],
        ]
    ) == expected_rows

    headers, body = sanitize_table_with_headers(
        list(header),
        [["姓名", "林樣例"], ["電郵", "fixture05@example.invalid"]],
    )
    assert headers == list(header)
    assert body == expected_rows[1:]

    cell_headers, cell_body = sanitize_table_with_header_cells(
        cell_rows[0],
        cell_rows[1:],
    )
    assert cell_headers == expected_rows[0]
    assert cell_body == expected_rows[1:]


@pytest.mark.parametrize("header", [["備註", ""], ["修別", "必修"]])
def test_vertical_empty_or_keyword_first_row_parsers_redact_pii(
    header: list[str],
) -> None:
    table_html = f"""
    <table>
      <tr><td>{header[0]}</td><td>{header[1]}</td></tr>
      <tr><td>姓名</td><td>林樣例</td></tr>
      <tr><td>電郵</td><td>fixture05@example.invalid</td></tr>
    </table>
    """
    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"][0] == {
        "headers": list(header),
        "rows": [["姓名", "<redacted>"], ["電郵", "<redacted>"]],
    }
    dumped = json.dumps(plan, ensure_ascii=False)
    assert "林樣例" not in dumped
    assert "fixture05@example.invalid" not in dumped

    study_map = parse_study_map_html(
        f'<div id="content"><label>金融學學士</label>{table_html}</div>'
    )
    assert study_map["tables"] == [
        [
            list(header),
            ["姓名", "<redacted>"],
            ["電郵", "<redacted>"],
        ]
    ]
    study_dump = json.dumps(study_map, ensure_ascii=False)
    assert "林樣例" not in study_dump
    assert "fixture05@example.invalid" not in study_dump


def test_banner_horizontal_table_locates_multi_cell_header_in_all_sanitize_apis() -> None:
    banner = ["個人論文計劃"]
    header_row = ["姓名", "電郵", "狀態"]
    data_row = ["林樣例", "fixture05@example.invalid", "進行中"]
    expected_body = [
        ["姓名", "電郵", "狀態"],
        ["<redacted>", "<redacted>", "進行中"],
    ]

    assert sanitize_table_with_headers(banner, [header_row, data_row]) == (
        ["個人論文計劃"],
        expected_body,
    )
    assert sanitize_table_rows([banner, header_row, data_row]) == [
        ["個人論文計劃"],
        *expected_body,
    ]

    cell_banner = [("個人論文計劃", True)]
    cell_header = [("姓名", True), ("電郵", True), ("狀態", True)]
    cell_data = [("林樣例", False), ("fixture05@example.invalid", False), ("進行中", False)]
    assert sanitize_table_cell_rows([cell_banner, cell_header, cell_data]) == [
        ["個人論文計劃"],
        ["姓名", "電郵", "狀態"],
        ["<redacted>", "<redacted>", "進行中"],
    ]
    cell_headers, cell_body = sanitize_table_with_header_cells(
        cell_banner,
        [cell_header, cell_data],
    )
    assert cell_headers == ["個人論文計劃"]
    assert cell_body == expected_body


def test_banner_horizontal_table_parsers_redact_pii() -> None:
    table_html = """
    <table>
      <tr><th colspan="3">個人論文計劃</th></tr>
      <tr><th>姓名</th><th>電郵</th><th>狀態</th></tr>
      <tr><td>林樣例</td><td>fixture05@example.invalid</td><td>進行中</td></tr>
    </table>
    """
    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"][0] == {
        "headers": ["個人論文計劃"],
        "rows": [
            ["姓名", "電郵", "狀態"],
            ["<redacted>", "<redacted>", "進行中"],
        ],
    }
    dumped = json.dumps(plan, ensure_ascii=False)
    assert "林樣例" not in dumped
    assert "fixture05@example.invalid" not in dumped

    study_map = parse_study_map_html(
        f'<div id="content"><label>金融學學士</label>{table_html}</div>'
    )
    assert study_map["tables"] == [
        [
            ["個人論文計劃"],
            ["姓名", "電郵", "狀態"],
            ["<redacted>", "<redacted>", "進行中"],
        ]
    ]
    study_dump = json.dumps(study_map, ensure_ascii=False)
    assert "林樣例" not in study_dump
    assert "fixture05@example.invalid" not in study_dump


def test_horizontal_table_does_not_flip_when_later_data_looks_like_sensitive_label() -> None:
    rows = [
        ["狀態", "學生姓名", "電郵"],
        ["已完成", "張三", "fixture47@example.invalid"],
        ["電郵確認", "李四", "fixture50@example.invalid"],
    ]
    expected = [
        ["狀態", "學生姓名", "電郵"],
        ["已完成", "<redacted>", "<redacted>"],
        ["電郵確認", "<redacted>", "<redacted>"],
    ]
    assert sanitize_table_rows(rows) == expected
    headers, body = sanitize_table_with_headers(rows[0], rows[1:])
    assert headers == rows[0]
    assert body == expected[1:]

    two_column = [
        ["狀態", "學生姓名"],
        ["已完成", "張三"],
        ["電郵確認", "李四"],
    ]
    assert sanitize_table_rows(two_column) == [
        ["狀態", "學生姓名"],
        ["已完成", "<redacted>"],
        ["電郵確認", "<redacted>"],
    ]
