"""Regression tests for v0.9.4.5 URP ICAN/NINJA portal session bootstrap."""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import is_logout_redirect_url
from cityu_tronclass_mcp.urp_base import (
    _is_ican_bootstrap_redirect_url,
    _is_urp_portal_url,
)
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie

MACAU_TZ = ZoneInfo("Asia/Macau")

SERVICE_URL = (
    f"https://{config.URP_HOST}/soffice/IdentityLogin.aspx"
    "?goto=https%3A%2F%2Furp.cityu.edu.mo%2Furp%2Fican%2Fworkflow&parm=TEST_STATE"
)
APP_URL = (
    f"https://{config.IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login"
    f"?service={quote(SERVICE_URL, safe='')}"
)
HANDOFF_URL = f"https://{config.URP_HOST}/urp/ican/workflow?other=handoff-test"

LOGIN_PAGE_HTML = """
<html><body>
  <form action="/urp/login" method="post">
    <input name="username" />
    <input type="password" name="password" />
  </form>
</body></html>
"""

WORKFLOW_TEMPLATES_HTML = """
<html><body><table>
  <tr><th>名稱</th><th>操作</th><th>描述</th></tr>
  <tr>
    <td><span class="form-template-name">學生活動空間租借</span></td>
    <td><a href="/urp/ican/workflow/new?templateId=3859">發起申請</a></td>
    <td>租用學生活動空間</td>
  </tr>
</table></body></html>
"""

WORKFLOW_FORM_HTML = """
<html><body>
  <input type="hidden" name="form-json" value='{"fields":[
    {"id":"purpose","name":"用途","type":"text","constraints":[{"type":"not_null"}]}
  ]}' />
</body></html>
"""

MY_APPLICATIONS_HTML = """
<html><body><table>
  <thead><tr>
    <th>標題</th><th>表單名稱</th><th>遞交人</th>
    <th>所屬部門</th><th>狀態</th><th>提交時間</th>
  </tr></thead>
  <tbody><tr>
    <td><a href="/urp/ican/workflow/9001/history-task">9001 - Test User/S00000000 - 圖書館（氹仔校區）研討室借用申請</a></td>
    <td>圖書館（氹仔校區）研討室借用申請</td>
    <td>Test User</td><td>圖書館</td><td>審批中</td><td>2026-12-20 10:00</td>
  </tr></tbody>
</table></body></html>
"""


def _ninja_cookie_headers() -> list[tuple[str, str]]:
    return [
        ("set-cookie", "NINJA_SESSION=NINJA_TEST; Path=/; HttpOnly"),
        ("set-cookie", "NINJA_LANG=zh-TW; Path=/"),
    ]


def _login_page() -> httpx.Response:
    return httpx.Response(200, text=LOGIN_PAGE_HTML)


def _app_center_payload(
    *,
    name: str = "服務申請",
    url: str | None = APP_URL,
) -> dict[str, Any]:
    app: dict[str, Any] = {"traditional_name": name}
    if url is not None:
        app["url"] = url
    return {"groups": [{"name": "URP", "applications": [app]}]}


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="old-urp-session",
                    domain=config.URP_HOST,
                ),
                StoredCookie(
                    name="ASPXAUTH",
                    value="old-urp-auth",
                    domain=config.URP_HOST,
                ),
                StoredCookie(
                    name="session",
                    value="test-tronclass-session",
                    domain=config.TRONCLASS_HOST,
                ),
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _client(vault: SessionVault, handler: Any) -> UrpServicesClient:
    return UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )


def _vault_cookie_names(vault: SessionVault) -> set[str]:
    record = vault.load()
    assert record is not None
    return {cookie.name for cookie in record.cookies}


