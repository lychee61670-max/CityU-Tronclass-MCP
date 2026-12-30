"""Graduation issuance checks with an in-memory login and synthetic upstream only."""

from __future__ import annotations

from unittest.mock import Mock

import httpx
import pytest

from cityu_tronclass_mcp.config import URP_HOST
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import parse_graduation_documents, parse_graduation_status
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, StoredCookie

DOCUMENT = {"Para_PhsiName": "A", "Para_DispName": "畢業文件", "Para_DispNameInEnglish": "Example"}
AMBIGUOUS = [
    {"status": "graduated", "Status": "notGraduated"},
    {"status": "notGraduated", "Status": "graduated"},
    {"status": "graduated", "STATUS": "outOfThreshold"},
    {"status": "graduated", "eligible": False},
    {"Status": "graduated", "Eligible": "false"},
    {"status": "graduated", "isEligible": 0},
    {"status": "graduated", "downloadable": False},
    {"status": "graduated", "Eligible": None},
    {"status": "notGraduated", "eligible": True},
    '{"status":"graduated"}',
    '"graduated',
    'graduated"',
    '""graduated""',
    '"graduated""',
    {"status": '"graduated'},
]


@pytest.mark.parametrize("payload", AMBIGUOUS)
def test_reject_inconsistent_or_malformed_graduation_status(payload):
    with pytest.raises(AppError) as exc:
        parse_graduation_status(payload)
    assert exc.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    ("status", "eligible"),
    [
        ("graduated", True),
        (' "graduated" ', True),
        ({"status": "graduated", "Status": " graduated ", "eligible": True}, True),
        ({"status": "", "Status": "notGraduated", "eligible": False}, False),
        ({"status": "outOfThreshold", "eligible": False}, False),
        ("pendingReview", False),
    ],
)
def test_consistent_status_contract(status, eligible):
    assert parse_graduation_status(status)["eligible"] is eligible


@pytest.mark.parametrize(
    "code",
    [
        {"value": "hidden-example"},
        ["A"],
        True,
        3,
        "A/B",
        r"A\B",
        "A%2fB",
        "A?option=1",
        "A#part",
        "..",
        ".",
        "A\x00B",
    ],
)
def test_invalid_document_code_is_never_stringified_or_used_as_a_path(code):
    with pytest.raises(AppError) as exc:
        parse_graduation_documents([{**DOCUMENT, "Para_PhsiName": code}])
    assert exc.value.code == "unexpected_upstream_schema"
    assert "hidden-example" not in str(exc.value)


def _service(*, status="graduated", documents=None, switch_at="", fault="", identity="login"):
    """Build distinct synthetic sessions without reading any filesystem vault."""
    record = SessionRecord(
        auth_method="fixture",
        account_key="example-one",
        login_lineage_id="fixture-one",
        cookies=[StoredCookie(name="fixture", value="sample", domain=URP_HOST)],
    )
    vault = Mock()
    vault.load.return_value = record
    vault.update_cookies.return_value = False
    trace = []
    broker = Mock()
    broker.issue_external_url.return_value = {"single_use": True}
    tc = Mock(spec=["find_campus_app_url"])
    tc.find_campus_app_url.return_value = f"https://{URP_HOST}/Edurp.Web/outerLoginForStudent?other=example"

    def respond(request):
        assert request.url.host == URP_HOST
        step = request.url.path.rsplit("/", 1)[-1]
        trace.append(step)
        if switch_at == step:
            # Replacing the account under a stale lineage should fail closed too.
            vault.load.return_value = record.model_copy(
                update={
                    "account_key": "example-two",
                    "login_lineage_id": "fixture-one" if identity == "account" else "fixture-two",
                }
            )
        if step == "outerLoginForStudent":
            return httpx.Response(200, text="<html>example</html>")
        if step == "Student":
            assert request.method == "POST"
            return httpx.Response(200, json={"Role": "Student"})
        assert request.method == "GET"
        if step == "GraduationStatus":
            return httpx.Response(206 if fault == "partial-status" else 200, json=status)
        if step == "GetExportFilePara":
            return httpx.Response(
                206 if fault == "partial-list" else 200, json=[DOCUMENT] if documents is None else documents
            )
        assert "/Download/" in request.url.path
        if fault == "timeout":
            raise httpx.ReadTimeout("example", request=request)
        if fault == "connect":
            raise httpx.ConnectError("example", request=request)
        if fault == "503":
            return httpx.Response(503)
        if fault == "partial":
            return httpx.Response(206, json=f"https://{URP_HOST}/not-a-complete-result")
        if fault == "redirect":
            return httpx.Response(302, json=f"https://{URP_HOST}/not-a-result")
        if fault == "invalid-json":
            return httpx.Response(200, text="bad data")
        if fault == "wrong-type":
            return httpx.Response(200, json={"result": "wrong type"})
        return httpx.Response(200, json=f"https://{URP_HOST}/test-fixture.pdf")

    client = UrpServicesClient(vault, rpm=6000, tronclass=tc, transport=httpx.MockTransport(respond))
    return client, broker, trace


@pytest.mark.parametrize("query", ["a", " Example ", "畢業文件", "eXample"])
def test_unique_selection_still_works_with_code_or_name(query):
    service, broker, trace = _service()
    result = service.get_graduation_document_download_link(query, download_broker=broker)
    assert result["document_id"] == "A" and result["single_use"] is True
    assert "test-fixture.pdf" not in str(result)
    assert trace[-3:] == ["GraduationStatus", "GetExportFilePara", "A"]
    broker.issue_external_url.assert_called_once()


