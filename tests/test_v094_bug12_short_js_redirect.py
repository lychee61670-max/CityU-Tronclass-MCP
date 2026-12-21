"""Regression tests for Issue #14 BUG-12 short-page JS redirect guards."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_base import UrpBaseClient, looks_like_login_html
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


def _client(handler: httpx.MockTransport) -> UrpBaseClient:
    return UrpBaseClient(_seed_vault(), rpm=6000, transport=handler)


@pytest.mark.parametrize(
    ("text", "content_type"),
    [
        (
            json.dumps(
                {
                    "html": (
                        "<script>window.location.href="
                        "'/Account/Login';</script>"
                    )
                }
            ),
            "application/json",
        ),
        (
            json.dumps(
                "<script>window.location.href = "
                "'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login';"
                "</script>"
            ),
            "text/plain",
        ),
    ],
)
def test_bug12_short_json_response_skips_js_redirect_following(
    isolated_env: Any,
    text: str,
    content_type: str,
) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        return httpx.Response(200, text=text, headers={"Content-Type": content_type})

    client = _client(httpx.MockTransport(handler))
    with client._session_client() as http:
        response = client._follow_urp_url(http, f"https://{config.URP_HOST}/api/data")

    assert response.status_code == 200
    assert response.text == text
    assert requested == ["/api/data"]


@pytest.mark.parametrize("ajax_status", [401, 403])
def test_bug12_short_html_ajax_error_handler_is_not_followed(
    isolated_env: Any,
    ajax_status: int,
) -> None:
    requested: list[str] = []
    html = (
        "<html><head><title>URP Services</title><script>"
        "function handleAjaxError(xhr) {"
        f"  if (xhr.status === {ajax_status}) {{"
        "    window.location.href = '/Account/Login';"
        "  }"
        "}"
        "</script></head><body><h1>My Applications</h1></body></html>"
    )
    assert len(html) < 2000

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/Account/Login":
            return httpx.Response(200, text="<html>login</html>")
        return httpx.Response(200, text=html)

    client = _client(httpx.MockTransport(handler))
    with client._session_client() as http:
        response = client._follow_urp_url(http, f"https://{config.URP_HOST}/ican/workflow/my")

    assert response.status_code == 200
    assert "My Applications" in response.text
    assert requested == ["/ican/workflow/my"]
    assert looks_like_login_html(html, f"https://{config.URP_HOST}/ican/workflow/my") is False


def test_bug12_short_html_logout_onclick_is_not_followed(isolated_env: Any) -> None:
    requested: list[str] = []
    logout_url = (
        "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/logout"
    )
    html = (
        "<html><body><h1>Portal</h1>"
        f"<button onclick=\"window.location.href='{logout_url}'\">Sign out</button>"
        "</body></html>"
    )
    assert len(html) < 2000

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text=html)

    client = _client(httpx.MockTransport(handler))
    with client._session_client() as http:
        response = client._follow_urp_url(http, f"https://{config.URP_HOST}/portal")

    assert response.status_code == 200
    assert "Portal" in response.text
    assert requested == [f"https://{config.URP_HOST}/portal"]


def test_bug12_short_html_script_logout_url_is_not_followed(isolated_env: Any) -> None:
    requested: list[str] = []
    html = (
        "<html><script>window.location.href = "
        "'https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/logout';"
        "</script><body>Still here</body></html>"
    )
    assert len(html) < 2000

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text=html)

    client = _client(httpx.MockTransport(handler))
    with client._session_client() as http:
        response = client._follow_urp_url(http, f"https://{config.URP_HOST}/portal")

    assert response.status_code == 200
    assert requested == [f"https://{config.URP_HOST}/portal"]


def test_bug12_short_html_inline_on_attribute_login_redirect_is_ignored(
    isolated_env: Any,
) -> None:
    requested: list[str] = []
    html = (
        "<html><body><h1>Portal</h1>"
        "<div onclick=\"window.location.href='/Account/Login'\">Open</div>"
        "<button onclick='window.location.href = \"/Account/Login\"'>Go</button>"
        "</body></html>"
    )
    assert len(html) < 2000

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, text=html)

    client = _client(httpx.MockTransport(handler))
    with client._session_client() as http:
        response = client._follow_urp_url(http, f"https://{config.URP_HOST}/portal")

    assert response.status_code == 200
    assert requested == [f"https://{config.URP_HOST}/portal"]
    assert looks_like_login_html(html, f"https://{config.URP_HOST}/portal") is False


def test_bug12_finditer_skips_guarded_matches_and_follows_real_redirect(
    isolated_env: Any,
) -> None:
    requested: list[str] = []
    start_html = (
        "<html><head><script>"
        "function handleAjaxError(xhr) {"
        "  if (xhr.status === 401) { window.location.href = '/Account/Login'; }"
        "}"
        "</script></head><body>"
        "<button onclick=\"window.location.href='/ignored'\">Ignored</button>"
        "<script>window.location.href = '  /home  ';</script>"
        "</body></html>"
    )
    assert len(start_html) < 2000

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/start":
            return httpx.Response(200, text=start_html)
        if request.url.path == "/home":
            return httpx.Response(200, text="<html>home</html>")
        return httpx.Response(404, text="unexpected")

    client = _client(httpx.MockTransport(handler))
    with client._session_client() as http:
        response = client._follow_urp_url(http, f"https://{config.URP_HOST}/start")

    assert response.status_code == 200
    assert response.url.path == "/home"
    assert requested == ["/start", "/home"]


def test_bug12_js_redirect_loop_still_respects_max_hops(isolated_env: Any) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        next_hop = f"/hop{len(requested)}"
        return httpx.Response(
            200,
            text=f"<html><script>window.location.href = '{next_hop}';</script></html>",
        )

    client = _client(httpx.MockTransport(handler))
    with client._session_client() as http, pytest.raises(AppError) as err:
        client._follow_urp_url(http, f"https://{config.URP_HOST}/start", max_hops=2)

    assert err.value.code == "too_many_redirects"
    assert requested == ["/start", "/hop1"]
