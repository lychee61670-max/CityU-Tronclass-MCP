"""Regression tests for Issue #14 BUG-05 workflow template description parsing."""

from __future__ import annotations

import pytest

from cityu_tronclass_mcp.urp_workflows import (
    looks_like_workflow_template_list_page,
    parse_workflow_templates,
)

# Mirrors tests/test_urp_rooms.py WORKFLOW_LIST_HTML: URP omits <tr> and description
# cells for these rows, so the next sibling <td> after each action cell is the next
# template's name cell.
WORKFLOW_LIST_HTML = """
<html><body>
<table class="table"><thead><tr><th>名稱</th><th>操作</th><th>描述</th></tr></thead><tbody>
  <tr>
    <td data-title="名稱"><span class="form-template-name">學生活動空間租借</span></td>
    <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></td>
  </tr>
  <td data-title="名稱"><span class="form-template-name">研究生圖書資訊服務中心（金龍校區）研討室借用申請 Graduate Library &amp; Information Services（Golden Dragon Centre Campus）Discussion Room Reservation Form</span></td>
  <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=4089">發起申請</a></td></tr>
  <td data-title="名稱"><span class="form-template-name">圖書館（氹仔校區）研討室借用申請 Library （Taipa Campus）Discussion Room Reservation Form</span></td>
  <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=4145">發起申請</a></td></tr>
</tbody></table>
</body></html>
"""


def test_bug05_real_fixture_does_not_copy_next_template_name_into_description() -> None:
    templates = parse_workflow_templates(WORKFLOW_LIST_HTML)

    assert [item["template_id"] for item in templates] == ["3859", "4089", "4145"]
    assert [item["description"] for item in templates] == ["", "", ""]
    assert templates[0]["name"] == "學生活動空間租借"
    assert templates[1]["name"].startswith("研究生圖書資訊服務中心（金龍校區）")
    assert templates[2]["name"].startswith("圖書館（氹仔校區）")
    assert "氹仔校區" not in templates[1]["description"]
    assert templates[1]["description"] != templates[2]["name"]
    assert looks_like_workflow_template_list_page(WORKFLOW_LIST_HTML) is True


@pytest.mark.parametrize(
    "desc_cell",
    [
        '<td><span class="form-template-name">下一條模板名稱</span></td>',
        '<td data-title="名稱"><span>下一條模板名稱</span></td>',
        '<td data-title="名称"><span>下一條模板名稱</span></td>',
        '<td data-title="操作"><a href="/urp/ican/workflow/new?templateId=200">發起申請</a></td>',
        '<td data-title="name">下一條模板名稱</td>',
        '<td data-title=" action ">下一條模板名稱</td>',
        '<td><a href="/urp/ican/workflow/new?templateId=200">下一條模板名稱</a></td>',
        '<td><div><a href="/urp/ican/workflow/new?templateId=200">查看</a></div></td>',
    ],
)
def test_bug05_non_description_sibling_cells_are_ignored(desc_cell: str) -> None:
    html = f"""
    <table><tbody><tr>
      <td data-title="名稱"><span class="form-template-name">目前模板</span></td>
      <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=100">發起申請</a></td>
      {desc_cell}
    </tr></tbody></table>
    """

    templates = parse_workflow_templates(html)

    assert templates[0]["template_id"] == "100"
    assert templates[0]["name"] == "目前模板"
    assert templates[0]["description"] == ""


@pytest.mark.parametrize(
    ("desc_cell", "expected"),
    [
        ('<td data-title="描述"><div>租用學生活動空間</div></td>', "租用學生活動空間"),
        ("<td>申請成績證明</td>", "申請成績證明"),
        ('<td data-title="description">說明文字</td>', "說明文字"),
    ],
)
def test_bug05_real_description_cells_are_preserved(desc_cell: str, expected: str) -> None:
    html = f"""
    <table><tbody><tr>
      <td data-title="名稱"><span class="form-template-name">目前模板</span></td>
      <td data-title="操作"><a href="/urp/ican/workflow/new?templateId=100">發起申請</a></td>
      {desc_cell}
    </tr></tbody></table>
    """

    templates = parse_workflow_templates(html)

    assert len(templates) == 1
    assert templates[0]["name"] == "目前模板"
    assert templates[0]["description"] == expected
