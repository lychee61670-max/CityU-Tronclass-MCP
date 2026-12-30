"""Regression tests for Issue #14 BUG-06 Edurp error envelopes and null payloads."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_academic import parse_graduation_status
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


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


class _KeywordTc:
    def __init__(self, urls: dict[str, str]) -> None:
        self.urls = urls

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.urls:
                return self.urls[keyword]
        return None


GRAD_URL = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=GRAD_TOK"
EVAL_URL = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=EVAL_TOK"


@pytest.mark.parametrize(
    ("payload", "expected_status", "expected_eligible"),
    [
        ("graduated", "graduated", True),
        ("notGraduated", "notGraduated", False),
        (" outOfThreshold ", "outOfThreshold", False),
        ('"graduated"', "graduated", True),
        ({"status": "graduated"}, "graduated", True),
        ({"Status": "notGraduated"}, "notGraduated", False),
        ({"code": 200, "status": "graduated"}, "graduated", True),
        ({"success": True, "status": "notGraduated"}, "notGraduated", False),
        ({"error": None, "status": "outOfThreshold"}, "outOfThreshold", False),
    ],
)
def test_bug06_parse_graduation_status_accepts_valid_payloads(
    payload: Any,
    expected_status: str,
    expected_eligible: bool,
) -> None:
    parsed = parse_graduation_status(payload)

    assert parsed["status"] == expected_status
    assert parsed["eligible"] is expected_eligible


@pytest.mark.parametrize(
    "payload",
    [
        None,
        "",
        "   ",
        '"null"',
        "null",
        [],
        ["graduated"],
        123,
        True,
        False,
        1.5,
        {},
        {"status": None},
        {"status": ""},
        {"status": "   "},
        {"status": 200},
        {"status": 500},
        {"status": ["graduated"]},
        {"status": "error"},
        {"status": "failed"},
        {"success": False},
        {"success": "0", "status": "graduated"},
        {"ok": False, "status": "graduated"},
        {"status": 500, "title": "Internal Server Error"},
        {
            "type": "https://tools.ietf.org/html/rfc7231#section-6.6.1",
            "title": "Internal Server Error",
            "status": 500,
        },
        {"type": "about:blank", "title": "Bad Request", "status": 400},
        {"code": 500, "message": "Internal Error"},
        {"code": "500", "message": "Internal Error"},
        {"StatusCode": 500},
        {"error": "session expired"},
        {"errors": ["session expired"]},
        {"errorMessage": "failed"},
        {"errorCode": "E42"},
        {"ProblemDetails": {"title": "Server error", "status": 500}},
    ],
)
def test_bug06_parse_graduation_status_rejects_invalid_and_error_envelopes(
    payload: Any,
) -> None:
    with pytest.raises(AppError) as err:
        parse_graduation_status(payload)

    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "status_payload",
    [
        None,
        {"status": 500, "title": "Internal Server Error"},
        {"success": False},
        {"code": 500, "message": "Internal Error"},
        {"type": "about:blank", "title": "Bad Request", "status": 400},
    ],
)
def test_bug06_graduation_tools_raise_parse_error_instead_of_ineligible(
    isolated_env: Any,
    status_payload: Any,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            return httpx.Response(200, json={"Role": "Student"})
        if request.url.path.endswith("/GraduationStatus"):
            if status_payload is None:
                return httpx.Response(
                    200,
                    content=b"null",
                    headers={"Content-Type": "application/json"},
                )
            return httpx.Response(200, json=status_payload)
        if request.url.path.endswith("/GetExportFilePara"):
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"畢業文件下載": GRAD_URL}),  # type: ignore[arg-type]
    )

    with pytest.raises(AppError) as documents_err:
        client.get_graduation_documents()
    assert documents_err.value.code == "urp_parse_error"

    with pytest.raises(AppError) as link_err:
        client.get_graduation_document_download_link("GradCert")
    assert link_err.value.code == "urp_parse_error"


def _evaluation_client(seme_payload: Any) -> UrpServicesClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(request.content.decode("utf-8"))["other"] == "EVAL_TOK"
            return httpx.Response(200, json={"Role": "Student"})
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(
                200,
                json=[{"id": 9, "name": "教學評價", "path": "survey"}],
            )
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/9":
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/survey?other=STOK",
            )
        if path == "/survey-management-api/api/users/verify":
            return httpx.Response(200, json={"access_token": "AT"})
        if path == "/survey-management-api/api/users/me":
            return httpx.Response(200, json={"id": "U1"})
        if path == "/survey-management-api/api/seme/type/me":
            return httpx.Response(200, json=seme_payload)
        if path == "/survey-service-api/api/v1/plans/me/canWrite":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "PLAN1",
                        "name": "課程評價",
                        "academicYear": 2026,
                        "planStatus": "InProgress",
                    }
                ],
            )
        if path == "/survey-management-api/api/system-setting":
            assert request.url.params["keys"] == "Survey.IsShowExpiredSurvey"
            return httpx.Response(200, json={"surveyIsShowExpiredSurvey": "true"})
        if path == "/survey-service-api/api/v1/plans/me":
            pytest.fail("Unexpected general survey-history request")
        if path == "/survey-service-api/api/v1/plans/me/expired":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "DONE1",
                        "name": "已完成評價",
                        "academicYear": 2025,
                        "planStatus": "Completed",
                    }
                ],
            )
        return httpx.Response(404)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"教學評價": EVAL_URL}),  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("seme_payload", "expected_type"),
    [
        ("10", "10"),
        (" 20 ", "20"),
        (10, "10"),
        (0, "0"),
    ],
)
def test_bug06_seme_type_accepts_non_empty_string_or_non_bool_int(
    isolated_env: Any,
    seme_payload: Any,
    expected_type: str,
) -> None:
    result = _evaluation_client(seme_payload).get_teaching_evaluations()

    assert result["semester_type"] == expected_type
    assert result["semester_type_available"] is True
    assert result["available"] is False
    assert result["pending_available"] is True
    assert result["pending_count"] == 1
    assert result["expired_available"] is True
    assert result["expired_count"] == 1
    assert result["completed_count"] == 0


@pytest.mark.parametrize(
    "seme_payload",
    [
        None,
        "",
        "   ",
        True,
        False,
        10.5,
        [],
        ["10"],
        {},
        {"code": 500, "message": "Internal Error"},
        {"status": 500, "title": "Internal Server Error"},
    ],
)
def test_bug06_seme_type_rejects_non_string_or_bool_payload_without_losing_pending(
    isolated_env: Any,
    seme_payload: Any,
) -> None:
    result = _evaluation_client(seme_payload).get_teaching_evaluations()

    assert result["ok"] is True
    assert result["semester_type"] == ""
    assert result["semester_type_available"] is False
    assert result["available"] is False
    assert result["pending_count"] == 1
    assert result["expired_available"] is True
    assert result["history_available"] is False


@pytest.mark.parametrize(
    "login_payload",
    [
        {"code": 500, "message": "Internal Error"},
        {"success": False, "message": "invalid token"},
        {"ok": "false"},
        {"error": "session expired"},
        {"errorCode": "E42"},
        {"StatusCode": 500},
        {
            "type": "https://tools.ietf.org/html/rfc7231#section-6.6.1",
            "title": "Internal Server Error",
            "status": 500,
        },
        {"ProblemDetails": {"title": "Server error", "status": 500}},
    ],
)
def test_bug06_bootstrap_rejects_login_json_error_envelopes(
    isolated_env: Any,
    login_payload: Any,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            return httpx.Response(200, json=login_payload)
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"畢業文件下載": GRAD_URL}),  # type: ignore[arg-type]
    )

    with client._session_client() as http, pytest.raises(AppError) as err:
        client._bootstrap_edurp(http)

    assert err.value.code == "urp_parse_error"


@pytest.mark.parametrize(
    "login_response",
    [
        httpx.Response(200, json={"Role": "Student"}),
        httpx.Response(200, json={"Role": "Student", "error": None}),
        httpx.Response(200, json={"code": 200, "Role": "Student"}),
        httpx.Response(200, content=b"OK", headers={"Content-Type": "text/plain"}),
    ],
)
def test_bug06_bootstrap_accepts_valid_login_responses(
    isolated_env: Any,
    login_response: httpx.Response,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            return login_response
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"畢業文件下載": GRAD_URL}),  # type: ignore[arg-type]
    )

    with client._session_client() as http:
        client._bootstrap_edurp(http)
