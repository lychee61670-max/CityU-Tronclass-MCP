"""Regression tests for Issue #15 V-05: strict attributes on all HTML tags."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp import privacy


@pytest.mark.parametrize(
    "code",
    [
        "if (x<li and y>0) z();",
        "if (a<em and b>0)",
        "if (a<tr and b>0)",
        "if (a<td and b>0)",
        "if (a<th and b>0)",
        "if (a<sub and b>0)",
        "if (a<sup and b>0)",
        "if (a<ol and b>0)",
        "if (a<ul and b>0)",
        "if (a<hr and b>0)",
        "if (a<pre and b>0)",
        "if (a<del and b>0)",
        "if (a<ins and b>0)",
        "if (a<font and b>0)",
        "if (a<link and b>0)",
    ],
)
def test_html_to_plain_text_preserves_code_with_multi_letter_tag_names(code: str) -> None:
    assert privacy.HTML_TAG_RE.search(code) is None
    assert privacy.html_to_plain_text(code, max_chars=0) == code


def test_html_to_plain_text_preserves_std_template_with_html_tag_type_name() -> None:
    assert privacy.html_to_plain_text("std::vector<link> v;") == "std::vector<link> v;"
    assert (
        privacy.html_to_plain_text("<p>std::vector<link> v;</p>")
        == "std::vector<link> v;"
    )


@pytest.mark.parametrize(
    "tag",
    [
        "li",
        "em",
        "tr",
        "td",
        "th",
        "sub",
        "sup",
        "link",
        "ol",
        "ul",
        "hr",
        "pre",
        "del",
        "ins",
        "font",
    ],
)
def test_html_tag_re_rejects_bare_words_as_attributes_on_multi_letter_tags(tag: str) -> None:
    assert privacy.HTML_TAG_RE.search(f"x<{tag} and y>0") is None
    assert privacy.HTML_TAG_RE.search(f'</{tag} class="x">') is None
    assert privacy.HTML_TAG_RE.search(f"</{tag} hidden>") is None
    assert privacy.HTML_TAG_RE.search(f"<{tag}>") is not None
    assert privacy.HTML_TAG_RE.search(f"</{tag}>") is not None


def test_html_tag_re_accepts_strict_multi_letter_attributes_and_real_tags() -> None:
    for text in (
        '<li class="item">',
        "<li class='item'>",
        "<li class=item>",
        "<li hidden>",
        "<ol reversed>",
        '<td colspan="2">',
        '<font color="red" size=3>',
        '<input type="checkbox" checked disabled>',
        '<link rel="stylesheet" href="/x.css">',
        "<img src=/a.png />",
        "<hr/>",
        "<pre hidden>",
        "<del>",
        "<ins>",
        "<sub>",
        "<sup>",
        "<tr>",
        "<th>",
        "<em>",
        "<ul>",
        "<o:p hidden>",
        "<v:shape id='s'>",
        "</o:p>",
        "</li >",
        "</td>",
    ):
        assert privacy.HTML_TAG_RE.search(text) is not None, text


def test_html_to_plain_text_strips_real_multi_letter_html() -> None:
    assert (
        privacy.html_to_plain_text("<ul><li>one</li><li hidden>two</li></ul>")
        == "one\ntwo"
    )
    assert (
        privacy.html_to_plain_text(
            '<table><tr><th colspan="2">Head</th></tr>'
            '<tr><td title="a > b">Cell</td></tr></table>'
        )
        == "Head\nCell"
    )
    assert privacy.html_to_plain_text("<font color=red>Notice</font>") == "Notice"
    assert privacy.html_to_plain_text("<pre>code</pre>") == "code"
    assert privacy.html_to_plain_text("line1<br/>line2") == "line1\nline2"
    assert privacy.html_to_plain_text("<del>old</del><ins>new</ins>") == "old new"
    assert privacy.html_to_plain_text("<o:p>Word</o:p>") == "Word"
    assert (
        privacy.html_to_plain_text('<link rel="stylesheet" href="/x.css">Text')
        == "Text"
    )
    assert (
        privacy.html_to_plain_text("<p>std::vector<link> v;</p>")
        == "std::vector<link> v;"
    )


def test_html_to_plain_text_max_chars_and_html_scrubbing_still_work() -> None:
    html = "<ul><li>Hello <em>world</em></li></ul>"
    assert privacy.html_to_plain_text(html, max_chars=1) == "H"
    assert privacy.html_to_plain_text(html, max_chars=4) == "H..."
    assert privacy.html_to_plain_text(html, max_chars=0) == "Hello world"

    cleaned = privacy.scrub_sensitive_fields(
        {
            "content": "<p>if (x<li and y>0) z();</p>",
            "description": "<div>if (a<em and b>0)</div>",
            "user": {"name": "Alice", "id": "85584"},
            "email": "alice@example.com",
        },
        strip_html_fields=True,
    )
    assert cleaned["content"] == "if (x<li and y>0) z();"
    assert cleaned["description"] == "if (a<em and b>0)"
    assert cleaned["user"] == {"name": "<redacted>", "id": "<redacted>"}
    assert cleaned["email"] == "<redacted>"


def test_strip_hidden_html_is_unaffected() -> None:
    html = (
        "<script>var a = 1 < 2;</script>"
        "<style>.x{content:'a<b';}</style>"
        "<div hidden>secret</div>"
        "<p>Visible text if (x<li and y>0)</p>"
    )
    visible = privacy.strip_hidden_html(html)
    assert "var a" not in visible
    assert "content:" not in visible
    assert "secret" not in visible
    assert "Visible text" in visible
