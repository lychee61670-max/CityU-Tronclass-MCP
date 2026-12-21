"""Independent regression checks for Issue #13 P1-03 scalar scrubbing and student UIDs."""

from __future__ import annotations

import copy
import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config, privacy
from cityu_tronclass_mcp.urp_academic import sanitize_student_text
from cityu_tronclass_mcp.urp_records import parse_study_map_html, parse_tuition_bills_html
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


def test_exact_issue13_payload_redacts_integer_ids_and_scalar_lists() -> None:
    payload = {
        "created_by": 85584,
        "students": ["陳大文", "B22091234", 85584],
        "recipients": ["Bob"],
    }

    scrubbed = privacy.scrub_sensitive_fields(payload)

    assert scrubbed == {
        "created_by": "<redacted>",
        "students": ["<redacted>", "<redacted>", "<redacted>"],
        "recipients": ["<redacted>"],
    }
    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in ("85584", "陳大文", "B22091234", "Bob"):
        assert secret not in dumped


def test_all_personal_owner_containers_redact_scalars_and_scalar_sequences() -> None:
    for key in sorted(privacy.PERSONAL_OWNER_CONTAINERS):
        for scalar, secret in (
            (85584, "85584"),
            (-42, "-42"),
            (3.5, "3.5"),
            ("Private Name", "Private Name"),
        ):
            assert privacy.scrub_sensitive_fields({key: scalar}) == {key: "<redacted>"}, key
            assert secret not in json.dumps(privacy.scrub_sensitive_fields({key: scalar}))

        expected = ["<redacted>", "<redacted>", "<redacted>"]
        assert privacy.scrub_sensitive_fields({key: ["Alice", 85584, 3.5]}) == {key: expected}
        assert privacy.scrub_sensitive_fields({key: ("Alice", 85584, 3.5)}) == {key: expected}
        assert set(privacy.scrub_sensitive_fields({key: {"Alice", 85584, 3.5}})[key]) == {"<redacted>"}

        # Booleans, null, and blank strings are not personal scalars.
        mixed = privacy.scrub_sensitive_fields({key: [True, False, None, "", "   "], key + "_scalar": None})
        assert mixed[key] == [True, False, None, "", "   "]


def test_nested_personal_contexts_redact_lists_but_preserve_non_personal_metadata() -> None:
    scrubbed = privacy.scrub_sensitive_fields(
        {
            "created_by": 85584,
            "students": [
                {
                    "id": 11,
                    "code": "B22091234",
                    "name": "陳大文",
                    "department": {"name": "商學院"},
                },
                ["Nested Student", 85584, 3.5],
            ],
            "course": {
                "id": 51860,
                "name": "演算法",
                "students": ["Alice", 85584],
            },
            "tags": [1, "safe"],
        }
    )

    assert scrubbed["created_by"] == "<redacted>"
    assert scrubbed["students"] == [
        {
            "id": "<redacted>",
            "code": "<redacted>",
            "name": "<redacted>",
            "department": {"name": "商學院"},
        },
        ["<redacted>", "<redacted>", "<redacted>"],
    ]
    assert scrubbed["course"] == {
        "id": 51860,
        "name": "演算法",
        "students": ["<redacted>", "<redacted>"],
    }
    assert scrubbed["tags"] == [1, "safe"]

    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in ("85584", "11", "B22091234", "陳大文", "Nested Student", "Alice", "3.5"):
        assert secret not in dumped


