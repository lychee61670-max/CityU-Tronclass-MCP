"""Regression tests for Issue #13 P2-10 probe SSO, HTTP errors, and course schema handling."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.probe import probe_urp_timetable, run_probe
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

URP_TIMETABLE_URL = "https://urp.cityu.edu.mo/TeachingTimetable"


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc-secret", domain=config.TRONCLASS_HOST),
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp-secret",
                    domain=config.URP_HOST,
                ),
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _make_client(
    *,
    urp_response: Callable[[httpx.Request], httpx.Response] | None = None,
    courses_payload: Any = None,
    courses_payload_set: bool = False,
    requested_hosts: list[str] | None = None,
) -> TronClassHttpClient:
    courses = courses_payload if courses_payload_set else {"courses": [{"id": 42}]}

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if requested_hosts is not None:
            requested_hosts.append(host)
        if host == config.TRONCLASS_HOST:
            if request.url.path == "/user/index":
                return httpx.Response(
                    200,
                    text="<html><script>loadApps(1, 2, 'UID123')</script></html>",
                )
            if request.url.path == "/api/my-courses":
                return httpx.Response(200, json=courses)
            if request.url.path == "/api/my-semesters":
                return httpx.Response(200, json={"semesters": []})
            if request.url.path.endswith("/permissions"):
                return httpx.Response(
                    200,
                    json={
                        "groups": [
                            {
                                "apps": [
                                    {
                                        "name": "課表",
                                        "url": URP_TIMETABLE_URL,
                                    }
                                ]
                            }
                        ]
                    },
                )
            return httpx.Response(404, json={"error": "not found"})
        if host == config.URP_HOST:
            if urp_response is not None:
                return urp_response(request)
            return httpx.Response(
                200,
                text=(
                    "<html><head><title>Teaching Timetable</title></head><body>"
                    "<form action='/TeachingTimetable/Search'>"
                    "<input name='course'><button>Search</button></form>"
                    "<table><tr><th>Course</th></tr><tr><td>Demo</td></tr></table>"
                    "<script>var api = '/TeachingTimetable/GetTimetable.aspx';</script>"
                    "</body></html>"
                ),
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        return httpx.Response(200, text="external host must not be requested")

    return TronClassHttpClient(
        _seed_vault(),
        rpm=60000,
        transport=httpx.MockTransport(handler),
    )


def test_p2_10_probe_maps_microsoft_sso_redirect_to_needs_browser_sso() -> None:
    requested_hosts: list[str] = []

    def urp_response(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={
                "Location": (
                    "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
                    "?client_id=secret-client&state=secret-state"
                )
            },
        )

    client = _make_client(
        urp_response=urp_response,
        requested_hosts=requested_hosts,
    )
    result = probe_urp_timetable(client)

    assert result["status"] == "needs_browser_sso"
    assert result["final_host"] == "login.microsoftonline.com"
    assert result["final_path"] == "/common/oauth2/v2.0/authorize"
    assert result["status_code"] == 302
    assert "secret-client" not in json.dumps(result)
    assert "secret-state" not in json.dumps(result)
    assert "login.microsoftonline.com" not in requested_hosts


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.example.com/steal?token=secret",
        "https://evil.example.com/login",
        "https://login.microsoftonline.com.evil.example/oauth",
    ],
)
def test_p2_10_probe_keeps_disallowed_redirect_hosts_as_errors(location: str) -> None:
    requested_hosts: list[str] = []
    client = _make_client(
        urp_response=lambda _request: httpx.Response(302, headers={"Location": location}),
        requested_hosts=requested_hosts,
    )
    result = probe_urp_timetable(client)

    assert result["status"] == "error"
    assert result["error_code"] == "disallowed_host"
    assert result["status"] != "needs_browser_sso"
    assert all(host in {config.TRONCLASS_HOST, config.URP_HOST} for host in requested_hosts)


def test_p2_10_probe_http_500_is_structured_error_not_ok() -> None:
    client = _make_client(
        urp_response=lambda _request: httpx.Response(500, text="URP exploded"),
    )
    result = probe_urp_timetable(client)

    assert result["status"] == "error"
    assert result["error_code"] == "urp_fetch_failed"
    assert result["status_code"] == 500
    assert result["final_host"] == config.URP_HOST
    assert result["final_path"] == "/TeachingTimetable"


@pytest.mark.parametrize(
    "login_html",
    [
        (
            "<html><head><title>URP 登入</title></head><body>"
            "<form action='/login' method='post'>"
            "<input name='username'><input type='password' name='password'>"
            "<button>登入</button></form></body></html>"
        ),
        "<html><body>請先登入以繼續使用 URP。</body></html>",
    ],
)
def test_p2_10_probe_detects_login_html_on_urp_200(login_html: str) -> None:
    client = _make_client(
        urp_response=lambda _request: httpx.Response(
            200,
            text=login_html,
            headers={"Content-Type": "text/html; charset=utf-8"},
        ),
    )
    result = probe_urp_timetable(client)

    assert result["status"] == "needs_browser_sso"
    assert result["status_code"] == 200
    assert result["final_host"] == config.URP_HOST


def test_p2_10_probe_js_redirect_to_microsoft_sso_is_classified_as_sso() -> None:
    requested_hosts: list[str] = []
    client = _make_client(
        urp_response=lambda _request: httpx.Response(
            200,
            text=(
                "<html><head><title>Redirecting</title></head><body>"
                "<script>window.location.href = "
                "'https://login.microsoftonline.com/common/oauth2/authorize';</script>"
                "</body></html>"
            ),
            headers={"Content-Type": "text/html"},
        ),
        requested_hosts=requested_hosts,
    )
    result = probe_urp_timetable(client)

    assert result["status"] == "needs_browser_sso"
    assert result["final_host"] == "login.microsoftonline.com"
    assert "login.microsoftonline.com" not in requested_hosts


def test_p2_10_probe_normal_timetable_page_is_still_ok() -> None:
    client = _make_client()
    result = probe_urp_timetable(client)

    assert result["status"] == "ok"
    assert result["status_code"] == 200
    assert result["final_host"] == config.URP_HOST
    assert result["table_count"] == 1
    assert "/TeachingTimetable/GetTimetable.aspx" in result["script_endpoints"]


def test_p2_10_get_raw_allow_identity_redirect_only_maps_known_sso_host() -> None:
    requested_hosts: list[str] = []

    def urp_response(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sso":
            return httpx.Response(
                302,
                headers={"Location": "https://login.microsoftonline.com/common/oauth2/authorize"},
            )
        return httpx.Response(
            302,
            headers={"Location": "https://evil.example.com/steal"},
        )

    client = _make_client(urp_response=urp_response, requested_hosts=requested_hosts)

    with pytest.raises(AppError) as sso_error:
        client.get_raw(
            f"https://{config.URP_HOST}/sso",
            allow_identity_redirect=True,
        )
    assert sso_error.value.code == "needs_browser_sso"
    assert sso_error.value.details["final_host"] == "login.microsoftonline.com"

    with pytest.raises(AppError) as disallowed_error:
        client.get_raw(
            f"https://{config.URP_HOST}/external",
            allow_identity_redirect=True,
        )
    assert disallowed_error.value.code == "disallowed_host"

    # Default behavior for ordinary callers is preserved: login redirects are auth failures.
    def normal_urp_response(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "https://login.microsoftonline.com/common/oauth2/authorize"},
        )

    normal_client = _make_client(
        urp_response=normal_urp_response,
        requested_hosts=requested_hosts,
    )
    with pytest.raises(AppError) as auth_error:
        normal_client.get_raw(f"https://{config.URP_HOST}/sso")
    assert auth_error.value.code == "not_authenticated"
    assert "login.microsoftonline.com" not in requested_hosts
    assert "evil.example.com" not in requested_hosts


@pytest.mark.parametrize(
    "courses_payload",
    [
        {"courses": {"0": {"id": 42}}},
        {"courses": None},
        {},
        {"courses": "not-a-list"},
        {"courses": [None]},
    ],
)
def test_p2_10_run_probe_non_list_courses_returns_structured_error(
    courses_payload: dict[str, Any],
) -> None:
    client = _make_client(courses_payload=courses_payload, courses_payload_set=True)
    report = run_probe(client)

    assert report["sample_course_endpoints"] == []
    error = report["sample_course_endpoints_error"]
    assert error["path"] == "/api/my-courses"
    assert error["status"] == "error"
    assert error["error_code"] == "unexpected_upstream_schema"
    assert error["message"]
    serialized = json.dumps(report, ensure_ascii=False)
    assert "KeyError" not in serialized


def test_p2_10_run_probe_valid_courses_has_no_course_schema_error() -> None:
    client = _make_client(courses_payload={"courses": [{"id": 42}]}, courses_payload_set=True)
    report = run_probe(client)

    assert any(item["path"] == "/api/courses/{course_id}" for item in report["sample_course_endpoints"])
    assert "sample_course_endpoints_error" not in report
