"""Regression tests for Issue #14 BUG-03: single-letter HTML tag names in math/code."""

from __future__ import annotations

from cityu_tronclass_mcp import privacy


def test_html_to_plain_text_preserves_math_inequalities_with_single_letter_tags() -> None:
    cases = {
        "if (a<b && c>d) return 1;": "if (a<b && c>d) return 1;",
        "Check x<i and j>0 in the loop": "Check x<i and j>0 in the loop",
        "Prove that if 0<a && b>1, then f(a) < f(b).": "Prove that if 0<a && b>1, then f(a) < f(b).",
        "Probability: P(0<p && q>0) = 0.5": "Probability: P(0<p && q>0) = 0.5",
        "x<s and t>0; y<u or z>1": "x<s and t>0; y<u or z>1",
        "if (a<b || c>d) return 0;": "if (a<b || c>d) return 0;",
        "if (a<b and c>d) return 0;": "if (a<b and c>d) return 0;",
        "P(a<i, j>0) + Q(x<p && q>0)": "P(a<i, j>0) + Q(x<p && q>0)",
    }
    for value, expected in cases.items():
        assert privacy.html_to_plain_text(value, max_chars=0) == expected

    assert (
        privacy.html_to_plain_text("<p>In C++: if (a<b && c>d) return true;</p>")
        == "In C++: if (a<b && c>d) return true;"
    )
    assert (
        privacy.html_to_plain_text(
            '<div title="if (a<b && c>d)">Keep <b>bold</b> math a<b && c>d</div>'
        )
        == "Keep bold math a<b && c>d"
    )


def test_html_tag_re_requires_strict_attributes_and_separate_closing_tags() -> None:
    for text in (
        "if (a<b && c>d)",
        "x<i and j>0",
        "0<s and t>1",
        "0<u or v>1",
        "a<b and c>d",
        'if (a<p && b>1)',
    ):
        assert privacy.HTML_TAG_RE.search(text) is None

    for text in (
        "<p>",
        "</p>",
        "</p >",
        '<a href="/x">',
        "</a>",
        "<br/>",
        "<o:p>",
        "</o:p>",
        "<p hidden>",
        "<div hidden>",
    ):
        assert privacy.HTML_TAG_RE.search(text) is not None

    assert privacy.HTML_TAG_RE.search('</p class="x">') is None


def test_html_to_plain_text_still_strips_real_html_tags() -> None:
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>") == "Hello world"
    assert privacy.html_to_plain_text('<a title="a > b" href="/x">連結</a>') == "連結"
    assert privacy.html_to_plain_text("<a href=/x download>下載</a>") == "下載"
    assert privacy.html_to_plain_text("<p hidden>Secret</p>") == "Secret"
    assert privacy.html_to_plain_text('<div data-rule="score > 60">Body</div>') == "Body"
    assert (
        privacy.html_to_plain_text("<p>std::map<std::string, int></p>")
        == "std::map<std::string, int>"
    )
    assert (
        privacy.html_to_plain_text("<p>std::vector<std::pair<int,int>></p>")
        == "std::vector<std::pair<int,int>>"
    )
    assert privacy.html_to_plain_text("Use std::vector<int> here") == "Use std::vector<int> here"

    rich = (
        '<p><font color="red">Notice</font><center><mark>Mark</mark></center>'
        '<ins>Inserted</ins><o:p></o:p><svg><path d="M0"/></svg>'
        "<noscript>Fallback</noscript><template>Hidden</template></p>"
    )
    rendered = privacy.html_to_plain_text(rich)
    for forbidden in (
        "<font",
        "</font",
        "<center",
        "<mark",
        "<ins",
        "<o:p",
        "<svg",
        "<path",
        "<noscript",
        "<template",
    ):
        assert forbidden not in rendered
    for expected in ("Notice", "Mark", "Inserted", "Fallback"):
        assert expected in rendered

    assert privacy.html_to_plain_text("Tom &amp; Jerry &lt;3") == "Tom & Jerry <3"
    assert privacy.html_to_plain_text("<!-- secret --><p>Visible</p>") == "Visible"
    assert "secret" not in privacy.html_to_plain_text("<!-- secret --><p>Visible</p>")


def test_html_to_plain_text_preserves_short_max_chars_and_sanitization() -> None:
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>", max_chars=1) == "H"
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>", max_chars=2) == "He"
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>", max_chars=3) == "Hel"
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>", max_chars=4) == "H..."
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>", max_chars=8) == "Hello..."
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>", max_chars=0) == "Hello world"
    assert privacy.html_to_plain_text("short", max_chars=2) == "sh"

    cleaned = privacy.scrub_sensitive_fields(
        {
            "content": "<p>if (a<b && c>d) return true;</p>",
            "description": "<div>x<i and j>0</div>",
            "user": {"name": "Alice"},
            "author": "Thomas H. Cormen",
        },
        strip_html_fields=True,
        exempt_keys=frozenset({"author"}),
    )
    assert cleaned["content"] == "if (a<b && c>d) return true;"
    assert cleaned["description"] == "x<i and j>0"
    assert cleaned["user"]["name"] == "<redacted>"
    assert cleaned["author"] == "Thomas H. Cormen"

    scalar_cleaned = privacy.scrub_sensitive_fields(
        {
            "created_by": 85584,
            "students": ["陳大文", 85584],
            "content": "<p>a<b && c>d</p>",
        },
        strip_html_fields=True,
    )
    assert scalar_cleaned["created_by"] == "<redacted>"
    assert scalar_cleaned["students"] == ["<redacted>", "<redacted>"]
    assert scalar_cleaned["content"] == "a<b && c>d"


def test_strip_hidden_html_keeps_removing_scripts_styles_and_hidden_nodes() -> None:
    html = (
        "<script>var a = 1 < 2;</script>"
        "<style>.x{content:'a<b';}</style>"
        "<div hidden>secret</div>"
        '<div style="display:none">also hidden</div>'
        '<div style="visibility:hidden">visibility hidden</div>'
        "<p>Visible text</p>"
    )
    visible = privacy.strip_hidden_html(html)
    assert "var a" not in visible
    assert "content:" not in visible
    assert "secret" not in visible
    assert "also hidden" not in visible
    assert "visibility hidden" not in visible
    assert "Visible text" in visible
