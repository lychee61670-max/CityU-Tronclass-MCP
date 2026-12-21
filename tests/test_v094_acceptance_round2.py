"""Second-round acceptance regressions for Issue #14 fixes."""

from __future__ import annotations

import httpx
import pytest

from cityu_tronclass_mcp import materials
from cityu_tronclass_mcp.calendar_public import parse_calendar_index_html
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import _classify_primo_error
from cityu_tronclass_mcp.library_login import _primo_payload_indicates_error
from cityu_tronclass_mcp.urp_academic import (
    parse_thesis_plan_html,
    sanitize_student_text,
)
from cityu_tronclass_mcp.urp_base import UrpBaseClient


@pytest.mark.parametrize(
    "payload",
    [
        {"status": 0, "data": {}},
        {"status": 1, "data": {}},
        {"status": 1.0, "data": {}},
        {"status": "1", "data": {}},
        {"status": 200, "data": {}},
        {"status": "204", "data": {}},
    ],
)
def test_round2_primo_status_one_matches_login_semantics(payload: dict[str, object]) -> None:
    assert _classify_primo_error(payload) == (False, "", "")
    assert _primo_payload_indicates_error(payload) is False


def test_round2_thesis_visible_no_plan_inside_table_is_not_a_plan() -> None:
    plan = parse_thesis_plan_html(
        """
        <div id="content-body">
          <table><tr><td>目前暫無計畫</td></tr></table>
        </div>
        """
    )
    assert plan == {
        "has_plan": False,
        "message": "目前暫無計畫",
        "tables": [],
        "links": [],
    }


@pytest.mark.parametrize(
    "text",
    [
        "Program Name: Bachelor of Finance",
        "Program  Name: Bachelor of Finance",
        "Programme\tName: Bachelor of Finance",
        "Course Name: Macroeconomics",
        "Course   Name: Macroeconomics",
        "Advisor Name: Prof. Li",
        "File Name: outline.pdf",
    ],
)
def test_round2_non_person_name_labels_are_not_redacted(text: str) -> None:
    assert sanitize_student_text(text) == text


def test_round2_person_name_labels_are_still_redacted() -> None:
    assert sanitize_student_text("Name: Alice Chan") == "Name：<redacted>"
    assert sanitize_student_text("Student Name: Alice Chan") == "Student Name：<redacted>"
    assert sanitize_student_text("姓名：陳大文") == "姓名：<redacted>"


@pytest.mark.parametrize(
    "suffix",
    [
        ".docm",
        ".dotm",
        ".xlsb",
        ".xltm",
        ".ppsm",
        ".potx",
        ".potm",
        ".ppam",
        ".xla",
        ".xlam",
        ".odg",
        ".odf",
    ],
)
def test_round2_known_office_extensions_are_preserved(suffix: str) -> None:
    name = f"lecture{suffix}"
    assert materials._filename_extension(name) == suffix
    assert materials._expect_pdf_for_filename(name) is False


@pytest.mark.parametrize(
    "sso_url",
    [
        "https://login.live.com/oauth20_authorize.srf",
        "https://foo.live.com/login",
        "https://login.msftauth.net/",
        "https://foo.msftauth.net/login",
        "https://login.microsoftonline.com/common/oauth2",
    ],
)
def test_round2_urp_follow_redirect_recognizes_external_sso(sso_url: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": sso_url})

    urp = UrpBaseClient(transport=httpx.MockTransport(handler))
    client = httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    )
    with client, pytest.raises(AppError) as exc_info:
        urp._follow_urp_url(client, "https://urp.cityu.edu.mo/TeachingTimetable")
    assert exc_info.value.code == "needs_browser_sso"


def test_round2_calendar_generic_title_does_not_block_later_rich_title() -> None:
    url = "https://www.cityu.edu.mo/wp-content/uploads/2026/04/2026-2027_v2.pdf"
    html = f"""
    <html><body>
      <a href="{url}">PDF</a>
      <a href="{url}">2026-2027 校曆-學士夜間4段</a>
      <a href="{url}">PDF</a>
    </body></html>
    """
    entries = parse_calendar_index_html(html)
    assert len(entries) == 1
    assert entries[0].title == "2026-2027 校曆-學士夜間4段"
    assert entries[0].track == "evening_4_term"
