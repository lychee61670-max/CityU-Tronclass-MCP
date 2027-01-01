"""Regression tests for Issue #12 URP/probe residuals (P1-9 and P2-4)."""

from __future__ import annotations

import json

import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.probe import sanitize_structure
from cityu_tronclass_mcp.urp_academic import parse_thesis_plan_html
from cityu_tronclass_mcp.urp_base import extract_js_json_value


def test_p1_9_probe_sanitize_structure_recursively_cleans_dict_keys() -> None:
    payload = {
        "normal": {"keep": 1},
        "B00000154": {"name": "Alice Wong"},
        "student_name_林樣例": {"value": 1},
        "details": {
            "nested": {
                "電郵：fixture47@example.invalid": {"id": 1},
                "ok": True,
            }
        },
        "rows": [
            {"S00000001": {"count": 1}},
            {"fixture48@example.invalid": {"count": 2}},
            {"normal_item": {"B00000155": {"email": "secret@example.test"}}},
        ],
        "deep": [{"B00000252": {"student_id_林樣例": {"value": 1}}}],
    }
    sanitized = sanitize_structure(payload)
    dumped = json.dumps(sanitized, ensure_ascii=False)

    for secret in (
        "B00000154",
        "Alice Wong",
        "林樣例",
        "fixture47@example.invalid",
        "S00000001",
        "fixture49@example.invalid",
        "B00000155",
        "secret@example.test",
        "B00000252",
    ):
        assert secret not in dumped
    assert sanitized["normal"] == {"keep": "<int>"}
    assert "student_name" in dumped
    assert "電郵" in dumped
    assert "student_id" in dumped


def test_p1_9_thesis_plan_only_collects_thesis_management_links() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <a href="/thesisManagement/Plan/123">內部相對</a>
          <a href="https://urp.cityu.edu.mo/thesisManagement/Plan/456?x=1#frag">校內絕對</a>
          <a href="https://evil.example/thesisManagement/Plan/789">外部偽裝</a>
          <a href="http://evil.example/thesisManagement/Plan/790">外部 HTTP</a>
          <a href="http://urp.cityu.edu.mo/thesisManagement/Plan/791">非 HTTPS</a>
          <a href="//evil.example/thesisManagement/Plan/792">協議相對外部</a>
          <a href="https://evil.example/redirect?target=/thesisManagement/Plan/799">查詢字串偽裝</a>
          <a href="/elsewhere?next=/thesisManagement/Plan/793">非目標路徑</a>
          <a href="/thesisManagement/Manual/help">說明頁</a>
          <a href="https://[invalid/thesisManagement/Plan/794">畸形</a>
          <a href="/thesisManagement/Plan/S00000001">含學號</a>
        </div>
        """
    )
    assert plan["links"] == [
        {"text": "內部相對", "path": "/thesisManagement/Plan/123"},
        {"text": "校內絕對", "path": "/thesisManagement/Plan/456"},
        {"text": "含學號", "path": "/thesisManagement/Plan/{uid}"},
    ]
    dumped = json.dumps(plan, ensure_ascii=False)
    assert "evil.example" not in dumped
    assert "S00000001" not in dumped


def test_p2_4_extract_js_json_value_skips_comments_outside_strings() -> None:
    text = r"""
    // var x = {"fake": "line comment"};
    /* var x = {"fake": "block comment"}; */
    var x = /* before value */ {
      "url": "https://example.test/a//b",
      "block": "/* keep inside string */",
      "line": "// keep inside string",
      "count": 2
    };
    var x = {"later": true};
    """
    assert extract_js_json_value(text, r"var x\s*=\s*", "fallback") == {
        "url": "https://example.test/a//b",
        "block": "/* keep inside string */",
        "line": "// keep inside string",
        "count": 2,
    }


def test_p2_4_extract_js_json_value_handles_comments_inside_inline_script() -> None:
    html = (
        f'<a href=https://{config.URP_HOST}/thesisManagement/Plan>link</a>'
        "<SCRIPT>"
        "var x = null; // placeholder\n"
        'var x = {"ok": true, /* inline */ "n": [1, // next\n 2]};'
        "</SCRIPT>"
    )
    assert extract_js_json_value(html, r"var x\s*=\s*", "fallback") == {
        "ok": True,
        "n": [1, 2],
    }
    regex_literal = r'var re = /https?:\/\//; var x = {"ok": 1};'
    assert extract_js_json_value(regex_literal, r"var x\s*=\s*", "fallback") == {
        "ok": 1
    }


def test_p2_4_extract_js_json_value_skips_null_placeholder_when_default_is_set() -> None:
    lhs = r"var x\s*=\s*"
    assert extract_js_json_value("var x = null;", lhs, "fallback") == "fallback"
    assert extract_js_json_value(
        'var x = null; var x = {"ok": 1};', lhs, "fallback"
    ) == {"ok": 1}
    assert extract_js_json_value("var x = null;", lhs, None) is None


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_p2_4_extract_js_json_value_still_rejects_non_json_constants(literal: str) -> None:
    assert (
        extract_js_json_value(
            f"var x = /* comment */ {literal};",
            r"var x\s*=\s*",
            "fallback",
        )
        == "fallback"
    )