def test_exempt_author_coexists_with_personal_scalar_lists_without_leaking_user_author() -> None:
    exempt = frozenset({"author"})
    payload: dict[str, Any] = {
        "author": "Thomas H. Cormen",
        "loan": {
            "author": ["Charles E. Leiserson", "Ronald L. Rivest"],
            "students": ["Alice", 85584],
        },
        "user": {
            "id": 85584,
            "name": "Student Alice",
            "author": "Private User Author",
            "authors": ["Private Author List"],
            "created_by": 42,
        },
        "students": [{"author": "Private Student Author", "id": 7, "name": "Bob"}],
        "author_id": 85584,
        "student_no": ["B22091234", 85584],
    }

    assert privacy.scrub_sensitive_fields({"author": "Thomas H. Cormen"}) == {"author": "<redacted>"}
    scrubbed = privacy.scrub_sensitive_fields(payload, exempt_keys=exempt)

    assert scrubbed["author"] == "Thomas H. Cormen"
    assert scrubbed["loan"]["author"] == ["Charles E. Leiserson", "Ronald L. Rivest"]
    assert scrubbed["loan"]["students"] == ["<redacted>", "<redacted>"]
    assert scrubbed["user"] == {
        "id": "<redacted>",
        "name": "<redacted>",
        "author": "<redacted>",
        "authors": ["<redacted>"],
        "created_by": "<redacted>",
    }
    assert scrubbed["students"] == [{"author": "<redacted>", "id": "<redacted>", "name": "<redacted>"}]
    assert scrubbed["author_id"] == "<redacted>"
    assert scrubbed["student_no"] == "<redacted>"

    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in ("85584", "Alice", "Private User Author", "Private Author List", "42", "B22091234"):
        assert secret not in dumped


def test_scrub_scalar_redaction_is_non_mutating_idempotent_and_supports_top_level_lists() -> None:
    payload: dict[str, Any] = {
        "created_by": 85584,
        "students": ["陳大文", "B22091234", 85584, {"id": 9, "name": "李四"}, True, None],
        "recipients": ("Bob", 123456),
        "author": "Book Author",
    }
    snapshot = copy.deepcopy(payload)
    first = privacy.scrub_sensitive_fields(payload, exempt_keys={"author"})
    second = privacy.scrub_sensitive_fields(payload, exempt_keys={"author"})
    third = privacy.scrub_sensitive_fields(first, exempt_keys={"author"})

    assert payload == snapshot
    assert first == second == third
    assert first["students"][-2:] == [True, None]
    assert first["author"] == "Book Author"

    top_level = privacy.scrub_sensitive_fields(
        ["Alice", 85584, 3.5, True, None, ""],
        parent_key="students",
    )
    assert top_level == ["<redacted>", "<redacted>", "<redacted>", True, None, ""]

    nested_lists = privacy.scrub_sensitive_fields([["Alice", 85584]], parent_key="recipients")
    assert nested_lists == [["<redacted>", "<redacted>"]]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("B24090107630_receipt.pdf", "<redacted>_receipt.pdf"),
        ("_B24090107630_receipt.pdf", "_<redacted>_receipt.pdf"),
        ("receipt_B24090107630.pdf", "receipt_<redacted>.pdf"),
        ("B24090107630_receipt_B24090107630.pdf", "<redacted>_receipt_<redacted>.pdf"),
        ("b24090107630_receipt.pdf", "<redacted>_receipt.pdf"),
        ("AB24090107630_receipt.pdf", "<redacted>_receipt.pdf"),
        ("ABC24090107630_receipt.pdf", "<redacted>_receipt.pdf"),
        ("855840_receipt.pdf", "<redacted>_receipt.pdf"),
        ("x_855840_y.pdf", "x_<redacted>_y.pdf"),
        ("B24090107630-info.pdf", "<redacted>-info.pdf"),
        ("學號：B24090107630", "學號：<redacted>"),
        ("ABCD123456", "ABCD123456"),
        ("x1234567y", "x1234567y"),
        ("COMP2026", "COMP2026"),
        ("receipt.pdf", "receipt.pdf"),
    ],
)
def test_sanitize_student_text_handles_underscore_boundaries(raw: str, expected: str) -> None:
    sanitized = sanitize_student_text(raw)
    assert sanitized == expected
    assert sanitize_student_text(sanitized) == sanitized


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/PaymentUpload/B24090107630_info", "/PaymentUpload/{uid}_info"),
        ("/PaymentUpload/_B24090107630_info", "/PaymentUpload/_{uid}_info"),
        ("/PaymentUpload/B24090107630_receipt.pdf", "/PaymentUpload/{uid}_receipt.pdf"),
        ("/PaymentUpload/b24090107630_receipt.pdf", "/PaymentUpload/{uid}_receipt.pdf"),
        ("/PaymentUpload/AB24090107630_receipt.pdf", "/PaymentUpload/{uid}_receipt.pdf"),
        ("/PaymentUpload/24090107630_receipt.pdf", "/PaymentUpload/{uid}_receipt.pdf"),
        ("/PaymentUpload/B24090107630%5Freceipt.pdf", "/PaymentUpload/{uid}_receipt.pdf"),
        (
            "/PaymentUpload/%42%32%34%30%39%30%31%30%37%36%33%30_receipt.pdf",
            "/PaymentUpload/{uid}_receipt.pdf",
        ),
        ("/PaymentUpload/B24090107630_info?ref=B24090107630", "/PaymentUpload/{uid}_info"),
        ("/api/courses/51860", "/api/courses/51860"),
    ],
)
def test_sanitize_path_identifiers_masks_underscore_adjacent_and_encoded_uids(
    raw: str, expected: str
) -> None:
    sanitized = privacy.sanitize_path_identifiers(raw)
    assert sanitized == expected
    assert privacy.sanitize_path_identifiers(sanitized) == sanitized


