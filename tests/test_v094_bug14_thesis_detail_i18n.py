"""Regression tests for v0.9.4 BUG-14 thesis detail multilingual labels."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import parse_thesis_detail_html

FIELD_VALUES = {
    "author": "作者甲",
    "advisor": "指導乙",
    "college": "數據科學學院",
    "program": "理學碩士課程",
    "degree": "碩士",
    "graduation_year": "2026",
    "title_cn": "論文中文題目甲",
    "title_en": "English Thesis Title A",
    "keywords_cn": "中文關鍵詞甲；關鍵詞乙",
    "keywords_en": "English keyword A; keyword B",
    "fulltext_status": "公開日期：29/5/2027",
    "abstract_cn": "中文摘要內容甲。",
    "abstract_en": "English abstract content A.",
}


def _detail_html(rows: list[tuple[str, str]]) -> str:
    body = "\n".join(
        f'<div class="tr"><div class="th"><label>{label}</label></div>'
        f'<div class="td">{value}</div></div>'
        for label, value in rows
    )
    return f'<div class="rwdtable topic">{body}</div>'


TRADITIONAL_LABELS = {
    "author": "作者",
    "advisor": "指導教授",
    "college": "學院",
    "program": "課程",
    "degree": "學位類別",
    "graduation_year": "畢業學年度",
    "title_cn": "論文中文題目",
    "title_en": "論文英文題目",
    "keywords_cn": "中文關鍵詞",
    "keywords_en": "英文關鍵詞",
    "fulltext_status": "電子全文",
    "abstract_cn": "中文摘要",
    "abstract_en": "英文摘要",
}

SIMPLIFIED_LABELS = {
    "author": "作者",
    "advisor": "指导教授",
    "college": "学院",
    "program": "课程",
    "degree": "学位类别",
    "graduation_year": "毕业学年度",
    "title_cn": "论文中文题目",
    "title_en": "论文英文题目",
    "keywords_cn": "中文关键词",
    "keywords_en": "英文关键词",
    "fulltext_status": "电子全文",
    "abstract_cn": "中文摘要",
    "abstract_en": "英文摘要",
}

ENGLISH_LABELS = {
    "author": "  Author : ",
    "advisor": "Advisor：",
    "college": "Faculty",
    "program": "Programme:",
    "degree": "DEGREE   TYPE:",
    "graduation_year": "Graduation Year ： ",
    "title_cn": "Thesis Title (Chinese):",
    "title_en": "Thesis Title in English",
    "keywords_cn": "Chinese Keywords :",
    "keywords_en": "ENGLISH KEYWORDS:",
    "fulltext_status": "Electronic Full Text",
    "abstract_cn": "Chinese Abstract:",
    "abstract_en": "English Abstract ：",
}


@pytest.mark.parametrize("labels", [TRADITIONAL_LABELS, SIMPLIFIED_LABELS, ENGLISH_LABELS])
def test_all_thirteen_fields_parse_in_traditional_simplified_and_english(
    labels: dict[str, str],
) -> None:
    rows = [(label, FIELD_VALUES[field_name]) for field_name, label in labels.items()]

    parsed = parse_thesis_detail_html(_detail_html(rows))

    assert parsed == {**FIELD_VALUES, "trust": "external"}


def test_title_abstract_and_keywords_are_not_confused_across_languages() -> None:
    chinese_parsed = parse_thesis_detail_html(
        _detail_html(
            [
                ("中文摘要", "摘要值"),
                ("中文關鍵詞", "關鍵詞值"),
                ("論文中文題目", "題目值"),
            ]
        )
    )
    assert chinese_parsed == {
        "abstract_cn": "摘要值",
        "keywords_cn": "關鍵詞值",
        "title_cn": "題目值",
        "trust": "external",
    }

    english_parsed = parse_thesis_detail_html(
        _detail_html(
            [
                ("Chinese Abstract", "abstract value"),
                ("Chinese Keywords", "keywords value"),
                ("Thesis Title (Chinese)", "title value"),
            ]
        )
    )
    assert english_parsed == {
        "abstract_cn": "abstract value",
        "keywords_cn": "keywords value",
        "title_cn": "title value",
        "trust": "external",
    }

    english_fields = parse_thesis_detail_html(
        _detail_html(
            [
                ("English Abstract", "english abstract value"),
                ("English Keywords", "english keywords value"),
                ("Thesis Title in English", "english title value"),
            ]
        )
    )
    assert english_fields == {
        "abstract_en": "english abstract value",
        "keywords_en": "english keywords value",
        "title_en": "english title value",
        "trust": "external",
    }


def test_label_normalization_strips_colons_collapses_whitespace_and_casefolds() -> None:
    rows = [
        ("  Author ： ", "作者甲"),
        ("  Thesis   Title  (Chinese): ", "題目甲"),
        ("  Graduate\u3000Year :", "2026"),
        ("  full－text ", "全文狀態"),
        (" 指 導 教 授 ： ", "指導乙"),
    ]

    parsed = parse_thesis_detail_html(_detail_html(rows))

    assert parsed == {
        "author": "作者甲",
        "title_cn": "題目甲",
        "graduation_year": "2026",
        "fulltext_status": "全文狀態",
        "advisor": "指導乙",
        "trust": "external",
    }


def test_truncation_limits_and_external_trust_are_preserved() -> None:
    long_abbstract = "摘" * 13000
    long_title = "題" * 1500
    rows = [
        ("中文摘要", long_abbstract),
        ("英文摘要", long_abbstract),
        ("論文中文題目", long_title),
    ]

    parsed = parse_thesis_detail_html(_detail_html(rows))

    assert len(parsed["abstract_cn"]) == 12000
    assert len(parsed["abstract_en"]) == 12000
    assert len(parsed["title_cn"]) == 1000
    assert parsed["trust"] == "external"


def test_only_unrecognized_rows_raise_urp_parse_error() -> None:
    partial = _detail_html(
        [
            ("Unknown Field", "ignored"),
            ("指导教授", "指導乙"),
            ("備註", "ignored"),
        ]
    )
    assert parse_thesis_detail_html(partial) == {
        "advisor": "指導乙",
        "trust": "external",
    }

    with pytest.raises(AppError) as err:
        parse_thesis_detail_html(
            _detail_html([("Unknown Field", "ignored"), ("備註", "ignored")])
        )
    assert err.value.code == "urp_parse_error"

    with pytest.raises(AppError) as missing_container:
        parse_thesis_detail_html("<div>完全沒有詳情容器</div>")
    assert missing_container.value.code == "urp_parse_error"
