"""Regression tests for Issue #13 P1-02 URP table redaction orientation handling."""

from __future__ import annotations

import json

import pytest

from cityu_tronclass_mcp.urp_academic import (
    parse_thesis_plan_html,
    sanitize_table_rows,
    sanitize_table_with_headers,
)
from cityu_tronclass_mcp.urp_records import parse_study_map_html


@pytest.mark.parametrize(
    ("label_tag", "value_tag"),
    [("th", "td"), ("td", "td")],
)
def test_vertical_single_sensitive_pair_row_redacted_without_masking_labels(
    label_tag: str,
    value_tag: str,
) -> None:
    thesis_html = f"""
    <div id="content-body"><table>
      <tr><{label_tag}>姓名</{label_tag}><{value_tag}>張三</{value_tag}></tr>
      <tr><{label_tag}>專業</{label_tag}><{value_tag}>金融學</{value_tag}></tr>
    </table></div>
    """
    plan = parse_thesis_plan_html(thesis_html)
    assert plan["tables"][0] == {
        "headers": ["姓名", "<redacted>"],
        "rows": [["專業", "金融學"]],
    }
    assert "張三" not in json.dumps(plan, ensure_ascii=False)

    study_html = f"""
    <div id="content">
      <label>金融學學士</label>
      <table>
        <tr><{label_tag}>姓名</{label_tag}><{value_tag}>張三</{value_tag}></tr>
        <tr><{label_tag}>電郵</{label_tag}><{value_tag}>fixture47@example.invalid</{value_tag}></tr>
        <tr><{label_tag}>專業</{label_tag}><{value_tag}>金融學</{value_tag}></tr>
      </table>
    </div>
    """
    study_map = parse_study_map_html(study_html)
    assert study_map["tables"] == [
        [
            ["姓名", "<redacted>"],
            ["電郵", "<redacted>"],
            ["專業", "金融學"],
        ]
    ]
    dumped = json.dumps(study_map, ensure_ascii=False)
    assert "張三" not in dumped
    assert "fixture47@example.invalid" not in dumped


def test_vertical_single_row_table_and_email_value_with_email_substring() -> None:
    thesis = parse_thesis_plan_html(
        """
        <div id="content-body"><table>
          <tr><td>姓名</td><td>張三</td></tr>
        </table></div>
        """
    )
    assert thesis["tables"] == [{"headers": ["姓名", "<redacted>"], "rows": []}]

    single = parse_study_map_html(
        """
        <div id="content"><label>金融學學士</label><table>
          <tr><th>姓名</th><td>張三</td></tr>
        </table></div>
        """
    )
    assert single["tables"] == [[["姓名", "<redacted>"]]]
    assert sanitize_table_rows([["電郵", "fixture53@example.invalid", "專業", "金融學"]]) == [
        ["電郵", "<redacted>", "專業", "金融學"]
    ]


def test_vertical_table_sensitive_key_in_later_row() -> None:
    rows = [["學院", "金融學院"], ["姓名", "張三"]]
    assert sanitize_table_rows(rows) == [
        ["學院", "金融學院"],
        ["姓名", "<redacted>"],
    ]


@pytest.mark.parametrize(
    ("label_tag", "value_tag"),
    [("th", "td"), ("td", "td")],
)
def test_vertical_four_column_pairs_preserve_labels(
    label_tag: str,
    value_tag: str,
) -> None:
    thesis_html = f"""
    <div id="content-body"><table>
      <tr>
        <{label_tag}>學院</{label_tag}><{value_tag}>金融學院</{value_tag}>
        <{label_tag}>姓名</{label_tag}><{value_tag}>張三</{value_tag}>
      </tr>
      <tr>
        <{label_tag}>專業</{label_tag}><{value_tag}>金融學</{value_tag}>
        <{label_tag}>指導教授</{label_tag}><{value_tag}>李四</{value_tag}>
      </tr>
    </table></div>
    """
    plan = parse_thesis_plan_html(thesis_html)
    assert plan["tables"][0] == {
        "headers": ["學院", "金融學院", "姓名", "<redacted>"],
        "rows": [["專業", "金融學", "指導教授", "李四"]],
    }
    assert "張三" not in json.dumps(plan, ensure_ascii=False)
    assert "專業" in plan["tables"][0]["rows"][0]
    assert "指導教授" in plan["tables"][0]["rows"][0]

    study_html = thesis_html.replace('id="content-body"', 'id="content"').replace(
        '<div id="content">',
        '<div id="content"><label>金融學學士</label>',
    )
    study_map = parse_study_map_html(study_html)
    assert study_map["tables"] == [
        [
            ["學院", "金融學院", "姓名", "<redacted>"],
            ["專業", "金融學", "指導教授", "李四"],
        ]
    ]
    assert "張三" not in json.dumps(study_map, ensure_ascii=False)