class PortalMock:
    def __init__(
        self,
        *,
        workflow_html: str = WORKFLOW_TEMPLATES_HTML,
        form_html: str = WORKFLOW_FORM_HTML,
        my_html: str = MY_APPLICATIONS_HTML,
        login_location: str = ":///urp/login?url=/urp/ican/workflow",
        handoff_target: str = HANDOFF_URL,
        identity_response: httpx.Response | None = None,
        app_center_payload: dict[str, Any] | None = None,
        retry_always_login: bool = False,
        direct_login_page: bool = False,
        retry_redirect_location: str | None = None,
        retry_response: httpx.Response | None = None,
    ) -> None:
        self.workflow_html = workflow_html
        self.form_html = form_html
        self.my_html = my_html
        self.login_location = login_location
        self.handoff_target = handoff_target
        self.identity_response = identity_response
        self.app_center_payload = (
            app_center_payload
            if app_center_payload is not None
            else _app_center_payload()
        )
        self.retry_always_login = retry_always_login
        self.direct_login_page = direct_login_page
        self.retry_redirect_location = retry_redirect_location
        self.retry_response = retry_response
        self.requests: list[httpx.Request] = []
        self.permission_calls = 0
        self.identity_calls = 0
        self.handoff_calls = 0
        self.login_calls = 0
        self.login_redirects = 0
        self.login_page_responses = 0
        self.ican_calls = 0

    def _is_handoff_request(self, request: httpx.Request) -> bool:
        target = urlparse(self.handoff_target)
        if request.url.path != target.path:
            return False
        return request.url.query.decode() == target.query

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = (request.url.host or "").lower()
        path = request.url.path

        if host == config.TRONCLASS_HOST:
            if path == "/user/index":
                return httpx.Response(
                    200,
                    text="<html><script>loadApps(1, 2, 'UID_TEST')</script></html>",
                )
            if path.endswith("/permissions"):
                self.permission_calls += 1
                return httpx.Response(200, json=self.app_center_payload)
            return httpx.Response(404)
        if host == config.IDENTITY_HOST:
            return _login_page()
        if host != config.URP_HOST:
            return httpx.Response(404)

        if path == "/soffice/IdentityLogin.aspx":
            self.identity_calls += 1
            if self.identity_response is not None:
                return self.identity_response
            return httpx.Response(
                200,
                text=(
                    "<html><script>window.location.href = "
                    f"'{self.handoff_target}';</script></html>"
                ),
            )
        if path == "/urp/login":
            self.login_calls += 1
            return _login_page()
        if self._is_handoff_request(request):
            self.handoff_calls += 1
            if path == "/urp/ican/workflow/new":
                body = self.form_html
            elif path == "/urp/ican/workflow/my":
                body = self.my_html
            else:
                body = self.workflow_html
            return httpx.Response(200, text=body, headers=_ninja_cookie_headers())
        if path in (
            "/urp/ican/workflow",
            "/urp/ican/workflow/new",
            "/urp/ican/workflow/my",
        ):
            self.ican_calls += 1
            has_ninja = "NINJA_SESSION=NINJA_TEST" in request.headers.get("cookie", "")
            if self.direct_login_page and not has_ninja:
                self.login_page_responses += 1
                return _login_page()
            if not has_ninja or self.retry_always_login:
                self.login_redirects += 1
                return httpx.Response(
                    303,
                    headers={"Location": self.login_location},
                )
            if self.retry_response is not None:
                return self.retry_response
            if self.retry_redirect_location is not None:
                return httpx.Response(
                    303,
                    headers={"Location": self.retry_redirect_location},
                )
            if path == "/urp/ican/workflow/new":
                return httpx.Response(200, text=self.form_html)
            if path == "/urp/ican/workflow/my":
                return httpx.Response(200, text=self.my_html)
            return httpx.Response(200, text=self.workflow_html)
        return httpx.Response(404)


def test_list_templates_bootstraps_ican_portal_and_persists_ninja_cookies(
    isolated_env: Path,
) -> None:
    portal = PortalMock()
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    result = client.list_service_application_templates()

    assert result["ok"] is True
    assert result["count"] == 1
    assert result["templates"][0]["template_id"] == "3859"
    assert result["templates"][0]["name"] == "學生活動空間租借"
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert portal.login_redirects == 1
    assert portal.ican_calls == 2
    assert _vault_cookie_names(vault) >= {"NINJA_SESSION", "NINJA_LANG"}
    retry_requests = [
        request
        for request in portal.requests
        if request.url.host == config.URP_HOST
        and request.url.path == "/urp/ican/workflow"
        and not request.url.query
    ]
    assert len(retry_requests) == 2
    assert "NINJA_SESSION=NINJA_TEST" in retry_requests[-1].headers.get("cookie", "")


