"""Synthetic, isolated search cases. No school account is used."""

from __future__ import annotations

import json
from unittest.mock import Mock

import httpx
import pytest

from cityu_tronclass_mcp.config import TRONCLASS_HOST
from cityu_tronclass_mcp.course_search import collect_course_content, search_course_content
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.materials import (
    MAX_MATERIAL_BYTES,
    list_course_files,
    require_downloadable_upload,
)
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def upload(uid, name="課堂資料.PDF", **overrides):
    return {
        "id": uid,
        "name": name,
        "type": "document",
        "size": 12,
        "created_at": "2026-12-31T16:00:00Z",
        "updated_at": "2027-02-01T00:00:00+08:00",
        "allow_download": True,
        "key": "never-relay",
        "owner_id": "never-relay",
        "thumbnail": "https://invalid.example/never-relay",
        **overrides,
    }


def activity(aid, *uploads):
    return dict(id=aid, title=f"Lecture {aid}", module_id=aid, type="material", uploads=list(uploads))


def bulletin(bid, **overrides):
    return {
        "id": bid,
        "title": "NOTICE",
        "created_at": "2026-12-31T18:35:26Z",
        "content": "評核要求 https://invalid.example/?token=never-relay",
        "uploads": [upload(7)],
        "created_by": {"name": "never-relay"},
        **overrides,
    }


class Client:
    def __init__(self):
        self.calls = []
        self.activities = {}
        self.bulletins = {}
        self.module_error = None

    def list_course_materials(self, cid):
        self.calls.append(("files", cid))
        value = self.activities[cid]
        if isinstance(value, AppError):
            raise value
        return {"activities": value, "source_url": "https://invalid.example/never-relay"}

    def get_course_modules(self, cid):
        self.calls.append(("modules", cid))
        if self.module_error:
            raise self.module_error
        return {"modules": [{"id": 1, "title": "導論"}, {"id": 2, "title": "研究"}]}

    def list_announcements(self, *, course_id, page, page_size):
        self.calls.append(("bulletins", course_id, page))
        value = self.bulletins[course_id, page]
        if isinstance(value, AppError):
            raise value
        rows, more = value
        return {"bulletins": rows, "has_more": more, "source_url": "https://invalid.example/never-relay"}


def test_file_search_dedupes_uploads_preserves_locations_and_explicit_courses():
    tc = Client()
    tc.activities = {
        1: [activity(1, upload(7)), activity(2, upload(7), upload(8))],
        2: [activity(1, upload(7), upload(9, "筆記.docx", size=None))],
    }
    data = search_course_content(tc, [1, 2, 1])
    assert data["coverage"]["complete"]
    assert tc.calls == [("files", 1), ("modules", 1), ("files", 2), ("modules", 2)]
    assert data["total_matches"] == 4 and not data["has_more"]
    assert len(data["items"][0]["locations"]) == 2
    assert data["items"][0]["same_name_other_uploads"] == 1
    plan = data["download_plan"]
    assert plan["count"] == 3 and plan["excluded"] == {"duplicate_upload": 1}
    assert plan["known_size_bytes"] == 24 and plan["unknown_size_count"] == 1
    assert plan["items"][0]["suggested_path"] == "course_1/module_1/7_課堂資料.PDF"
    assert "never-relay" not in json.dumps(data)
    filtered = search_course_content(tc, [1, 2], module="导论", keyword="课堂", file_type=".pdf", limit=1)
    assert filtered["total_matches"] == 2 and filtered["next_offset"] == 1
    assert filtered["items"][0]["locations"][0]["module_title"] == "導論"
    assert len(filtered["items"][0]["locations"]) == 1
    second = search_course_content(tc, [1, 2], module="1", keyword="课堂", file_type="document", offset=1)
    assert second["count"] == 1 and second["items"][0]["course_id"] == 2
    assert not search_course_content(tc, [1, 2], offset=100)["items"]