def test_horizontal_data_row_sensitive_word_does_not_flip_table() -> None:
    thesis_html = """
    <div id="content-body"><table>
      <tr><th>狀態</th><th>學生姓名</th><th>電郵</th></tr>
      <tr><td>已完成</td><td>張三</td><td>fixture47@example.invalid</td></tr>
      <tr><td>電郵確認</td><td>李四</td><td>fixture50@example.invalid</td></tr>
    </table></div>
    """
    plan = parse_thesis_plan_html(thesis_html)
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

    study_html = thesis_html.replace('id="content-body"', 'id="content"').replace(
        '<div id="content">',
        '<div id="content"><label>金融學學士</label>',
    )
    study_map = parse_study_map_html(study_html)
    assert study_map["tables"] == [
        [
            ["狀態", "學生姓名", "電郵"],
            ["已完成", "<redacted>", "<redacted>"],
            ["電郵確認", "<redacted>", "<redacted>"],
        ]
    ]
    study_dump = json.dumps(study_map, ensure_ascii=False)
    for secret in ("張三", "李四", "fixture47@example.invalid", "fixture50@example.invalid"):
        assert secret not in study_dump


def test_horizontal_all_td_data_row_sensitive_word_does_not_flip_table() -> None:
    rows = [
        ["狀態", "學生姓名", "電郵"],
        ["已完成", "張三", "fixture47@example.invalid"],
        ["電郵確認", "李四", "fixture50@example.invalid"],
    ]
    assert sanitize_table_rows(rows) == [
        ["狀態", "學生姓名", "電郵"],
        ["已完成", "<redacted>", "<redacted>"],
        ["電郵確認", "<redacted>", "<redacted>"],
    ]

    wide_rows = [
        ["狀態", "學生姓名", "電郵", "備註"],
        ["已完成", "張三", "fixture47@example.invalid", "無"],
        ["電郵確認", "李四", "fixture50@example.invalid", "已通知"],
    ]
    assert sanitize_table_rows(wide_rows) == [
        ["狀態", "學生姓名", "電郵", "備註"],
        ["已完成", "<redacted>", "<redacted>", "無"],
        ["電郵確認", "<redacted>", "<redacted>", "已通知"],
    ]
    headers, body = sanitize_table_with_headers(wide_rows[0], wide_rows[1:])
    assert headers == ["狀態", "學生姓名", "電郵", "備註"]
    assert body == [
        ["已完成", "<redacted>", "<redacted>", "無"],
        ["電郵確認", "<redacted>", "<redacted>", "已通知"],
    ]


def test_horizontal_header_name_subject_credits_not_misclassified_vertical() -> None:
    rows = [["姓名", "科目", "學分"], ["張三", "金融學", "3"]]
    assert sanitize_table_rows(rows) == [
        ["姓名", "科目", "學分"],
        ["<redacted>", "金融學", "3"],
    ]
    headers, body = sanitize_table_with_headers(rows[0], [rows[1]])
    assert headers == ["姓名", "科目", "學分"]
    assert body == [["<redacted>", "金融學", "3"]]

    plan = parse_thesis_plan_html(
        """
        <div id="content-body"><table>
          <tr><th>姓名</th><th>科目</th><th>學分</th></tr>
          <tr><td>張三</td><td>金融學</td><td>3</td></tr>
        </table></div>
        """
    )
    assert plan["tables"][0] == {
        "headers": ["姓名", "科目", "學分"],
        "rows": [["<redacted>", "金融學", "3"]],
    }


def test_horizontal_four_column_header_not_misclassified_vertical() -> None:
    rows = [
        ["姓名", "科目", "電郵", "狀態"],
        ["張三", "金融", "fixture54@example.invalid", "已完成"],
    ]
    assert sanitize_table_rows(rows) == [
        ["姓名", "科目", "電郵", "狀態"],
        ["<redacted>", "金融", "<redacted>", "已完成"],
    ]
    headers, body = sanitize_table_with_headers(rows[0], [rows[1]])
    assert headers == ["姓名", "科目", "電郵", "狀態"]
    assert body == [["<redacted>", "金融", "<redacted>", "已完成"]]

    plan = parse_thesis_plan_html(
        """
        <div id="content-body"><table>
          <tr><td>姓名</td><td>科目</td><td>電郵</td><td>狀態</td></tr>
          <tr><td>張三</td><td>金融</td><td>fixture54@example.invalid</td><td>已完成</td></tr>
        </table></div>
        """
    )
    assert plan["tables"][0] == {
        "headers": ["姓名", "科目", "電郵", "狀態"],
        "rows": [["<redacted>", "金融", "<redacted>", "已完成"]],
    }


def test_vertical_pair_scanning_preserves_label_after_sensitive_value() -> None:
    rows = [["姓名", "張三", "狀態", "電郵確認", "指導教授", "李四"]]
    assert sanitize_table_rows(rows) == [["姓名", "<redacted>", "狀態", "電郵確認", "指導教授", "李四"]]


def test_sanitize_table_with_headers_vertical_contract() -> None:
    headers, body = sanitize_table_with_headers(["姓名", "張三"], [["專業", "金融學"]])
    assert headers == ["姓名", "<redacted>"]
    assert body == [["專業", "金融學"]]

    headers4, body4 = sanitize_table_with_headers(
        ["學院", "金融學院", "姓名", "張三"],
        [["專業", "金融學", "指導教授", "李四"]],
    )
    assert headers4 == ["學院", "金融學院", "姓名", "<redacted>"]
    assert body4 == [["專業", "金融學", "指導教授", "李四"]]
