"""Regression tests for Issue #13 P2-23 Edurp evaluation, bootstrap, matching, and close safety."""

from __future__ import annotations

import json
import threading
from typing import Any

import httpx
import pytest

import cityu_tronclass_mcp.urp_edurp as urp_edurp_module
from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.http_client import CircuitBreaker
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
    def __init__(self, urls: dict[str, str] | None = None) -> None:
        self.urls = urls or {}

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.urls:
                return self.urls[keyword]
        return None


class _RawPermissionsTc:
    def __init__(self, raw_groups: list[dict[str, Any]]) -> None:
        self.raw_groups = raw_groups

    def _fetch_raw_permissions(self) -> tuple[list[dict[str, Any]], str]:
        return self.raw_groups, "mock://permissions"

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        return None


def _evaluation_client(
    *,
    seme_status: int,
    expired_status: int,
    breaker: CircuitBreaker,
) -> UrpServicesClient:
    eval_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=BOOT_TOK"

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(200, text="<html>ok</html>")
        if path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(request.content.decode("utf-8"))["other"] == "BOOT_TOK"
            return httpx.Response(200, json={"Role": "Student"})
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(
                200,
                json=[{"id": 9, "name": "教學評價", "path": "survey"}],
            )
        if path == "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/9":
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/survey?other=EVAL_TOK",
            )
        if path == "/survey-management-api/api/users/verify":
            assert request.url.params.get("other") == "EVAL_TOK"
            return httpx.Response(200, json={"access_token": "ACCESS_TOKEN"})
        if path == "/survey-management-api/api/users/me":
            assert request.headers.get("authorization") == "Bearer ACCESS_TOKEN"
            return httpx.Response(200, json={"id": "USER_ID"})
        if path == "/survey-management-api/api/seme/type/me":
            if seme_status == 200:
                return httpx.Response(200, json="10")
            return httpx.Response(seme_status, json={"error": "forbidden"})
        if path == "/survey-service-api/api/v1/plans/me/canWrite":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "PLAN1",
                        "name": "課程評價",
                        "academicYear": 2026,
                        "planStatus": "InProgress",
                        "targets": {"targetId": "T1", "name": "金融學"},
                    }
                ],
            )
        if path == "/survey-management-api/api/system-setting":
            assert request.url.params["keys"] == "Survey.IsShowExpiredSurvey"
            return httpx.Response(200, json={"surveyIsShowExpiredSurvey": "true"})
        if path == "/survey-service-api/api/v1/plans/me":
            pytest.fail("Unexpected general survey-history request")
        if path == "/survey-service-api/api/v1/plans/me/expired":
            if expired_status == 200:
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
            return httpx.Response(expired_status, json={"error": "forbidden"})
        return httpx.Response(404)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=_KeywordTc({"教學評價": eval_url}),  # type: ignore[arg-type]
        circuit_breaker=breaker,
    )


def test_p2_23_optional_semester_type_403_keeps_pending_and_skips_breaker(
    isolated_env: Any,
) -> None:
    breaker = CircuitBreaker(name="p2-23-seme", threshold=1)
    client = _evaluation_client(seme_status=403, expired_status=200, breaker=breaker)

    result = client.get_teaching_evaluations()

    assert result["ok"] is True
    assert result["pending_count"] == 1
    assert result["pending"][0]["plan_id"] == "PLAN1"
    assert result["semester_type"] == ""
    assert result["semester_type_available"] is False
    assert result["expired_available"] is True
    assert result["expired_count"] == 1
    assert result["history_available"] is False
    assert result["completed_count"] == 0
    assert result["available"] is False
    snapshot = breaker.snapshot()
    assert snapshot["state"] == "closed"
    assert snapshot["consecutive_failures"] == 0


def test_p2_23_optional_expired_403_keeps_pending_and_skips_breaker(
    isolated_env: Any,
) -> None:
    breaker = CircuitBreaker(name="p2-23-expired", threshold=1)
    client = _evaluation_client(seme_status=200, expired_status=403, breaker=breaker)

    result = client.get_teaching_evaluations()

    assert result["ok"] is True
    assert result["pending_count"] == 1
    assert result["pending"][0]["plan_id"] == "PLAN1"
    assert result["semester_type"] == "10"
    assert result["semester_type_available"] is True
    assert result["history_available"] is False
    assert result["completed_count"] == 0
    assert result["completed"] == []
    assert result["expired_available"] is False
    assert result["expired_issue"] == "http_403"
    assert result["available"] is False
    snapshot = breaker.snapshot()
    assert snapshot["state"] == "closed"
    assert snapshot["consecutive_failures"] == 0