def test_file_dates_use_upload_record_in_macau_only():
    tc = Client()
    tc.activities[1] = [
        activity(
            1,
            upload(1),
            upload(2, created_at=None),
            upload(3, created_at="2027-01-01"),
            upload(4, created_at="bad"),
        )
    ]
    result = search_course_content(tc, [1], start_date="2027-01-01", end_date="2027-01-01")
    assert result["count"] == 1 and result["items"][0]["created_at"] == "2027-01-01T00:00:00+08:00"
    assert result["date_filter"]["excluded_undated_rows"] == 3
    assert search_course_content(tc, [1], end_date="2026-12-31")["count"] == 0
    assert search_course_content(tc, [1], start_date="2027-02-01", date_field="updated_at")["count"] == 4
    assert search_course_content(tc, [1])["count"] == 4


@pytest.mark.parametrize("flag", [False, 0, "0", "false", "unknown", {"key": True}])
def test_duplicate_denials_apply_even_outside_selected_module_and_at_redemption(flag):
    tc = Client()
    tc.activities[1] = [activity(1, upload(10)), activity(2, upload("10", allow_download=flag))]
    result = search_course_content(tc, [1], module="1")
    assert result["download_plan"]["excluded"] == {"restricted": 1}
    assert not result["items"][0]["downloadable"]
    with pytest.raises(AppError, match="禁止下載") as failure:
        require_downloadable_upload(tc, 1, 10)
    assert failure.value.code == "download_not_allowed"


def test_plan_never_downloads_or_includes_oversized_restricted_or_unknown_permissions():
    tc = Client()
    tc.activities[1] = [
        activity(
            1,
            upload(1, allow_download=None),
            upload(2, deleted=True),
            upload(3, size=MAX_MATERIAL_BYTES + 1),
            upload(4, "../../x.txt", size=MAX_MATERIAL_BYTES),
        )
    ]
    plan = search_course_content(tc, [1])["download_plan"]
    assert plan["excluded"] == {"permission_unknown": 1, "restricted": 1, "file_too_large": 1}
    assert plan["items"][0]["suggested_path"] == "course_1/module_1/4_x.txt"
    assert plan["known_size_bytes"] == MAX_MATERIAL_BYTES
    blocked = search_course_content(tc, [1], disabled=frozenset({"get_course_file_download_link"}))
    assert blocked["download_plan"]["count"] == 0
    assert blocked["download_plan"]["excluded"] == {"tool_disabled": 4}
    assert not any("download_url" in row for row in blocked["items"])
    # Null had an explicit legacy fallback. New planning needs affirmative evidence.
    assert require_downloadable_upload(tc, 1, 1)["downloadable"]


def test_course_mismatches_and_malformed_uploads_cannot_cross_scopes():
    tc = Client()
    tc.activities[1] = [dict(activity(1, upload(4)), course_id=2)]
    with pytest.raises(AppError) as failure:
        list_course_files(tc, 1)
    assert failure.value.code == "course_mismatch"
    tc.activities[1] = [activity(1, upload(True), upload(0), {}, upload("9"), None)]
    result = search_course_content(tc, [1])
    assert not result["coverage"]["complete"] and result["count"] == 1
    assert result["items"][0]["upload_id"] == 9


def test_partial_files_include_failed_sources_and_module_errors_without_exception_text():
    tc = Client()
    tc.activities = {1: [activity(1, upload(1))], 2: AppError("rate_limited", "never-relay")}
    tc.module_error = AppError("upstream_error", "never-relay")
    result = search_course_content(tc, [1, 2])
    sources = result["coverage"]["sources"]
    assert result["count"] == 1 and not result["coverage"]["complete"]
    assert sources[0]["module_error"] == "upstream_error" and sources[1]["error_code"] == "rate_limited"
    assert "never-relay" not in json.dumps(result)
    with pytest.raises(AppError) as failure:
        search_course_content(tc, [2])
    assert failure.value.code == "rate_limited"
    tc.activities[2] = AppError("not_authenticated", "expired")
    with pytest.raises(AppError) as expired:
        search_course_content(tc, [1, 2])
    assert expired.value.code == "not_authenticated"


@pytest.mark.parametrize(
    "source",
    ["list_course_files", "list_course_materials", "get_course_modules", "list_announcements"],
)
def test_disabled_dependencies_never_contact_tronclass(source):
    tc = Client()
    kind = "announcements" if source == "list_announcements" else "files"
    with pytest.raises(AppError) as failure:
        search_course_content(tc, [1], kind=kind, disabled=frozenset({source}))
    assert failure.value.code == "tool_disabled"
    assert failure.value.details["disabled_sources"] == [source] and not tc.calls


