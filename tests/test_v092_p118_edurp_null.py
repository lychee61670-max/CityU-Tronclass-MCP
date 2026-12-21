"""Regression tests for v0.9.2 audit P1-18 Edurp permission null handling."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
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


class _PermissionsTc:
    def __init__(self, data: Any, keyword_urls: dict[str, str] | None = None) -> None:
        self.data = data
        self.keyword_urls = keyword_urls or {}

    def _fetch_raw_permissions(self) -> tuple[Any, str]:
        return self.data, "mock://permissions"

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.keyword_urls:
                return self.keyword_urls[keyword]
        return None


def _client(data: Any, keyword_urls: dict[str, str] | None = None) -> UrpServicesClient:
    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        tronclass=_PermissionsTc(data, keyword_urls),  # type: ignore[arg-type]
    )


def test_p118_null_application_groups_and_non_list_groups_are_safe(
    isolated_env: Any,
) -> None:
    grad_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=GRAD_TOK"
    eval_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=EVAL_TOK"
    data = {
        "application_groups": None,
        "groups": [
            {
                "applications": None,
                "apps": [{"traditional_name": "教學評價", "url": eval_url}],
            },
            {
                "applications": "not-a-list",
                "apps": [{"traditional_name": "畢業文件下載", "href": grad_url}],
            },
        ],
    }

    assert _client(data)._iter_edurp_campus_app_urls() == [grad_url, eval_url]


@pytest.mark.parametrize(
    "data",
    [
        None,
        "not-a-dict",
        123,
        {"application_groups": None},
        {"application_groups": "not-a-list", "groups": 42},
        {"application_groups": {"nested": "object"}, "groups": {"also": "not-a-list"}},
        {"application_groups": [None, "not-a-group", 7]},
        {"application_groups": [{"applications": None, "apps": None}]},
        {"application_groups": [{"applications": 7, "apps": "not-a-list"}]},
    ],
)
def test_p118_malformed_permission_shapes_return_empty(
    isolated_env: Any,
    data: Any,
) -> None:
    assert _client(data)._iter_edurp_campus_app_urls() == []


def test_p118_scalar_only_primary_lists_fall_back_to_valid_sibling_lists(
    isolated_env: Any,
) -> None:
    grad_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=GRAD_TOK"
    data = {
        "application_groups": [None, "not-a-group", 7],
        "groups": [
            {
                "applications": [None, "not-an-app", 9],
                "apps": [{"traditional_name": "畢業文件下載", "url": grad_url}],
            }
        ],
    }

    assert _client(data)._iter_edurp_campus_app_urls() == [grad_url]


def test_p118_non_string_urls_are_ignored_while_valid_href_is_preserved(
    isolated_env: Any,
) -> None:
    grad_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=GRAD_TOK"
    data = {
        "application_groups": [
            {
                "applications": [
                    {
                        "traditional_name": "畢業文件下載",
                        "url": ["not-a-string"],
                        "href": grad_url,
                    },
                    {"traditional_name": "教學評價", "url": {"not": "a-string"}},
                    {"traditional_name": "教學評價", "href": 123},
                    "not-an-app",
                ]
            }
        ]
    }

    assert _client(data)._iter_edurp_campus_app_urls() == [grad_url]


class _Broker:
    def issue_external_url(self, **_kwargs: Any) -> dict[str, Any]:
        return {"url": "http://127.0.0.1/download/token", "single_use": True}


def test_p118_graduation_tools_survive_malformed_groups(
    isolated_env: Any,
) -> None:
    grad_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=GRAD_TOK"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(request.content.decode("utf-8"))["other"] == "GRAD_TOK"
            return httpx.Response(200, json={"Role": "Student"})
        if request.url.path.endswith("/GraduationStatus"):
            return httpx.Response(200, json="graduated")
        if request.url.path.endswith("/GetExportFilePara"):
            return httpx.Response(
                200,
                json=[
                    {
                        "Para_PhsiName": "GradCert",
                        "Para_DispName": "畢業證書",
                        "Para_DispNameInEnglish": "Graduation Certificate",
                    }
                ],
            )
        if request.url.path.endswith("/Download/GradCert"):
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/graduation/GradCert.pdf",
            )
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_PermissionsTc(
            {"application_groups": [None, "bad"], "groups": "not-a-list"},
            {"畢業文件下載": grad_url},
        ),  # type: ignore[arg-type]
    )

    documents = client.get_graduation_documents()
    assert documents["ok"] is True
    assert documents["documents"][0]["document_id"] == "GradCert"

    link = client.get_graduation_document_download_link("GradCert", download_broker=_Broker())
    assert link["ok"] is True
    assert link["document_id"] == "GradCert"


def test_p118_teaching_evaluations_survive_malformed_groups(
    isolated_env: Any,
) -> None:
    eval_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=EVAL_TOK"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(request.content.decode("utf-8"))["other"] == "EVAL_TOK"
            return httpx.Response(200, json={"Role": "Student"})
        if request.url.path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(
                200,
                json=[{"id": 9, "name": "教學評價", "path": "survey"}],
            )
        if request.url.path == "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/9":
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/survey?other=STOK",
            )
        if request.url.path == "/survey-management-api/api/users/verify":
            return httpx.Response(200, json={"access_token": "AT"})
        if request.url.path == "/survey-management-api/api/users/me":
            return httpx.Response(200, json={"id": "U1"})
        if request.url.path == "/survey-management-api/api/seme/type/me":
            return httpx.Response(200, json="10")
        if request.url.path == "/survey-service-api/api/v1/plans/me/canWrite":
            return httpx.Response(200, json=[])
        if request.url.path == "/survey-service-api/api/v1/plans/me":
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_PermissionsTc(
            {
                "application_groups": [
                    {"applications": 123, "apps": "not-a-list"},
                ],
                "groups": {"also": "not-a-list"},
            },
            {"教學評價": eval_url},
        ),  # type: ignore[arg-type]
    )

    evaluations = client.get_teaching_evaluations()
    assert evaluations["ok"] is True
    assert evaluations["pending_count"] == 0