@pytest.mark.parametrize(
    "login_location",
    [
        "/urp/login?url=/urp/ican/workflow",
        "https://urp.cityu.edu.mo/urp/login?url=/urp/ican/workflow",
        "///urp/login?url=/urp/ican/workflow",
        ":///urp/login?url=/urp/ican/workflow",
    ],
)
def test_urp_login_redirect_variants_trigger_bootstrap(
    isolated_env: Path,
    login_location: str,
) -> None:
    portal = PortalMock(login_location=login_location)
    vault = _seed_vault()

    result = _client(vault, portal.handler).list_service_application_templates()

    assert result["ok"] is True
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert _vault_cookie_names(vault) >= {"NINJA_SESSION", "NINJA_LANG"}


def test_login_page_response_triggers_bootstrap_once(isolated_env: Path) -> None:
    portal = PortalMock(direct_login_page=True)
    vault = _seed_vault()

    result = _client(vault, portal.handler).list_service_application_templates()

    assert result["ok"] is True
    assert portal.login_page_responses == 1
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert _vault_cookie_names(vault) >= {"NINJA_SESSION", "NINJA_LANG"}


def test_list_my_applications_bootstraps_ican_portal(isolated_env: Path) -> None:
    portal = PortalMock()
    vault = _seed_vault()

    result = _client(vault, portal.handler).list_my_service_applications()

    assert result["ok"] is True
    assert result["count"] == 1
    assert result["applications"][0]["application_no"] == "9001"
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert _vault_cookie_names(vault) >= {"NINJA_SESSION", "NINJA_LANG"}


def test_get_service_template_bootstraps_and_reuses_ninja_session(
    isolated_env: Path,
) -> None:
    portal = PortalMock()
    vault = _seed_vault()

    result = _client(vault, portal.handler).get_service_application_template(3859)

    assert result["ok"] is True
    assert result["field_count"] == 1
    assert result["fields"][0]["name"] == "用途"
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert _vault_cookie_names(vault) >= {"NINJA_SESSION", "NINJA_LANG"}


def test_room_booking_snapshot_bootstraps_ican_portal(isolated_env: Path) -> None:
    portal = PortalMock()
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with client._session_client() as raw_client:
        snapshot = client._fetch_application_snapshot(raw_client, campus_key="taipa")

    assert snapshot == {"/urp/ican/workflow/9001/history-task": "9001"}
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert _vault_cookie_names(vault) >= {"NINJA_SESSION", "NINJA_LANG"}