@pytest.mark.parametrize(
    ("ids", "options"),
    [
        ([], {}),
        ([0], {}),
        ([True], {}),
        ([-1], {}),
        (list(range(1, 10)), {}),
        ([1], {"limit": 101}),
        ([1], {"offset": -1}),
        ([1], {"kind": "unknown"}),
        ([1], {"start_date": "20270202"}),
        ([1], {"end_date": "2027-02-29"}),
        ([1], {"start_date": "2028-01-01", "end_date": "2027-12-31"}),
        ([1], {"date_field": "due_date"}),
        ([0], {"kind": "announcements", "module": "1"}),
    ],
)
def test_invalid_queries_rejected_before_requests(ids, options):
    tc = Client()
    with pytest.raises(AppError):
        search_course_content(tc, ids, **options)
    assert not tc.calls


def test_bulletin_search_multiple_sources_and_attachment_metadata_only():
    tc = Client()
    tc.bulletins = {
        (0, 1): ([bulletin(1), bulletin(2, deleted=True)], False),
        (1, 1): ([bulletin(1, updated_at="2027-01-04T11:01:00Z")], False),
    }
    rows = search_course_content(tc, [0, 1], kind="announcements", keyword="评核", start_date="2027-01-01")
    assert rows["count"] == 2 and rows["coverage"]["complete"]
    assert "download_plan" not in rows and "never-relay" not in json.dumps(rows)
    org, course = rows["items"]
    assert org["source_url"].endswith("/api/org-bulletin/bulletins?page=1&page_size=50&conditions=%7B%7D")
    assert not org["update_time_reported"] and course["update_time_reported"]
    assert org["attachment_count"] == 1 and org["attachments"][0]["id"] == 7
    attachment_match = search_course_content(tc, [1], kind="announcements", keyword="资料")
    assert attachment_match["count"] == 1


@pytest.mark.parametrize(
    "second",
    [([bulletin(2)], True), ([bulletin(1)], False), ([], False), AppError("network_error", "never-relay")],
)
def test_budget_duplicates_empty_and_failed_pages_preserve_partial_results(second):
    tc = Client()
    tc.bulletins = {(1, 1): ([bulletin(1)], True), (1, 2): second}
    result = collect_course_content(tc, [1], kind="announcements", disabled=frozenset())
    assert not result["coverage"]["complete"]
    assert result["items"][0]["id"] == 1 and "never-relay" not in json.dumps(result)
    assert len(tc.calls) == 2


def test_account_change_during_search_discards_all_results():
    vault = SessionVault()

    def switch(lineage):
        vault.save(
            SessionRecord(
                auth_method="browser_sso",
                tronclass_lineage_id=lineage,
                cookies=[StoredCookie(name="session", value="synthetic", domain=TRONCLASS_HOST)],
            )
        )

    switch("first")

    def handler(request):
        switch("second")
        return httpx.Response(200, json={"bulletins": [bulletin(1)]})

    tc = TronClassClient(TronClassHttpClient(vault, transport=httpx.MockTransport(handler)))
    with pytest.raises(AppError) as failure:
        search_course_content(tc, [1, 2], kind="announcements")
    assert failure.value.code == "session_changed"


def test_refresh_ignores_both_course_and_module_cache():
    tc = Client()
    tc.activities[1] = [activity(1, upload(1))]
    search_course_content(tc, [1])
    tc.activities[1] = [activity(2, upload(2))]
    observed = collect_course_content(tc, [1], kind="files", disabled=frozenset(), refresh=True)
    assert tc.calls == [("files", 1), ("modules", 1)] * 2
    assert observed["items"][0]["upload_id"] == 2
    assert observed["coverage"]["sources"][0]["from_cache"] is False


@pytest.mark.parametrize(
    "bad_row",
    [
        None,
        {"id": 2},
        {"id": 2, "uploads": {}},
        {"id": 2, "uploads": None},
        {"uploads": [upload(7)]},
    ],
)
def test_incomplete_activity_schema_does_not_confirm_absence(bad_row):
    tc = Client()
    tc.activities[1] = [activity(1, upload(3)), bad_row]
    observed = collect_course_content(tc, [1], kind="files", disabled=frozenset(), refresh=True)
    assert not observed["coverage"]["complete"]
    assert observed["items"][0]["upload_id"] == 3


