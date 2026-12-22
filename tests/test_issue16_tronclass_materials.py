"""Regression tests for Issue #16 TronClass pagination, parsing, and materials findings."""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import materials, tronclass
from cityu_tronclass_mcp.config import TRONCLASS_HOST, resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient, _extract_global_user_id
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

HOMEPAGE_HTML = """
<html><body><script>
globalData = { user: { id: 85584 } };
</script></body></html>
"""


def _seed_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="session",
                    value="tc-token",
                    domain=TRONCLASS_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _make_client(handler: Any) -> TronClassClient:
    return TronClassClient(
        TronClassHttpClient(
            _seed_vault(),
            rpm=6000,
            transport=httpx.MockTransport(handler),
        )
    )


def _attendance_record(record_id: int, *, present: bool) -> dict[str, Any]:
    return {
        "rollcall_id": record_id,
        "student_rollcall_id": record_id + 10_000,
        "title": f"Session {record_id}",
        "rollcall_time": f"2026-09-01T00:00:00.{record_id:06d}Z",
        "status": "on_call_fine" if present else "absent",
        "student_status": "on_call" if present else "absent",
        "scored": True,
    }


def _make_attendance_client(
    record_handler: Any,
    *,
    score_count: int = 45,
) -> TronClassClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/":
            return httpx.Response(200, text=HOMEPAGE_HTML)
        if path.endswith("/rollcall-score"):
            return httpx.Response(200, json={"rollcall_count": score_count})
        if path.endswith("/rollcall/setting"):
            return httpx.Response(200, json={})
        if "/student/85584/rollcalls" in path:
            return record_handler(request)
        return httpx.Response(404)

    return _make_client(handler)


def test_tc01_effective_page_size_reconciles_only_when_total_is_present() -> None:
    records = [{"id": index} for index in range(1, 21)]

    assert (
        tronclass._effective_page_size(
            {"page_size": 100},
            requested_page_size=100,
            page_records=records,
        )
        == 100
    )
    assert (
        tronclass._effective_page_size(
            {"page_size": 100, "total": 45},
            requested_page_size=100,
            page_records=records,
        )
        == 20
    )


def test_tc01_list_courses_reconciles_echoed_page_size_with_actual_cap() -> None:
    calls: list[str] = []
    courses = [{"id": index, "name": f"Course {index}"} for index in range(1, 46)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/my-courses":
            return httpx.Response(404)
        page = int(request.url.params["page"])
        calls.append(str(page))
        start = (page - 1) * 20
        return httpx.Response(
            200,
            json={
                "page": page,
                "page_size": 100,
                "total": 45,
                "courses": courses[start : start + 20],
            },
        )

    result = _make_client(handler).list_courses(page_size=100)

    assert calls == ["1", "2", "3"]
    assert result["count"] == 45
    assert [item["id"] for item in result["courses"]] == list(range(1, 46))


def test_tc01_attendance_reconciles_echoed_page_size_and_calculates_rate() -> None:
    calls: list[str] = []
    records = [
        _attendance_record(record_id, present=record_id <= 20)
        for record_id in range(1, 46)
    ]

    def record_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(str(page))
        start = (page - 1) * 20
        return httpx.Response(
            200,
            json={
                "page": page,
                "page_size": 100,
                "total": 45,
                "rollcalls": records[start : start + 20],
            },
        )

    result = _make_attendance_client(record_handler, score_count=45).get_course_attendance(
        49190,
        page_size=100,
    )

    assert calls == ["1", "2", "3"]
    assert result["total_record_count"] == 45
    assert result["absent_count"] == 25
    assert result["attendance_rate"] == 44.4
    assert result["attendance_rate_display"] == "44.4%"


def test_tc01_announcements_reconcile_echoed_page_size_across_pages() -> None:
    calls: list[str] = []
    bulletins = [
        {"id": index, "title": f"Bulletin {index}"}
        for index in range(1, 46)
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/org-bulletin/bulletins":
            return httpx.Response(404)
        page = int(request.url.params["page"])
        calls.append(str(page))
        start = (page - 1) * 20
        return httpx.Response(
            200,
            json={
                "page": page,
                "page_size": 100,
                "total": 45,
                "bulletins": bulletins[start : start + 20],
            },
        )

    tc = _make_client(handler)
    results = [
        tc.list_announcements(course_id=0, page=page, page_size=50)
        for page in range(1, 4)
    ]

    assert calls == ["1", "2", "3"]
    assert [item["count"] for item in results] == [20, 20, 5]
    assert [item["has_more"] for item in results] == [True, True, False]
    collected = [bulletin["id"] for item in results for bulletin in item["bulletins"]]
    assert collected == list(range(1, 46))


def test_tc02_attendance_stops_on_empty_page() -> None:
    calls: list[str] = []

    def record_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(str(page))
        if page == 1:
            return httpx.Response(
                200,
                json={"pages": 50, "rollcalls": [_attendance_record(1, present=True)]},
            )
        return httpx.Response(200, json={"pages": 50, "rollcalls": []})

    result = _make_attendance_client(record_handler, score_count=1).get_course_attendance(1)

    assert calls == ["1", "2"]
    assert result["total_record_count"] == 1


def test_tc02_attendance_stops_on_repeated_page_fingerprint() -> None:
    calls: list[str] = []
    repeated = [
        _attendance_record(1, present=True),
        _attendance_record(2, present=False),
    ]

    def record_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["page"])
        return httpx.Response(200, json={"pages": 50, "rollcalls": repeated})

    result = _make_attendance_client(record_handler, score_count=2).get_course_attendance(1)

    assert calls == ["1", "2"]
    assert result["total_record_count"] == 2


def test_tc02_attendance_stops_when_modified_page_has_no_new_ids() -> None:
    calls: list[str] = []

    def record_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(str(page))
        record = _attendance_record(1, present=True)
        record["page_marker"] = page
        return httpx.Response(200, json={"pages": 50, "rollcalls": [record]})

    result = _make_attendance_client(record_handler, score_count=1).get_course_attendance(1)

    assert calls == ["1", "2"]
    assert result["total_record_count"] == 1


def test_tc02_attendance_short_circuits_when_total_reached() -> None:
    calls: list[str] = []

    def record_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["page"])
        return httpx.Response(
            200,
            json={
                "pages": 50,
                "total": 2,
                "rollcalls": [
                    _attendance_record(1, present=True),
                    _attendance_record(2, present=True),
                ],
            },
        )

    result = _make_attendance_client(record_handler, score_count=2).get_course_attendance(1)

    assert calls == ["1"]
    assert result["total_record_count"] == 2