def _room_test_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "v0945_room_test_helper",
        Path(__file__).with_name("test_urp_rooms.py"),
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_room_booking_preview_bootstraps_workflow_list_and_form(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=MACAU_TZ)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)
    room_module = _room_test_module()
    room_mock = room_module.RoomMockServer()
    original = room_mock.handler
    portal = PortalMock(workflow_html=room_module.WORKFLOW_LIST_HTML)

    def handler(request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").lower()
        path = request.url.path
        if host == config.TRONCLASS_HOST or path == "/soffice/IdentityLogin.aspx":
            return portal.handler(request)
        if host == config.URP_HOST and path.startswith("/urp/ican/"):
            portal.requests.append(request)
            if request.url.params.get("other"):
                portal.handoff_calls += 1
                return httpx.Response(
                    200,
                    text=portal.workflow_html,
                    headers=_ninja_cookie_headers(),
                )
            has_ninja = "NINJA_SESSION=NINJA_TEST" in request.headers.get("cookie", "")
            if not has_ninja:
                portal.login_redirects += 1
                return httpx.Response(
                    303,
                    headers={"Location": "/urp/login?url=/urp/ican/workflow"},
                )
            portal.ican_calls += 1
            return original(request)
        return original(request)

    vault = _seed_vault()
    client = _client(vault, handler)

    result = client.book_seminar_room(
        "taipa",
        "2026-12-18",
        "10:00",
        "11:00",
        "HLG101",
        submit=False,
    )

    assert result["ok"] is True
    assert result["status"] == "preview"
    assert result["submitted"] is False
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert portal.ican_calls == 2
    assert room_mock.post_paths.count("/urp/ican/workflow/new") == 0
    assert _vault_cookie_names(vault) >= {"NINJA_SESSION", "NINJA_LANG"}


def test_bootstrap_interactive_sso_raises_needs_browser_sso(
    isolated_env: Path,
) -> None:
    portal = PortalMock(
        identity_response=httpx.Response(
            302,
            headers={
                "Location": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
            },
        )
    )
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 0
    assert all("login.microsoftonline.com" not in str(req.url) for req in portal.requests)
    assert "NINJA_SESSION" not in _vault_cookie_names(vault)


def test_bootstrap_identity_login_form_raises_needs_browser_sso(
    isolated_env: Path,
) -> None:
    portal = PortalMock(identity_response=httpx.Response(200, text=LOGIN_PAGE_HTML))
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 0
    assert "NINJA_SESSION" not in _vault_cookie_names(vault)


@pytest.mark.parametrize(
    "payload",
    [
        {"groups": [{"applications": [{"traditional_name": "其他入口", "url": APP_URL}]}]},
        {"groups": [{"applications": [{"traditional_name": "服務申請", "url": ""}]}]},
    ],
)
def test_missing_service_app_or_launch_url_fails_with_hint(
    isolated_env: Path,
    payload: dict[str, Any],
) -> None:
    portal = PortalMock(app_center_payload=payload)
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "urp_app_not_found"
    assert "login-browser" in err.value.hint
    assert "應用中心" in err.value.hint
    assert portal.permission_calls == 1
    assert portal.identity_calls == 0
    assert portal.handoff_calls == 0


def test_bootstrap_retry_still_login_does_not_loop(isolated_env: Path) -> None:
    portal = PortalMock(retry_always_login=True)
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert portal.login_redirects == 2
    assert portal.ican_calls == 2


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/steal?other=bad",
        f"https://{config.IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login",
        f"https://{config.URP_HOST}/urp/login?url=%2Furp%2Fican%2Fworkflow",
        f"https://{config.URP_HOST}/urp/logout",
        f"https://{config.URP_HOST}/urp/%6cogout",
        f"https://{config.URP_HOST}/urp/%6cog_out?next=/",
        f"https://{config.URP_HOST}/urp/%73ignout",
        f"https://{config.URP_HOST}/urp/%73ign_out",
    ],
)
def test_identity_login_js_redirect_rejects_unsafe_targets(
    isolated_env: Path,
    target: str,
) -> None:
    portal = PortalMock(handoff_target=target)
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 0
    assert portal.login_calls == 0
    assert all("evil.example" not in str(req.url) for req in portal.requests)
    assert all(req.url.host != config.IDENTITY_HOST for req in portal.requests)
    assert all(req.url.path != "/urp/logout" for req in portal.requests)


@pytest.mark.parametrize(
    "location",
    [
        "/urp/logout",
        f"https://{config.URP_HOST}/urp/logout?next=/",
        "/urp/%6cogout",
        f"https://{config.URP_HOST}/urp/%6cog_out?next=/",
        "/urp/%73ignout",
        f"https://{config.URP_HOST}/urp/%73ign_out",
        "https://evil.example/next",
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        f"https://{config.TRONCLASS_HOST}/unexpected-handoff",
    ],
)
def test_bootstrap_http_redirect_rejects_logout_and_external_hosts(
    isolated_env: Path,
    location: str,
) -> None:
    portal = PortalMock(
        identity_response=httpx.Response(302, headers={"Location": location})
    )
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 0
    assert all(req.url.path != "/urp/logout" for req in portal.requests)
    assert all("evil.example" not in str(req.url) for req in portal.requests)
    assert all("login.microsoftonline.com" not in str(req.url) for req in portal.requests)
    assert all(req.url.path != "/unexpected-handoff" for req in portal.requests)


