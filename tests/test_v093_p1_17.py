"""Regression tests for Issue #13 P1-17 URP redirect/error mapping and Edurp dedupe."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_base import UrpBaseClient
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


@pytest.mark.parametrize("status_code", [401, 403])
def test_p1_17_follow_urp_url_maps_auth_failures_to_needs_browser_sso(
    isolated_env: Any,
    status_code: int,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text="auth required")

    client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._follow_urp_url(http, f"https://{config.URP_HOST}/soffice/IdentityLogin.aspx")
    assert err.value.code == "needs_browser_sso"


def test_p1_17_follow_urp_url_does_not_follow_js_redirect_on_500_page(
    isolated_env: Any,
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/broken":
            return httpx.Response(
                500,
                text="<html><script>window.location.href='/home';</script></html>",
            )
        return httpx.Response(200, text="<html>home</html>")

    client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._follow_urp_url(http, f"https://{config.URP_HOST}/broken")
    assert err.value.code == "urp_fetch_failed"
    assert requested == ["/broken"]


def test_p1_17_follow_urp_url_304_without_location_reports_fetch_failed(
    isolated_env: Any,
) -> None:
    client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(304, headers={})
        ),
    )
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._follow_urp_url(http, f"https://{config.URP_HOST}/cached-page")
    assert err.value.code == "urp_fetch_failed"


def test_p1_17_follow_urp_url_distinguishes_login_js_redirect_and_normal_js_redirect(
    isolated_env: Any,
) -> None:
    login_requests: list[str] = []

    def login_handler(request: httpx.Request) -> httpx.Response:
        login_requests.append(str(request.url))
        if request.url.host == config.URP_HOST:
            return httpx.Response(
                200,
                text=(
                    "<html><script>window.location.href = "
                    "'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
                    "</script></html>"
                ),
            )
        return httpx.Response(200, text="<html><body>Please sign in</body></html>")

    login_client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(login_handler),
    )
    with login_client._session_client() as http, pytest.raises(AppError) as err:
        login_client._follow_urp_url(http, f"https://{config.URP_HOST}/expired")
    assert err.value.code == "needs_browser_sso"
    assert login_requests == [
        f"https://{config.URP_HOST}/expired",
        (
            "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/"
            "cas/login"
        ),
    ]

    cas_requests: list[str] = []

    def cas_handler(request: httpx.Request) -> httpx.Response:
        cas_requests.append(str(request.url))
        if request.url.path == "/expired":
            return httpx.Response(
                200,
                text=(
                    "<html><script>window.location.href = "
                    "'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/"
                    "cas/login?service=https%3A%2F%2Furp.cityu.edu.mo%2Fok';"
                    "</script></html>"
                ),
            )
        if request.url.host == config.IDENTITY_HOST:
            return httpx.Response(
                302,
                headers={"Location": f"https://{config.URP_HOST}/ok?ticket=ST-1"},
            )
        if request.url.path == "/ok":
            return httpx.Response(200, text="<html>ok</html>")
        return httpx.Response(404)

    cas_client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(cas_handler),
    )
    with cas_client._session_client() as http:
        cas_response = cas_client._follow_urp_url(http, f"https://{config.URP_HOST}/expired")
    assert cas_response.status_code == 200
    assert urlparse(str(cas_response.url)).path == "/ok"
    assert len(cas_requests) == 3

    normal_requests: list[str] = []

    def normal_handler(request: httpx.Request) -> httpx.Response:
        normal_requests.append(request.url.path)
        if request.url.path == "/start":
            return httpx.Response(
                200,
                text="<html><script>window.location.href='/home';</script></html>",
            )
        return httpx.Response(200, text="<html>home</html>")

    normal_client = UrpBaseClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(normal_handler),
    )
    with normal_client._session_client() as http:
        response = normal_client._follow_urp_url(http, f"https://{config.URP_HOST}/start")
    assert response.status_code == 200
    assert str(response.url).endswith("/home")
    assert normal_requests == ["/start", "/home"]


class _EdurpAppTc:
    def __init__(
        self,
        raw_groups: list[dict[str, Any]],
        keyword_urls: dict[str, str],
    ) -> None:
        self.raw_groups = raw_groups
        self.keyword_urls = keyword_urls

    def _fetch_raw_permissions(self) -> tuple[list[dict[str, Any]], str]:
        return self.raw_groups, "mock://permissions"

    def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
        for keyword in keywords:
            if keyword in self.keyword_urls:
                return self.keyword_urls[keyword]
        return None


def test_p1_17_bootstrap_edurp_does_not_repeat_403_and_keeps_breaker_closed(
    isolated_env: Any,
) -> None:
    first = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=TOK1"
    second = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=TOK2"
    tc = _EdurpAppTc(
        raw_groups=[
            {
                "applications": [
                    {"traditional_name": "畢業文件下載", "url": first},
                    {"traditional_name": "教學評價", "url": second},
                ]
            }
        ],
        keyword_urls={
            "畢業文件下載": first,
            "教學評價": second,
            "選課": first,
        },
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            return httpx.Response(403, text="forbidden")
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=tc,  # type: ignore[arg-type]
    )
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._bootstrap_edurp(http)

    assert err.value.code == "needs_browser_sso"
    assert requested == [first]
    snapshot = client.circuit_breaker.snapshot()
    assert snapshot["state"] == "closed"
    assert snapshot["consecutive_failures"] == 1


def test_p1_17_bootstrap_edurp_dedupes_candidates_across_both_rounds(
    isolated_env: Any,
) -> None:
    first = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=TOK1"
    second = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=TOK2"
    third = f"https://{config.URP_HOST}/Edurp.web/outerLoginForStudent?other=TOK3"
    tc = _EdurpAppTc(
        raw_groups=[
            {
                "applications": [
                    {"traditional_name": "畢業文件下載", "url": first},
                    {"traditional_name": "教學評價", "url": second},
                ]
            }
        ],
        keyword_urls={
            "畢業文件下載": first,
            "教學評價": second,
            "選課": third,
        },
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == "/Edurp.web/outerLoginForStudent":
            token = request.url.params.get("other")
            if token in {"TOK1", "TOK2"}:
                return httpx.Response(500, text="broken candidate")
            if token == "TOK3":
                return httpx.Response(200, text="<html>ok</html>")
        if request.url.path == "/Edurp.Web/api/acade/login/Student":
            assert json.loads(request.content.decode("utf-8"))["other"] == "TOK3"
            return httpx.Response(200, json={"Role": "Student"})
        return httpx.Response(404)

    client = UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=tc,  # type: ignore[arg-type]
    )
    with client._session_client() as http:
        client._bootstrap_edurp(http)

    candidate_requests = [
        url for url in requested if urlparse(url).path == "/Edurp.web/outerLoginForStudent"
    ]
    assert candidate_requests == [first, second, third]
    assert len([url for url in requested if url.endswith("/Student")]) == 1