def test_tc02_attendance_enforces_record_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tronclass, "MAX_ATTENDANCE_RECORDS", 3)
    calls: list[str] = []

    def record_handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(str(page))
        return httpx.Response(
            200,
            json={"pages": 50, "rollcalls": [_attendance_record(page, present=True)]},
        )

    tc = _make_attendance_client(record_handler, score_count=50)
    with pytest.raises(AppError) as err:
        tc.get_course_attendance(1)

    assert err.value.code == "unexpected_upstream_schema"
    assert calls == ["1", "2", "3", "4"]


def test_tc02_attendance_rejects_declared_total_over_record_cap() -> None:
    calls: list[str] = []

    def record_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params["page"])
        return httpx.Response(
            200,
            json={
                "pages": 50,
                "total": tronclass.MAX_ATTENDANCE_RECORDS + 1,
                "rollcalls": [_attendance_record(1, present=True)],
            },
        )

    tc = _make_attendance_client(record_handler)
    with pytest.raises(AppError) as err:
        tc.get_course_attendance(1)

    assert err.value.code == "unexpected_upstream_schema"
    assert calls == ["1"]


@pytest.mark.parametrize(
    ("page", "payload"),
    [
        (1, {"pages": 5, "total": 45, "page_size": 100, "bulletins": []}),
        (1, {"total": 45, "bulletins": []}),
        (2, {"pages": 5, "bulletins": []}),
        (1, {"bulletins": []}),
    ],
)
def test_tc03_empty_announcement_page_never_reports_has_more(
    page: int,
    payload: dict[str, Any],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path != "/api/org-bulletin/bulletins":
            return httpx.Response(404)
        return httpx.Response(200, json=payload)

    result = _make_client(handler).list_announcements(
        course_id=0,
        page=page,
        page_size=50,
    )

    assert result["count"] == 0
    assert result["has_more"] is False


@pytest.mark.parametrize(
    ("app", "expected_host", "expected_path", "expected_via_cas"),
    [
        (
            {"url": "HTTPS://urp.cityu.edu.mo/soffice/IdentityLogin.aspx?goto=1"},
            "urp.cityu.edu.mo",
            "/soffice/IdentityLogin.aspx",
            False,
        ),
        (
            {
                "url": (
                    "HTTPS://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login?"
                    "service=HTTPS%3A%2F%2Furp.cityu.edu.mo%2Fsoffice%2FIdentityLogin.aspx"
                )
            },
            "urp.cityu.edu.mo",
            "/soffice/IdentityLogin.aspx",
            True,
        ),
        (
            {"url": "https://urp.cityu.edu.mo/keep/path?service=not-a-url"},
            "urp.cityu.edu.mo",
            "/keep/path",
            False,
        ),
        (
            {"url": "https://urp.cityu.edu.mo/keep/path?service=ftp%3A%2F%2Fevil.example%2Fx"},
            "urp.cityu.edu.mo",
            "/keep/path",
            False,
        ),
        (
            {"url": "https://urp.cityu.edu.mo/keep/path?service=https%3A%2F%2F%5Bbroken"},
            "urp.cityu.edu.mo",
            "/keep/path",
            False,
        ),
        (
            {"url": "https://[broken"},
            "",
            "",
            False,
        ),
        (
            {
                "url": (
                    "https://urp.cityu.edu.mo/keep/path?"
                    "service=http%3A%2F%2Fexample.test%2Fnext"
                )
            },
            "example.test",
            "/next",
            True,
        ),
    ],
)
def test_tc04_sanitize_app_entry_handles_uppercase_and_malformed_urls(
    app: dict[str, Any],
    expected_host: str,
    expected_path: str,
    expected_via_cas: bool,
) -> None:
    entry = TronClassClient._sanitize_app_entry(app)

    assert entry["target_host"] == expected_host
    assert entry["target_path"] == expected_path
    assert entry["via_cas_sso"] is expected_via_cas


REQUIRED_TEXT_EXTENSIONS = (
    ".text",
    ".markdown",
    ".mdown",
    ".mkd",
    ".rst",
    ".tsv",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".properties",
    ".log",
)


@pytest.mark.parametrize("extension", REQUIRED_TEXT_EXTENSIONS)
def test_tc05_extract_document_text_supports_required_plain_text_formats(
    tmp_path: Path,
    extension: str,
) -> None:
    assert extension in materials.TEXT_EXTENSIONS
    content = f"heading {extension}\nsecond line\n"
    path = tmp_path / f"courseware{extension}"
    path.write_text(content, encoding="utf-8")

    text, meta = materials.extract_document_text(path)

    assert meta["supported_text"] is True
    assert meta["format"] == extension.lstrip(".")
    assert meta["truncated"] is False
    assert text == content


def test_tc05_plain_text_normalizes_crlf_and_cr_line_endings(tmp_path: Path) -> None:
    path = tmp_path / "courseware.txt"
    path.write_bytes(b"heading\r\nsecond line\rthird line\n")

    text, meta = materials.extract_document_text(path)

    assert meta["supported_text"] is True
    assert meta["format"] == "txt"
    assert text == "heading\nsecond line\nthird line\n"


@pytest.mark.parametrize(
    "next_statement",
    [
        "var next = { user: { id: 999 } };",
        "let next = { user: { id: 999 } };",
        "const next = { user: { id: 999 } };",
        "function load() { return { user: { id: 999 } }; }",
        "class Next { render() { use({ user: { id: 999 } }); } }",
        "if (ready) { use({ user: { id: 999 } }); }",
        "for (;;) { use({ user: { id: 999 } }); }",
        "while (ready) { use({ user: { id: 999 } }); }",
        "return { user: { id: 999 } };",
        "next={ user: { id: 999 } };",
    ],
)
def test_tc06_js_asi_stops_assignment_before_next_statement(
    next_statement: str,
) -> None:
    html = (
        "<script>globalData = null\n"
        f"{next_statement}\n"
        "</script>"
    )

    assert _extract_global_user_id(html) == (False, None)


def test_tc06_js_asi_keeps_multiline_rhs_expression() -> None:
    html = """
    <script>
    globalData = condition
      ? { user: { id: 741 } }
      : { user: { id: 852 } };
    </script>
    """

    assert _extract_global_user_id(html) == (True, "741")


def test_xm01_unicode_digits_and_content_length_do_not_raise_value_error(
    tmp_path: Path,
) -> None:
    assert tronclass._optional_nonnegative_int("²") is None
    assert tronclass._declared_page_count({"pages": "²"}) == 1
    assert _extract_global_user_id(
        "<script>globalData = { user: { id: '²' } };</script>"
    ) == (True, None)

    class StubStreamClient:
        @contextlib.contextmanager
        def stream_first_hop(
            self,
            path: str,
            *,
            accept: str,
            timeout: float,
        ):
            del accept, timeout
            headers = {
                "content-length": "²",
                "content-disposition": 'attachment; filename="notes.text"',
            }
            yield (
                200,
                headers,
                f"https://{TRONCLASS_HOST}{path}",
                lambda chunk_size=65536: iter([b"plain text"]),
            )

    staged = tmp_path / "staged.part"
    resolved_name, _, _ = materials._download_upload_to_staged_path(
        _seed_vault(),
        42,
        staged,
        filename_hint="notes.text",
        http_client=StubStreamClient(),  # type: ignore[arg-type]
    )

    assert resolved_name == "notes.text"
    assert staged.read_bytes() == b"plain text"