@pytest.mark.parametrize("use_raw_permissions", [True, False])
def test_p2_23_bootstrap_prefers_redirected_candidate_url_other(
    isolated_env: Any,
    use_raw_permissions: bool,
) -> None:
    old_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=OLD_TOK"
    fresh_url = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=FRESH_TOK"
    requested: list[str] = []
    login_others: list[str] = []
    login_referers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            if request.url.params.get("other") == "OLD_TOK":
                return httpx.Response(302, headers={"Location": fresh_url})
            return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            login_others.append(json.loads(request.content.decode("utf-8"))["other"])
            login_referers.append(request.headers.get("referer", ""))
            return httpx.Response(200, json={"Role": "Student"})
        return httpx.Response(404)

    if use_raw_permissions:
        tc: Any = _RawPermissionsTc(
            [{"applications": [{"traditional_name": "畢業文件下載", "url": old_url}]}]
        )
    else:
        tc = _KeywordTc({"畢業文件下載": old_url})
    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=tc,
    )

    with client._session_client() as http:
        client._bootstrap_edurp(http)

    assert login_others == ["FRESH_TOK"]
    assert login_referers == [fresh_url]
    assert requested[:2] == [old_url, fresh_url]


def test_p2_23_resolve_app_url_prefers_exact_path_even_after_fuzzy_match(
    isolated_env: Any,
) -> None:
    requested_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_paths.append(request.url.path)
        if request.url.path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(
                200,
                json=[
                    {"id": 1, "name": "教學評價舊入口", "path": "survey-old"},
                    {"id": 2, "name": "其他入口", "path": "/survey/"},
                ],
            )
        if request.url.path.endswith("/GetUrl/1"):
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/survey-old?other=WRONG",
            )
        if request.url.path.endswith("/GetUrl/2"):
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/survey?other=RIGHT",
            )
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )

    with client._session_client() as http:
        resolved = client._resolve_edurp_app_url(
            http,
            name_contains="教學評價",
            path_equals="/Survey/",
        )

    assert resolved == f"https://{config.URP_HOST}/survey?other=RIGHT"
    assert "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/2" in requested_paths
    assert "/Edurp.Web/api/acade/SystemApplicationCenter/GetUrl/1" not in requested_paths

    def fuzzy_only_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/Edurp.Web/api/acade/SystemApplicationCenter":
            return httpx.Response(
                200,
                json=[
                    {"id": 1, "name": "教學評價舊入口", "path": "survey-old"},
                    {"id": 2, "name": "其他入口", "path": "survey"},
                ],
            )
        if request.url.path.endswith("/GetUrl/1"):
            return httpx.Response(
                200,
                json=f"https://{config.URP_HOST}/survey-old?other=FUZZY",
            )
        return httpx.Response(404)

    fuzzy_client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(fuzzy_only_handler),
    )
    with fuzzy_client._session_client() as http:
        fuzzy_resolved = fuzzy_client._resolve_edurp_app_url(
            http,
            name_contains="教學評價",
            path_equals="missing",
        )
    assert fuzzy_resolved == f"https://{config.URP_HOST}/survey-old?other=FUZZY"


def test_p2_23_close_waits_for_inflight_default_broker_creation_and_closes_it(
    isolated_env: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[Any] = []
    started = threading.Event()
    release = threading.Event()

    class SlowBroker:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            started.set()
            if not release.wait(5.0):
                raise RuntimeError("timed out waiting for test release")
            self.closed = False
            created.append(self)

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(urp_edurp_module, "DownloadLinkBroker", SlowBroker, raising=False)
    client = UrpServicesClient(_seed_vault(), rpm=6000)
    getter_errors: list[BaseException] = []

    def get_broker() -> None:
        try:
            client._get_default_download_broker()
        except BaseException as exc:  # pragma: no cover - assertion below reports it
            getter_errors.append(exc)

    getter = threading.Thread(target=get_broker)
    closer = threading.Thread(target=client.close)
    try:
        getter.start()
        assert started.wait(5.0)
        closer.start()
        closer.join(timeout=0.1)
        assert closer.is_alive()
    finally:
        release.set()
        getter.join(timeout=2.0)
        closer.join(timeout=2.0)

    assert not getter.is_alive()
    assert not closer.is_alive()
    assert getter_errors == []
    assert len(created) == 1
    assert created[0].closed is True
    assert client._default_download_broker is None