def test_truncation_is_explicit_and_partial_bulletins_not_a_change_baseline():
    tc = Client()
    tc.activities[1] = [activity(number, upload(1)) for number in range(1, 22)]
    result = search_course_content(tc, [1])
    assert len(result["items"][0]["locations"]) == 20
    assert result["items"][0]["locations_truncated"]
    row = bulletin(4, content="x" * 7997 + "...", uploads=[upload(n) for n in range(1, 22)])
    tc.bulletins[1, 1] = [row], False
    data = search_course_content(tc, [1], kind="announcements")
    assert not data["coverage"]["complete"] and data["coverage"]["sources"][0]["text_truncated"]
    item = data["items"][0]
    assert len(item["excerpt"]) == 400 and item["excerpt_truncated"]
    assert item["attachment_count"] == 21 and item["attachments_truncated"]
    assert len(item["attachments"]) == 20


def test_content_omits_contact_fields_and_capability_urls():
    tc = Client()
    tc.bulletins[1, 1] = (
        [bulletin(1, content="Help text person@example.invalid /downloads/never-relay token=never-relay")],
        False,
    )
    data = search_course_content(tc, [1], kind="announcements")
    assert "Help text" in data["items"][0]["excerpt"]
    assert "example.invalid" not in json.dumps(data) and "never-relay" not in json.dumps(data)


def test_notifications_only_explain_the_returned_window():
    def handler(request):
        assert request.method == "GET" and request.url.path == "/api/alert/messages"
        return httpx.Response(200, json={"data": [{"id": 1, "content": "<p>Message</p>"}]})

    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[StoredCookie(name="session", value="synthetic", domain=TRONCLASS_HOST)],
        )
    )
    tc = TronClassClient(TronClassHttpClient(vault, transport=httpx.MockTransport(handler)))
    result = tc.list_notifications()
    assert result["messages"] == [{"id": 1, "content": "Message"}]
    assert result["coverage"] == {
        "scope": "current_response",
        "history_complete": None,
        "read_status_verified": False,
    }


@pytest.mark.parametrize("visibility", [{"published": False}, {"is_hidden": True}, {"deleted": True}])
def test_nonpublic_activities_never_list_files_or_authorize_redemption(visibility):
    tc = Client()
    tc.activities[1] = [dict(activity(1, upload(1)), **visibility)]
    assert not list_course_files(tc, 1)["files"]
    assert search_course_content(tc, [1])["download_plan"]["count"] == 0
    with pytest.raises(AppError) as rejected:
        require_downloadable_upload(tc, 1, 1)
    assert rejected.value.code == "upload_not_found_in_course"


@pytest.mark.parametrize(
    ("kind", "source"),
    [
        ("exam", "list_course_exams"),
        ("Quiz_Activity", "list_course_exams"),
        ("homework", "list_course_assignments"),
        ("assignment-activity", "list_course_assignments"),
        ("forum", "list_course_discussions"),
        ("bulletin", "list_announcements"),
        ("urp_pending_survey", "get_teaching_evaluations"),
    ],
)
def test_policy_filters_each_upload_position_without_mutating_cache(kind, source):
    tc = Client()
    tc.activities[1] = [
        dict(activity(1, upload(3, "private.pdf"), upload(4, "private.pdf")), title="private", type=kind),
        activity(2, upload(3, "allowed.pdf")),
    ]
    disabled = frozenset({source})
    result = search_course_content(tc, [1], disabled=disabled)
    assert result["count"] == 1 and "private" not in json.dumps(result)
    assert not result["coverage"]["complete"] and result["coverage"]["sources"][0]["policy_filtered"]
    assert not any("private" in str(loc) for loc in result["items"][0]["locations"])
    assert require_downloadable_upload(tc, 1, 3, disabled=disabled)["name"] == "allowed.pdf"
    with pytest.raises(AppError) as rejected:
        require_downloadable_upload(tc, 1, 4, disabled=disabled)
    assert rejected.value.code == "upload_not_found_in_course"
    assert list_course_files(tc, 1)["file_count"] == 3