@pytest.mark.parametrize(
    "path",
    [
        "/urp/%6cogout",
        "/urp/%6cog_out",
        "/urp/%73ignout",
        "/urp/%73ign_out",
        "/urp/%256cogout",
        "/urp/log_out",
        "/urp/sign_out",
        "/urp/logoff",
        "/urp/signoff",
    ],
)
def test_percent_encoded_logout_paths_are_rejected_before_request(path: str) -> None:
    url = f"https://{config.URP_HOST}{path}"

    assert is_logout_redirect_url(url) is True
    assert _is_ican_bootstrap_redirect_url(url) is False
    assert _is_urp_portal_url(url) is False


@pytest.mark.parametrize(
    "location",
    [
        "/urp/%6cogout",
        "/urp/%6cog_out?next=/",
        f"https://{config.URP_HOST}/urp/%73ignout",
        f"https://{config.URP_HOST}/urp/%73ign_out",
        "/urp/%256cogout",
    ],
)
def test_ican_retry_http_redirect_rejects_encoded_logout_before_request(
    isolated_env: Path,
    location: str,
) -> None:
    portal = PortalMock(retry_redirect_location=location)
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert portal.login_redirects == 1
    assert not any(
        is_logout_redirect_url(str(req.url)) for req in portal.requests
    )
    assert not any(
        "logout" in str(req.url).lower() or "log_out" in str(req.url).lower()
        for req in portal.requests
    )


@pytest.mark.parametrize(
    "js_target",
    [
        f"https://{config.URP_HOST}/urp/%6cogout",
        f"https://{config.URP_HOST}/urp/%6cog_out?next=/",
        f"https://{config.URP_HOST}/urp/%73ignout",
        f"https://{config.URP_HOST}/urp/%73ign_out",
        f"https://{config.URP_HOST}/urp/%256cogout",
    ],
)
def test_ican_retry_js_redirect_rejects_encoded_logout_before_request(
    isolated_env: Path,
    js_target: str,
) -> None:
    portal = PortalMock(
        retry_response=httpx.Response(
            200,
            text=(
                "<html><script>window.location.href = "
                f"'{js_target}';</script></html>"
            ),
        )
    )
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert not any(
        is_logout_redirect_url(str(req.url)) for req in portal.requests
    )
    assert not any(
        "logout" in str(req.url).lower() or "log_out" in str(req.url).lower()
        for req in portal.requests
    )


@pytest.mark.parametrize(
    "location",
    [
        f"https://{config.TRONCLASS_HOST}/unexpected",
        "https://evil.example/next",
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
    ],
)
def test_ican_retry_redirect_rejects_non_urp_hosts_before_request(
    isolated_env: Path,
    location: str,
) -> None:
    portal = PortalMock(retry_redirect_location=location)
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.permission_calls == 1
    assert portal.identity_calls == 1
    assert portal.handoff_calls == 1
    assert not any(
        req.url.path == "/unexpected"
        or "evil.example" in str(req.url)
        or "login.microsoftonline.com" in str(req.url)
        for req in portal.requests
    )


@pytest.mark.parametrize(
    "service_url",
    [
        "https://evil.example/soffice/IdentityLogin.aspx",
        f"https://{config.URP_HOST}/urp/ican/workflow?other=bad",
        f"https://user:pass@{config.URP_HOST}/soffice/IdentityLogin.aspx",
        f"https://{config.URP_HOST}:8443/soffice/IdentityLogin.aspx",
        f"http://{config.URP_HOST}/soffice/IdentityLogin.aspx",
        f"https://{config.URP_HOST}/soffice/identitylogin.aspx",
    ],
)
def test_malicious_app_center_service_url_is_rejected_without_request(
    isolated_env: Path,
    service_url: str,
) -> None:
    app_url = (
        f"https://{config.IDENTITY_HOST}/auth/realms/cityu/protocol/cas/login"
        f"?service={quote(service_url, safe='')}"
    )
    portal = PortalMock(app_center_payload=_app_center_payload(url=app_url))
    vault = _seed_vault()
    client = _client(vault, portal.handler)

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert portal.permission_calls == 1
    assert portal.identity_calls == 0
    assert portal.handoff_calls == 0
    assert all(req.url.path != "/soffice/IdentityLogin.aspx" for req in portal.requests)
    assert all("evil.example" not in str(req.url) for req in portal.requests)
    assert all(req.url.port != 8443 for req in portal.requests)


