"""Regression tests for Issue #13 P1-02 URP table orientation and redaction."""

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


def _study_map_wrap(table_html: str) -> str:
    return f'<div id="content"><label>金融學學士</label>{table_html}</div>'


@pytest.mark.parametrize(
    ("label_tag", "value_tag"),
    [("th", "td"), ("td", "td"), ("th", "th")],
)
def test_vertical_single_sensitive_row_redacts_value_and_preserves_labels(
    label_tag: str,
    value_tag: str,
) -> None:
    table_html = f"""
    <table>
      <tr><{label_tag}>姓名</{label_tag}><{value_tag}>張三</{value_tag}></tr>
      <tr><{label_tag}>專業</{label_tag}><{value_tag}>金融學</{value_tag}></tr>
    </table>
    """
    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"][0] == {
        "headers": ["姓名", "<redacted>"],
        "rows": [["專業", "金融學"]],
    }
    assert "張三" not in json.dumps(plan, ensure_ascii=False)

    study_map = parse_study_map_html(_study_map_wrap(table_html))
    assert study_map["tables"] == [
        [
            ["姓名", "<redacted>"],
            ["專業", "金融學"],
        ]
    ]
    assert "張三" not in json.dumps(study_map, ensure_ascii=False)


@pytest.mark.parametrize(
    ("label_tag", "value_tag"),
    [("th", "td"), ("td", "td")],
)
def test_vertical_four_column_pairs_redact_later_sensitive_pair(
    label_tag: str,
    value_tag: str,
) -> None:
    table_html = f"""
    <table>
      <tr>
        <{label_tag}>學院</{label_tag}><{value_tag}>金融學院</{value_tag}>
        <{label_tag}>姓名</{label_tag}><{value_tag}>張三</{value_tag}>
      </tr>
      <tr>
        <{label_tag}>專業</{label_tag}><{value_tag}>金融學</{value_tag}>
        <{label_tag}>指導教授</{label_tag}><{value_tag}>李四</{value_tag}>
      </tr>
    </table>
    """
    plan = parse_thesis_plan_html(f'<div id="content-body">{table_html}</div>')
    assert plan["tables"][0] == {
        "headers": ["學院", "金融學院", "姓名", "<redacted>"],
        "rows": [["專業", "金融學", "指導教授", "李四"]],
    }
    dumped = json.dumps(plan, ensure_ascii=False)
    assert "張三" not in dumped
    assert "專業" in dumped
    assert "指導教授" in dumped

    study_map = parse_study_map_html(_study_map_wrap(table_html))
    assert study_map["tables"] == [
        [
            ["學院", "金融學院", "姓名", "<redacted>"],
            ["專業", "金融學", "指導教授", "李四"],
        ]
    ]


def test_vertical_sensitive_key_in_later_row_scans_all_pairs() -> None:
    rows = [["學院", "金融學院"], ["姓名", "張三"], ["電郵", "fixture47@example.invalid"]]
    assert sanitize_table_rows(rows) == [
        ["學院", "金融學院"],
        ["姓名", "<redacted>"],
        ["電郵", "<redacted>"],
    ]
    assert sanitize_table_cell_rows(
        [
            [("學院", False), ("金融學院", False)],
            [("姓名", False), ("張三", False)],
        ]
    ) == [["學院", "金融學院"], ["姓名", "<redacted>"]]


def test_vertical_pair_scan_keeps_status_and_non_sensitive_labels() -> None:
    assert sanitize_table_rows([["姓名", "張三", "狀態", "電郵確認", "指導教授", "李四"]]) == [
        ["姓名", "<redacted>", "狀態", "電郵確認", "指導教授", "李四"]
    ]

    assert sanitize_table_rows([["電郵", "fixture53@example.invalid", "專業", "金融學"]]) == [
        ["電郵", "<redacted>", "專業", "金融學"]
    ]


def test_vertical_all_th_table_with_sensitive_pair_is_redacted() -> None:
    rows = [
        [("姓名", True), ("張三", True)],
        [("專業", True), ("金融學", True)],
    ]
    assert sanitize_table_cell_rows(rows) == [
        ["姓名", "<redacted>"],
        ["專業", "金融學"],
    ]


@pytest.mark.parametrize("header_tag", ["th", "td"])
def test_horizontal_sensitive_status_word_in_data_row_never_flips_table(
    header_tag: str,
) -> None:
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
    dumped = json.dumps(plan, ensure_ascii=False)
    for secret in ("張三", "李四", "fixture47@example.invalid", "fixture50@example.invalid"):
        assert secret not in dumped

    study_map = parse_study_map_html(_study_map_wrap(table_html))
    assert study_map["tables"] == [
        [
            ["狀態", "學生姓名", "電郵"],
            ["已完成", "<redacted>", "<redacted>"],
            ["電郵確認", "<redacted>", "<redacted>"],
        ]
    ]
    assert "李四" not in json.dumps(study_map, ensure_ascii=False)