def test_download_rechecks_role_if_upload_moves_after_ticket_issue(tmp_path):
    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[StoredCookie(name="session", value="synthetic", domain=TRONCLASS_HOST)],
        )
    )
    tc = Client()
    tc.activities[1] = [activity(1, upload(1))]
    http = TronClassHttpClient(
        vault, transport=httpx.MockTransport(lambda req: pytest.fail("blob requested"))
    )
    disabled = frozenset({"list_course_exams"})
    broker = DownloadLinkBroker(
        vault,
        http_client=http,
        tronclass=tc,
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.invalid",
        disabled_tools=disabled,
    )
    try:
        assert require_downloadable_upload(tc, 1, 1, disabled=disabled)
        ticket = broker.issue(course_id=1, upload_id=1, filename="example.pdf")
        tc.activities[1] = [dict(activity(2, upload(1)), type="exam")]
        with pytest.raises(AppError) as rejected:
            broker.consume_and_prepare(ticket["download_url"].rsplit("/", 1)[1])
        assert rejected.value.code == "upload_not_found_in_course"
    finally:
        broker.close()


@pytest.mark.parametrize("target", ["modules", "activities"])
def test_incomplete_single_page_sources_propagate_to_search_and_skip_cache(target):
    tc = Client()
    if target == "modules":
        tc.get_course_modules = lambda _cid: {"modules": [], "complete": False}
    else:
        tc.list_course_materials = lambda _cid: {"activities": [], "complete": False}
    tc.activities[1] = []
    assert not list_course_files(tc, 1)["complete"]
    result = search_course_content(tc, [1])
    assert not result["coverage"]["complete"]
    assert not result["coverage"]["sources"][0]["from_cache"]


@pytest.mark.parametrize(
    ("course_id", "extra", "rows"),
    [
        (0, {"total": 1}, []),
        (1, {"total": 1}, []),
        (0, {"pages": 3}, []),
        (1, {"total_pages": 2}, [bulletin(1)]),
        (1, {"has_more": True}, [bulletin(1)]),
        (0, {"pages": 1, "total": 2}, [bulletin(1)]),
        (0, {"page": 3, "pages": 1}, [bulletin(1)]),
        (0, {"total": "?"}, []),
        (0, {"pages": 0}, [bulletin(1)]),
        (0, {"pages": 1, "total_pages": 2}, []),
    ],
)
def test_contradictory_bulletin_pages_are_not_treated_as_final(course_id, extra, rows):
    http = Mock(vault=None)
    http.get_json.return_value = {"bulletins": rows, **extra}, "/bulletins"
    tc = TronClassClient(http)
    page = tc.list_announcements(course_id=course_id)
    assert page["gaps"] and not page["page_complete"] and not page["complete"]
    result = search_course_content(tc, [course_id], kind="announcements")
    assert not result["coverage"]["complete"]
    assert result["coverage"]["sources"][0]["gaps"]


@pytest.mark.parametrize("second_total", [2, 3, 4])
def test_combined_bulletin_pages_check_declared_count(second_total):
    http = Mock(vault=None)
    http.get_json.side_effect = [
        ({"bulletins": [bulletin(1)], "pages": 2, "total": 2}, "/bulletins"),
        ({"bulletins": [bulletin(2)], "pages": 2, "total": second_total}, "/bulletins"),
    ]
    result = search_course_content(TronClassClient(http), [0], kind="announcements")
    assert result["count"] == 2
    assert result["coverage"]["complete"] == (second_total == 2)


def test_bulletin_matches_show_evidence_beyond_initial_excerpt_and_attachment_limit():
    tc = Client()
    uploads = [upload(i) for i in range(1, 22)] + [upload(22, "專題設計.pdf")]
    tc.bulletins[1, 1] = [bulletin(1, content="x" * 2100 + "專題設計", uploads=uploads)], False
    item = search_course_content(tc, [1], kind="announcements", keyword="专题设计")["items"][0]
    assert item["matched_fields"] == ["content", "attachment_name"]
    assert item["attachments"][0]["id"] == 22 and "專題設計" in item["excerpt"]
    assert item["page_size"] == 50


def test_nested_total_conflicts_in_empty_bulletins_are_not_conclusive():
    http = Mock(vault=None)
    http.get_json.return_value = {"bulletins": [], "meta": {"total": 1}}, "/bulletins"
    tc = TronClassClient(http)
    for cid in (0, 7):
        assert not tc.list_announcements(course_id=cid)["complete"]
        assert not search_course_content(tc, [cid], kind="announcements")["coverage"]["complete"]