@pytest.mark.parametrize(
    ("query", "other"),
    [
        ("畢業文件", {"Para_PhsiName": "B", "Para_DispName": "畢業文件"}),
        ("example", {"Para_PhsiName": "B", "Para_DispNameInEnglish": "EXAMPLE"}),
        ("A", {"Para_PhsiName": "a"}),
        ("A", {"Para_PhsiName": "B", "Para_DispName": "A"}),
        ("畢業文件", {"Para_PhsiName": "a", "Para_DispName": "不同名稱"}),
    ],
)
def test_reject_ambiguous_document_without_requesting_a_link(query, other):
    for docs in ([DOCUMENT, other], [other, DOCUMENT]):
        service, broker, trace = _service(documents=docs)
        with pytest.raises(AppError) as exc:
            service.get_graduation_document_download_link(query, download_broker=broker)
        assert exc.value.code == "ambiguous_document"
        assert trace[-1] == "GetExportFilePara"
        broker.issue_external_url.assert_not_called()


def test_unambiguous_code_can_disambiguate_shared_label():
    service, broker, _ = _service(documents=[DOCUMENT, {**DOCUMENT, "Para_PhsiName": "B"}])
    assert service.get_graduation_document_download_link("B", download_broker=broker)["document_id"] == "B"


@pytest.mark.parametrize(
    "row",
    [
        {"Para_PhsiName": {"invalid": "sample"}},
        {"Para_PhsiName": "B", "Para_DispName": ["not a label"]},
        {"Para_PhsiName": "B", "Para_DispNameInEnglish": {"name": "hidden"}},
    ],
)
def test_incomplete_match_evidence_cannot_select_the_remaining_row(row):
    service, broker, trace = _service(documents=[DOCUMENT, row])
    with pytest.raises(AppError) as exc:
        service.get_graduation_document_download_link("A", download_broker=broker)
    assert exc.value.code == "unexpected_upstream_schema"
    assert trace[-1] == "GetExportFilePara"
    broker.issue_external_url.assert_not_called()


@pytest.mark.parametrize("status", AMBIGUOUS[:5])
def test_bad_eligibility_stops_before_the_document_list(status):
    service, broker, trace = _service(status=status)
    with pytest.raises(AppError) as exc:
        service.get_graduation_document_download_link("A", download_broker=broker)
    assert exc.value.code == "urp_parse_error"
    assert trace[-1] == "GraduationStatus"
    broker.issue_external_url.assert_not_called()


@pytest.mark.parametrize(
    ("fault", "last"), [("partial-status", "GraduationStatus"), ("partial-list", "GetExportFilePara")]
)
def test_incomplete_eligibility_or_type_list_cannot_authorize_issuance(fault, last):
    service, broker, trace = _service(fault=fault)
    with pytest.raises(AppError) as exc:
        service.get_graduation_document_download_link("A", download_broker=broker)
    assert exc.value.code == "urp_fetch_failed"
    assert trace[-1] == last
    broker.issue_external_url.assert_not_called()


@pytest.mark.parametrize("identity", ["login", "account"])
@pytest.mark.parametrize("switch_at", ["Student", "GraduationStatus", "GetExportFilePara", "A"])
def test_change_of_owner_stops_before_next_sensitive_step(switch_at, identity):
    service, broker, trace = _service(switch_at=switch_at, identity=identity)
    with pytest.raises(AppError) as exc:
        service.get_graduation_document_download_link("A", download_broker=broker)
    assert exc.value.code == "session_changed"
    broker.issue_external_url.assert_not_called()
    assert trace[-1] == switch_at


@pytest.mark.parametrize("switch_at", ["Student", "GraduationStatus", "GetExportFilePara"])
def test_do_not_return_the_previous_owners_graduation_listing(switch_at):
    service, broker, trace = _service(switch_at=switch_at)
    with pytest.raises(AppError) as exc:
        service.get_graduation_documents()
    assert exc.value.code == "session_changed"
    assert trace[-1] == switch_at
    broker.issue_external_url.assert_not_called()


def test_switch_before_a_failed_lookup_does_not_reveal_previous_document_codes():
    service, broker, trace = _service(
        switch_at="GetExportFilePara", documents=[{**DOCUMENT, "Para_PhsiName": "OldCode"}]
    )
    with pytest.raises(AppError) as exc:
        service.get_graduation_document_download_link("Missing", download_broker=broker)
    assert exc.value.code == "session_changed"
    assert "OldCode" not in str(exc.value.to_result())
    assert trace[-1] == "GetExportFilePara"
    broker.issue_external_url.assert_not_called()


def test_logout_during_local_issuance_suppresses_the_result():
    service, broker, _ = _service()

    def logout(**kwargs):
        service.vault.load.return_value = None
        return {"download_url": "never-return-this"}

    broker.issue_external_url.side_effect = logout
    with pytest.raises(AppError) as exc:
        service.get_graduation_document_download_link("A", download_broker=broker)
    assert exc.value.code == "session_changed"
    assert "never-return-this" not in str(exc.value)


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("503", "urp_fetch_failed"),
        ("partial", "urp_fetch_failed"),
        ("timeout", "network_error"),
        ("connect", "network_error"),
        ("invalid-json", "invalid_json"),
        ("wrong-type", "unexpected_upstream_schema"),
        ("redirect", "needs_browser_sso"),
    ],
)
def test_do_not_retry_an_uncertain_issue_request(fault, expected):
    service, broker, trace = _service(fault=fault)
    with pytest.raises(AppError) as exc:
        service.get_graduation_document_download_link("A", download_broker=broker)
    assert exc.value.code == expected
    assert trace.count("A") == 1
    broker.issue_external_url.assert_not_called()
