"""Offline tests for additional TronClass endpoints and URP SSO expiry handling."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_base import UrpBaseClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault() -> SessionVault:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-token", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    return vault


def test_tronclass_extra_endpoints_and_pii_redaction(isolated_env: Path) -> None:
    vault = _seed_vault()

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/courses/51860":
            return httpx.Response(200, json={"id": 51860, "name": "演算法", "course_code": "CS202"})
        if p == "/api/courses/51860/instructors":
            return httpx.Response(
                200,
                json={"instructors": [{"id": 10, "name": "Prof. Chan", "mobile_phone": "13800001111"}]},
            )
        if p == "/api/courses/51860/topic-categories":
            return httpx.Response(200, json={"topic_categories": [{"id": 1, "title": "課程問答"}]})
        if p == "/api/courses/51860/classroom-list":
            return httpx.Response(200, json={"classrooms": [{"id": 9, "room": "G402"}]})
        if p == "/api/radar/rollcalls":
            return httpx.Response(200, json={"rollcalls": [{"rollcall_id": 77, "course_id": 51860}]})
        if p == "/api/courses/999/instructors":
            return httpx.Response(200, json={"instructors": "not-a-list"})
        return httpx.Response(404)

    tc = TronClassClient(TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(handler)))

    assert tc.get_course(51860)["course"]["name"] == "演算法"
    inst = tc.list_course_instructors(51860)
    assert inst["instructors"][0]["mobile_phone"] == "<redacted>"
    assert tc.list_course_discussions(51860)["topic_categories"][0]["title"] == "課程問答"
    assert tc.list_course_classrooms(51860)["classrooms"][0]["room"] == "G402"
    assert tc.list_active_rollcalls()["rollcalls"][0]["rollcall_id"] == 77

    with pytest.raises(AppError) as bad_schema:
        tc.list_course_instructors(999)
    assert bad_schema.value.code == "unexpected_upstream_schema"


def test_urp_base_raises_needs_browser_sso_on_microsoft_redirect(isolated_env: Path) -> None:
    vault = _seed_vault()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "urp.cityu.edu.mo":
            return httpx.Response(
                302,
                headers={"Location": "https://login.microsoftonline.com/common/oauth2/authorize"},
            )
        return httpx.Response(200, text="should never fetch external ms login")

    urp = UrpBaseClient(vault, rpm=600, transport=httpx.MockTransport(handler))
    with urp._session_client() as client, pytest.raises(AppError) as sso_exc:
        urp._follow_urp_url(client, "https://urp.cityu.edu.mo/soffice/IdentityLogin.aspx")
    assert sso_exc.value.code == "needs_browser_sso"


def test_urp_base_uses_saved_cas_cookie_before_declaring_sso_expired(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="KEYCLOAK_SESSION",
                    value="kc-valid",
                    domain="tcidentity.cityu.edu.mo",
                    path="/auth/",
                ),
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp-valid",
                    domain="urp.cityu.edu.mo",
                ),
            ],
            auth_method="browser_sso",
        )
    )
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.host == "tcidentity.cityu.edu.mo":
            assert "KEYCLOAK_SESSION=kc-valid" in request.headers.get("cookie", "")
            return httpx.Response(
                302,
                headers={"Location": "https://urp.cityu.edu.mo/soffice/IdentityLogin.aspx?ticket=ST-1"},
            )
        if request.url.host == "urp.cityu.edu.mo":
            assert "ASP.NET_SessionId=urp-valid" in request.headers.get("cookie", "")
            return httpx.Response(200, text="<html>URP timetable ready</html>")
        return httpx.Response(404)

    urp = UrpBaseClient(vault, rpm=600, transport=httpx.MockTransport(handler))
    with urp._session_client() as client:
        response = urp._follow_urp_url(
            client,
            "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login?service=urp",
        )
    assert response.status_code == 200
    assert len(requested) == 2


def test_urp_base_raises_when_cas_returns_login_page_instead_of_redirect(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="KEYCLOAK_SESSION",
                    value="expired",
                    domain="tcidentity.cityu.edu.mo",
                    path="/auth/",
                )
            ],
            auth_method="browser_sso",
        )
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>Please sign in</html>")

    urp = UrpBaseClient(vault, rpm=600, transport=httpx.MockTransport(handler))
    with urp._session_client() as client, pytest.raises(AppError) as sso_exc:
        urp._follow_urp_url(
            client,
            "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login?service=urp",
        )
    assert sso_exc.value.code == "needs_browser_sso"