def test_urp_records_text_parsers_sanitize_labels_and_receipt_filenames() -> None:
    study_map = parse_study_map_html(
        """
        <html><body>
          <div id="content">
            <label>B24090107630_info 金融學學士</label>
            <span>培養方案尚未發佈</span>
          </div>
        </body></html>
        """
    )
    assert study_map["program_name"] == "<redacted>_info 金融學學士"
    assert "B24090107630" not in json.dumps(study_map, ensure_ascii=False)

    tuition_html = """
    <html><body>
      <select id="ContentPlaceHolder1_ddlYear_ddlYears">
        <option value="2026" selected>2026</option>
      </select>
      <select id="ContentPlaceHolder1_ddlSeme">
        <option value="10" selected>第一學期</option>
      </select>
      <table id="ContentPlaceHolder1_gvwFileList">
        <tr><th>上傳日期</th><th>檔案</th></tr>
        <tr><td>2026-08-10</td><td>B24090107630_receipt.pdf</td></tr>
        <tr><td>2026-08-11</td><td>_B24090107630_receipt.pdf</td></tr>
        <tr><td>2026-08-12</td><td>/PaymentUpload/B24090107630_info</td></tr>
        <tr><td>2026-08-13</td><td>receipt.pdf</td></tr>
      </table>
    </body></html>
    """
    first = parse_tuition_bills_html(tuition_html)
    second = parse_tuition_bills_html(tuition_html)
    assert first == second
    assert [item["filename"] for item in first["uploaded_receipts"]] == [
        "<redacted>_receipt.pdf",
        "_<redacted>_receipt.pdf",
        "/PaymentUpload/<redacted>_info",
        "receipt.pdf",
    ]
    assert "B24090107630" not in json.dumps(first, ensure_ascii=False)


def test_urp_records_service_source_urls_sanitize_underscore_adjacent_uids(isolated_env: Any) -> None:
    assert isolated_env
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
                "歷年成績": ("https://urp.cityu.edu.mo/AcadeService/scorehistory/B24090107630_receipt.pdf"),
                "個人培養方案": ("https://urp.cityu.edu.mo/CollegeIntroduce/StudyMap/_B24090107630_"),
                "繳費專區": "https://urp.cityu.edu.mo/PaymentUpload/B24090107630_info",
            }
        ),  # type: ignore[arg-type]
    )

    records = client.get_academic_records()
    assert records["source_url"] == ("https://urp.cityu.edu.mo/AcadeService/scorehistory/{uid}_receipt.pdf")
    assert "B24090107630" not in json.dumps(records, ensure_ascii=False)

    study_map = client.get_study_map()
    assert study_map["source_url"] == ("https://urp.cityu.edu.mo/CollegeIntroduce/StudyMap/_{uid}_")
    assert "B24090107630" not in json.dumps(study_map, ensure_ascii=False)

    bills = client.get_tuition_bills()
    assert bills["source_url"] == "https://urp.cityu.edu.mo/PaymentUpload/{uid}_info"
    assert bills["uploaded_receipts"][0]["filename"] == "<redacted>_receipt.pdf"
    assert "B24090107630" not in json.dumps(bills, ensure_ascii=False)