def test_horizontal_four_column_unknown_headers_do_not_flip_to_vertical() -> None:
    rows = [
        ["階段", "學生姓名", "電郵", "備註"],
        ["電郵確認", "張三", "fixture47@example.invalid", "已完成"],
    ]
    assert sanitize_table_rows(rows) == [
        ["階段", "學生姓名", "電郵", "備註"],
        ["電郵確認", "<redacted>", "<redacted>", "已完成"],
    ]
    headers, body = sanitize_table_with_headers(rows[0], [rows[1]])
    assert headers == ["階段", "學生姓名", "電郵", "備註"]
    assert body == [["電郵確認", "<redacted>", "<redacted>", "已完成"]]

    # Even an unfamiliar label must not disable column redaction or mask headers.
    unknown = [
        ["階段X", "學生姓名", "電郵", "備註"],
        ["電郵確認", "張三", "fixture47@example.invalid", "已完成"],
    ]
    assert sanitize_table_rows(unknown) == [
        ["階段X", "學生姓名", "電郵", "備註"],
        ["電郵確認", "<redacted>", "<redacted>", "已完成"],
    ]


def test_horizontal_two_column_unknown_label_not_masked() -> None:
    assert sanitize_table_rows([["姓名", "自傳"], ["張三", "hello"]]) == [
        ["姓名", "自傳"],
        ["<redacted>", "hello"],
    ]
    assert sanitize_table_rows([["姓名", "個人簡介"], ["張三", "hello"]]) == [
        ["姓名", "個人簡介"],
        ["<redacted>", "hello"],
    ]


def test_horizontal_header_name_subject_credits_and_mixed_tags() -> None:
    rows = [["姓名", "科目", "學分"], ["張三", "金融學", "3"]]
    assert sanitize_table_rows(rows) == [
        ["姓名", "科目", "學分"],
        ["<redacted>", "金融學", "3"],
    ]
    headers, body = sanitize_table_with_headers(rows[0], [rows[1]])
    assert headers == ["姓名", "科目", "學分"]
    assert body == [["<redacted>", "金融學", "3"]]

    mixed_tags = [
        [("狀態", True), ("學生姓名", False), ("電郵", False)],
        [("電郵確認", False), ("張三", False), ("fixture47@example.invalid", False)],
    ]
    assert sanitize_table_cell_rows(mixed_tags) == [
        ["狀態", "學生姓名", "電郵"],
        ["電郵確認", "<redacted>", "<redacted>"],
    ]


def test_horizontal_four_column_header_all_td_redacts_only_sensitive_columns() -> None:
    rows = [
        ["姓名", "科目", "電郵", "狀態"],
        ["張三", "金融", "fixture47@example.invalid", "已完成"],
    ]
    headers, body = sanitize_table_with_headers(rows[0], [rows[1]])
    assert headers == ["姓名", "科目", "電郵", "狀態"]
    assert body == [["<redacted>", "金融", "<redacted>", "已完成"]]

    plan = parse_thesis_plan_html(
        """
        <div id="content-body"><table>
          <tr><td>姓名</td><td>科目</td><td>電郵</td><td>狀態</td></tr>
          <tr><td>張三</td><td>金融</td><td>fixture47@example.invalid</td><td>已完成</td></tr>
        </table></div>
        """
    )
    assert plan["tables"][0] == {
        "headers": ["姓名", "科目", "電郵", "狀態"],
        "rows": [["<redacted>", "金融", "<redacted>", "已完成"]],
    }


def test_sanitize_table_with_header_cells_vertical_contract() -> None:
    headers, body = sanitize_table_with_header_cells(
        [("學院", True), ("金融學院", False), ("姓名", True), ("張三", False)],
        [[("專業", True), ("金融學", False), ("指導教授", True), ("李四", False)]],
    )
    assert headers == ["學院", "金融學院", "姓名", "<redacted>"]
    assert body == [["專業", "金融學", "指導教授", "李四"]]

    headers_h, body_h = sanitize_table_with_header_cells(
        [("狀態", True), ("學生姓名", True), ("電郵", True)],
        [[("電郵確認", False), ("張三", False), ("fixture47@example.invalid", False)]],
    )
    assert headers_h == ["狀態", "學生姓名", "電郵"]
    assert body_h == [["電郵確認", "<redacted>", "<redacted>"]]