def test_direct_200_workflow_pages_do_not_bootstrap_without_ninja_cookie(
    isolated_env: Path,
) -> None:
    calls = 0

    class ForbiddenTronClass:
        def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
            nonlocal calls
            calls += 1
            raise AssertionError(f"unexpected bootstrap lookup: {keywords}")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow":
            return httpx.Response(200, text=WORKFLOW_TEMPLATES_HTML)
        if request.url.path == "/urp/ican/workflow/new":
            return httpx.Response(200, text=WORKFLOW_FORM_HTML)
        if request.url.path == "/urp/ican/workflow/my":
            return httpx.Response(200, text=MY_APPLICATIONS_HTML)
        return httpx.Response(404)

    vault = _seed_vault()
    client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=ForbiddenTronClass(),  # type: ignore[arg-type]
    )

    templates = client.list_service_application_templates()
    form = client.get_service_application_template(3859)
    mine = client.list_my_service_applications()

    assert templates["ok"] is True
    assert form["ok"] is True
    assert mine["ok"] is True
    assert calls == 0
    assert "NINJA_SESSION" not in _vault_cookie_names(vault)


@pytest.mark.parametrize(
    ("status_code", "body", "expected_code", "message_part"),
    [
        (404, "not found", "urp_fetch_failed", ""),
        (200, "<html><body><h1>系統維護中</h1></body></html>", "urp_parse_error", "無法確認可用表單"),
        (
            200,
            '{"error":"maintenance"}',
            "urp_parse_error",
            "無法確認可用表單",
        ),
    ],
)
def test_get_service_template_validation_is_unchanged_without_bootstrap(
    isolated_env: Path,
    status_code: int,
    body: str,
    expected_code: str,
    message_part: str,
) -> None:
    calls = 0

    class ForbiddenTronClass:
        def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
            nonlocal calls
            calls += 1
            raise AssertionError(f"unexpected bootstrap lookup: {keywords}")

    def handler(_request: httpx.Request) -> httpx.Response:
        content_type = "application/json" if body.startswith("{") else "text/html"
        return httpx.Response(
            status_code,
            text=body,
            headers={"Content-Type": content_type},
        )

    vault = _seed_vault()
    client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=ForbiddenTronClass(),  # type: ignore[arg-type]
    )

    with pytest.raises(AppError) as err:
        client.get_service_application_template(3859)

    assert err.value.code == expected_code
    if message_part:
        assert message_part in err.value.message
    assert calls == 0


@pytest.mark.parametrize(
    "mode",
    ["status_401", "status_403", "microsoft_sso", "cas_login"],
)
def test_non_urp_login_failures_do_not_trigger_bootstrap(
    isolated_env: Path,
    mode: str,
) -> None:
    calls = 0

    class ForbiddenTronClass:
        def find_campus_app_url(self, keywords: tuple[str, ...]) -> str | None:
            nonlocal calls
            calls += 1
            raise AssertionError(f"unexpected bootstrap lookup: {keywords}")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == config.IDENTITY_HOST:
            return _login_page()
        if mode == "status_401":
            return httpx.Response(401, text="unauthorized")
        if mode == "status_403":
            return httpx.Response(403, text="forbidden")
        if mode == "microsoft_sso":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
                },
            )
        if mode == "cas_login":
            return httpx.Response(
                302,
                headers={
                    "Location": (
                        f"https://{config.IDENTITY_HOST}/auth/realms/cityu/"
                        "protocol/cas/login?service=urp"
                    )
                },
            )
        return httpx.Response(404)

    vault = _seed_vault()
    client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        tronclass=ForbiddenTronClass(),  # type: ignore[arg-type]
    )

    with pytest.raises(AppError) as err:
        client.list_service_application_templates()

    assert err.value.code == "needs_browser_sso"
    assert "login-browser" in err.value.hint
    assert calls == 0
