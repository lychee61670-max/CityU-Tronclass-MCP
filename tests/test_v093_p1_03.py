"""Regression tests for Issue #13 P1-03 scalar scrubbing and UID boundaries."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import httpx

from cityu_tronclass_mcp import config, privacy
from cityu_tronclass_mcp.urp_academic import sanitize_student_text
from cityu_tronclass_mcp.urp_records import parse_tuition_bills_html
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


class _AppTc:
    def __init__(self, urls: dict[str, str]) -> None:
        self.urls = urls

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.urls:
                return self.urls[keyword]
        return None


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp",
                    domain=config.URP_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def test_scrub_sensitive_fields_redacts_personal_container_scalars_and_scalar_lists() -> None:
    payload = {
        "created_by": 85584,
        "students": ["陳大文", "B22091234", 85584, 2.5, True, False, None, "", "   "],
        "recipients": ("Bob", 123456),
        "uploaders": {"uploader": {"name": "Private Uploader", "id": 42}},
    }
    scrubbed = privacy.scrub_sensitive_fields(payload)
    assert scrubbed["created_by"] == "<redacted>"
    assert scrubbed["students"] == [
        "<redacted>",
        "<redacted>",
        "<redacted>",
        "<redacted>",
        True,
        False,
        None,
        "",
        "   ",
    ]
    assert scrubbed["recipients"] == ["<redacted>", "<redacted>"]
    assert scrubbed["uploaders"]["uploader"]["name"] == "<redacted>"
    assert scrubbed["uploaders"]["uploader"]["id"] == "<redacted>"

    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in ("85584", "陳大文", "B22091234", "Bob", "123456", "42"):
        assert secret not in dumped, secret

    # Sensitive keys keep redacting scalar values and scalar lists.
    sensitive = privacy.scrub_sensitive_fields(
        {
            "user_id": 85584,
            "student_no": ["B22091234", 85584],
            "email": ["private@example.test"],
        }
    )
    assert sensitive == {
        "user_id": "<redacted>",
        "student_no": "<redacted>",
        "email": "<redacted>",
    }

    # Scalar lists outside personal containers and non-personal fields stay intact.
    normal = privacy.scrub_sensitive_fields(
        {
            "user": {
                "id": 85584,
                "name": "Private User",
                "department": {"name": "商學院"},
                "roles": [{"id": 3, "name": "學生"}],
            },
            "course": {"id": 51860, "name": "演算法"},
            "instructors": [{"name": "Prof. Chan"}],
            "tags": [1, "safe"],
        }
    )
    assert normal["user"]["id"] == "<redacted>"
    assert normal["user"]["name"] == "<redacted>"
    assert normal["user"]["department"]["name"] == "商學院"
    assert normal["user"]["roles"][0]["name"] == "學生"
    assert normal["course"] == {"id": 51860, "name": "演算法"}
    assert normal["instructors"][0]["name"] == "Prof. Chan"
    assert normal["tags"] == [1, "safe"]

    nested = privacy.scrub_sensitive_fields(
        {
            "students": [
                {
                    "id": 85584,
                    "code": "B22091234",
                    "name": "陳大文",
                    "department": {"name": "CS"},
                },
                ["Nested Student", 85584],
            ],
            "created_by": {
                "id": 85584,
                "name": "Private Creator",
                "department": {"name": "Registry"},
            },
        }
    )
    assert nested["students"][0] == {
        "id": "<redacted>",
        "code": "<redacted>",
        "name": "<redacted>",
        "department": {"name": "CS"},
    }
    assert nested["students"][1] == ["<redacted>", "<redacted>"]
    assert nested["created_by"] == {
        "id": "<redacted>",
        "name": "<redacted>",
        "department": {"name": "Registry"},
    }


def test_scrub_sensitive_fields_exempt_author_coexists_with_scalar_redaction() -> None:
    exempt = frozenset({"author"})
    scrubbed = privacy.scrub_sensitive_fields(
        {
            "author": "Thomas H. Cormen",
            "students": ["陳大文", 85584],
            "loan": {
                "author": "Nested Book Author",
                "students": ["李四", 42],
                "patronId": "PRIVATE_PATRON",
            },
            "structured": {
                "author": {
                    "name": "Private Author",
                    "id": 7,
                    "department": {"name": "CS"},
                }
            },
        },
        exempt_keys=exempt,
    )
    assert scrubbed["author"] == "Thomas H. Cormen"
    assert scrubbed["students"] == ["<redacted>", "<redacted>"]
    assert scrubbed["loan"]["author"] == "Nested Book Author"
    assert scrubbed["loan"]["students"] == ["<redacted>", "<redacted>"]
    assert scrubbed["loan"]["patronId"] == "<redacted>"
    assert scrubbed["structured"]["author"]["name"] == "<redacted>"
    assert scrubbed["structured"]["author"]["id"] == "<redacted>"
    assert scrubbed["structured"]["author"]["department"]["name"] == "CS"

    listed = privacy.scrub_sensitive_fields(
        {"author": ["Thomas H. Cormen", "Charles E. Leiserson"]},
        exempt_keys=exempt,
    )
    assert listed["author"] == ["Thomas H. Cormen", "Charles E. Leiserson"]


def test_scrub_sensitive_fields_is_idempotent_and_does_not_mutate_input() -> None:
    payload: dict[str, Any] = {
        "created_by": 85584,
        "students": [
            "陳大文",
            "B22091234",
            85584,
            {"name": "李四", "id": 42, "department": {"name": "CS"}},
            True,
            None,
        ],
        "recipients": ("Bob", 77),
        "author": "Book Author",
        "course": {"name": "演算法"},
    }
    snapshot = copy.deepcopy(payload)
    exempt = frozenset({"author"})

    first = privacy.scrub_sensitive_fields(payload, exempt_keys=exempt)
    second = privacy.scrub_sensitive_fields(payload, exempt_keys=exempt)
    third = privacy.scrub_sensitive_fields(first, exempt_keys=exempt)

    assert payload == snapshot
    assert first == second == third
    dumped = json.dumps(first, ensure_ascii=False)
    for secret in ("85584", "陳大文", "B22091234", "李四", "42", "Bob", "77"):
        assert secret not in dumped, secret
    assert first["author"] == "Book Author"
    assert first["course"]["name"] == "演算法"
    assert first["students"][-2:] == [True, None]


def test_student_uid_token_boundaries_handle_underscores_without_overmatching() -> None:
    assert (
        privacy.sanitize_path_identifiers("/PaymentUpload/B24090107630_info") == "/PaymentUpload/{uid}_info"
    )
    assert (
        privacy.sanitize_path_identifiers("/PaymentUpload/B24090107630_receipt.pdf")
        == "/PaymentUpload/{uid}_receipt.pdf"
    )
    assert privacy.sanitize_path_identifiers("/PaymentUpload/_B24090107630_") == "/PaymentUpload/_{uid}_"
    assert privacy.sanitize_path_identifiers("/api/courses/51860") == "/api/courses/51860"

    assert sanitize_student_text("B24090107630_receipt.pdf") == "<redacted>_receipt.pdf"
    assert sanitize_student_text("_B24090107630_receipt.pdf") == "_<redacted>_receipt.pdf"
    assert sanitize_student_text("B24090107630-info.pdf") == "<redacted>-info.pdf"
    assert sanitize_student_text("855840_receipt.pdf") == "<redacted>_receipt.pdf"

    for clean in ("ABCD123456", "x1234567y", "CS2026", "COMP2026", "receipt.pdf", "演算法"):
        assert sanitize_student_text(clean) == clean

    sanitized_text = sanitize_student_text("B24090107630_receipt.pdf")
    assert sanitize_student_text(sanitized_text) == sanitized_text
    sanitized_path = privacy.sanitize_path_identifiers("/PaymentUpload/B24090107630_info")
    assert privacy.sanitize_path_identifiers(sanitized_path) == sanitized_path


def test_parse_tuition_bills_sanitizes_receipt_filenames_and_is_repeatable() -> None:
    html = """
    <html><body>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme">
        <option value="10" selected>第一學期</option>
      </select>
      <table id="ContentPlaceHolder1_gvwBillItemList">
        <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td></tr>
      </table>
      <table id="ContentPlaceHolder1_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
        <tr><td>2026-08-10</td><td>B24090107630_receipt.pdf</td></tr>
        <tr><td>2026-08-11</td><td>receipt.pdf</td></tr>
        <tr><td>2026-08-12</td><td>/PaymentUpload/B24090107630_info</td></tr>
      </table>
    </body></html>
    """
    first = parse_tuition_bills_html(html)
    second = parse_tuition_bills_html(html)
    assert first == second
    assert first["bill_count"] == 1
    assert first["bills"][0]["item_name"] == "學費"
    assert first["uploaded_receipt_count"] == 3
    assert first["uploaded_receipts"] == [
        {"uploaded_date": "2026-08-10", "filename": "<redacted>_receipt.pdf"},
        {"uploaded_date": "2026-08-11", "filename": "receipt.pdf"},
        {"uploaded_date": "2026-08-12", "filename": "/PaymentUpload/<redacted>_info"},
    ]
    assert "B24090107630" not in json.dumps(first, ensure_ascii=False)


def test_urp_records_source_urls_sanitize_student_identifiers(isolated_env: Path) -> None:
    records_html = """
    <html><body>
      <table class="detailtable table-primary"></table>
    </body></html>
    """
    study_html = """
    <html><body>
      <div id="content"><label>金融學學士</label></div>
    </body></html>
    """
    tuition_get_html = """
    <html><body><form>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme">
        <option value="10" selected>第一學期</option>
      </select>
    </form></body></html>
    """
    tuition_post_html = """
    <html><body>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme">
        <option value="10" selected>第一學期</option>
      </select>
      <table id="ContentPlaceHolder1_gvwBillItemList">
        <tr><th>收費項目</th><th>收費金額</th><th>減免金額</th>
            <th>調整金額</th><th>應繳金額</th><th>狀態</th></tr>
        <tr><td>學費</td><td>50000</td><td>0</td><td>0</td><td>50000</td><td>待繳</td></tr>
      </table>
      <table id="ContentPlaceHolder1_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
        <tr><td>2026-08-10</td><td>B24090107630_receipt.pdf</td></tr>
      </table>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, text=tuition_post_html)
        path = request.url.path
        if "/scorehistory/" in path:
            return httpx.Response(200, text=records_html)
        if "/StudyMap/" in path:
            return httpx.Response(200, text=study_html)
        if "/PaymentUpload/" in path:
            return httpx.Response(200, text=tuition_get_html)
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_AppTc(
            {
                "歷年成績": ("https://urp.cityu.edu.mo/AcadeService/scorehistory/B24090107630_info"),
                "個人培養方案": ("https://urp.cityu.edu.mo/CollegeIntroduce/StudyMap/B24090107630_info"),
                "繳費專區": ("https://urp.cityu.edu.mo/PaymentUpload/B24090107630_info"),
            }
        ),  # type: ignore[arg-type]
    )

    records = client.get_academic_records()
    assert records["source_url"] == ("https://urp.cityu.edu.mo/AcadeService/scorehistory/{uid}_info")
    assert "B24090107630" not in json.dumps(records, ensure_ascii=False)

    study_map = client.get_study_map()
    assert study_map["source_url"] == ("https://urp.cityu.edu.mo/CollegeIntroduce/StudyMap/{uid}_info")
    assert "B24090107630" not in json.dumps(study_map, ensure_ascii=False)

    bills = client.get_tuition_bills()
    assert bills["source_url"] == "https://urp.cityu.edu.mo/PaymentUpload/{uid}_info"
    assert bills["uploaded_receipts"][0]["filename"] == "<redacted>_receipt.pdf"
    assert "B24090107630" not in json.dumps(bills, ensure_ascii=False)
