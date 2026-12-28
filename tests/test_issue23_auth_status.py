"""Session observations are offline, scoped to one login and one subsystem."""

import asyncio
import json

import httpx
import pytest

from cityu_tronclass_mcp.config import PRIMO_HOST, TRONCLASS_HOST, URP_HOST
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.setup_web import _render_page
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _login(vault, lineage="first", account="one"):
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            tronclass_lineage_id=lineage,
            account_key=account,
            cookies=[
                StoredCookie(name="session", value="session-a", domain=TRONCLASS_HOST),
                StoredCookie(name="ASP.NET_SessionId", value="session-b", domain=URP_HOST),
                StoredCookie(name="JSESSIONID", value="session-c", domain=PRIMO_HOST),
            ],
        )
    )


def test_language_only_is_not_a_session():
    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[
                StoredCookie(name="Language", value="zh", domain=URP_HOST),
                StoredCookie(name="lang", value="en", domain=TRONCLASS_HOST),
            ],
        )
    )
    status = vault.status()
    assert not status["urp_session"] and not status["logged_in"]
    assert status["cookie_count"] == 2
    assert status["urp_state"] == "missing"


@pytest.mark.parametrize("failure", [401, 302])
def test_capabilities_tracks_rejection_and_recovery_without_network_or_vault_writes(failure):
    vault = SessionVault()
    _login(vault)
    requests = []

    def respond(request):
        requests.append(request.url.path)
        if len(requests) == 1:
            return httpx.Response(failure, headers={"Location": "/user/login"})
        return httpx.Response(200, json={"semesters": []})

    client = TronClassHttpClient(vault, transport=httpx.MockTransport(respond))
    srv = build_server(vault=vault, http_client=client, allow_local_download_server=False)

    def call(name):
        return json.loads(asyncio.run(srv.call_tool(name, {})).content[0].text)

    initial = call("get_capabilities")["auth"]
    assert requests == []
    assert call("list_semesters")["error"]["code"] == "not_authenticated"
    caps = call("get_capabilities")
    auth = caps["auth"]
    assert not auth["logged_in"] and not auth["tronclass_session"]
    assert auth["urp_session"] and auth["library_session"]
    assert initial["tronclass_state"] == "unverified"
    assert auth["tronclass_state"] == "invalid"
    assert "login-browser" in caps["tronclass_note"]
    assert "TronClass：已失效" in _render_page(status=auth, csrf_token="test")
    assert "TronClass：未驗證" in _render_page(status=initial, csrf_token="test")
    assert SessionVault(vault.paths).status()["tronclass_state"] == "unverified"
    assert call("list_semesters")["ok"]
    recovered = call("get_capabilities")["auth"]
    assert recovered["logged_in"] and recovered["tronclass_state"] == "verified"
    assert requests == ["/api/my-semesters"] * 2


@pytest.mark.parametrize("account", ["one", "two"])
def test_delayed_401_cannot_invalidate_relogin(account):
    vault = SessionVault()
    _login(vault)

    def respond(request):
        _login(vault, lineage="new", account=account)
        return httpx.Response(401)

    client = TronClassHttpClient(vault, transport=httpx.MockTransport(respond))
    with pytest.raises(AppError):
        client.get_raw("/user/index")
    assert vault.status()["tronclass_state"] == "unverified"
    assert vault.status()["logged_in"]


def test_permission_denial_and_network_failure_do_not_invalidate():
    vault = SessionVault()
    _login(vault)

    def respond(request):
        if request.url.path == "/api/my-semesters":
            return httpx.Response(200, json={"semesters": []})
        if request.url.path == "/restricted":
            return httpx.Response(403)
        raise httpx.ReadTimeout("offline")

    client = TronClassHttpClient(vault, transport=httpx.MockTransport(respond))
    for path, code in [("/restricted", "forbidden"), ("/offline", "network_error")]:
        with pytest.raises(AppError) as exc:
            client.get_raw(path)
        assert exc.value.code == code
        assert vault.status()["logged_in"]
        assert vault.status()["tronclass_state"] == "verified"


@pytest.mark.parametrize(("code", "state"), [(401, "invalid"), (302, "invalid"), (403, "unverified")])
def test_urp_login_failure_does_not_affect_other_subsystems(code, state):
    vault = SessionVault()
    _login(vault)
    transport = httpx.MockTransport(
        lambda req: httpx.Response(code, headers={"Location": "https://login.microsoftonline.com/login"})
    )
    urp = UrpServicesClient(vault, transport=transport)
    with pytest.raises(AppError) as exc, urp._session_client() as client:
        urp._follow_urp_url(client, f"https://{URP_HOST}/SirSchedule/Student/Index/")
    assert exc.value.code == "needs_browser_sso"
    status = vault.status()
    assert status["logged_in"] and status["library_session"]
    assert status["urp_session"] is (code == 403)
    assert status["urp_state"] == state
    if code != 403:
        assert "login-browser" in status["urp_warning"]
        _login(vault, lineage="new")
        assert vault.status()["urp_state"] == "unverified"


def test_urp_login_page_then_successful_handoff():
    vault = SessionVault()
    _login(vault)

    def respond(req):
        if req.url.path == "/expired":
            return httpx.Response(200, text='<form><input type="password"></form>')
        if req.url.path == "/start":
            return httpx.Response(302, headers={"location": "/protected"})
        return httpx.Response(200, text="<html>Schedule</html>")

    urp = UrpServicesClient(vault, transport=httpx.MockTransport(respond))
    with pytest.raises(AppError) as exc, urp._session_client() as client:
        urp._follow_urp_url(client, f"https://{URP_HOST}/expired")
    assert exc.value.code == "needs_browser_sso"
    assert vault.status()["urp_state"] == "invalid"
    with urp._session_client() as client:
        urp._follow_urp_url(client, f"https://{URP_HOST}/start")
    assert vault.status()["urp_state"] == "verified"


def test_403_with_rejected_semester_probe_marks_only_tronclass_invalid():
    vault = SessionVault()
    _login(vault)

    def respond(req):
        return httpx.Response(401 if req.url.path == "/api/my-semesters" else 403)

    tc = TronClassHttpClient(vault, transport=httpx.MockTransport(respond))
    with pytest.raises(AppError) as exc:
        tc.get_raw("/restricted")
    assert exc.value.code == "not_authenticated"
    assert vault.status()["tronclass_state"] == "invalid"
    assert vault.status()["urp_state"] == "unverified"


def test_expired_cookie_cannot_be_masked_by_language_preference():
    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[
                StoredCookie(name="Language", value="zh", domain=URP_HOST),
                StoredCookie(name="soffice", value="old", domain=URP_HOST, expires=1),
            ],
        )
    )
    status = vault.status()
    assert status["urp_state"] == "expired"
    assert not status["urp_session"]


@pytest.mark.parametrize(
    "payload,invalid",
    [
        ({"error": "not_authenticated"}, True),
        ({"authenticated": False}, True),
        ({"code": 401}, True),
        ({"statusCode": "401"}, True),
        ({"success": False}, False),
        ({"error": "forbidden"}, False),
    ],
)
def test_semester_error_envelope_cannot_verify_session(payload, invalid):
    vault = SessionVault()
    _login(vault)
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={**payload, "semesters": []}))
    client = TronClassHttpClient(vault, transport=transport)
    server = build_server(vault=vault, http_client=client, allow_local_download_server=False)
    result = asyncio.run(server.call_tool("list_semesters", {}))
    assert result.is_error
    assert vault.status()["tronclass_state"] == ("invalid" if invalid else "unverified")


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(401),
        httpx.Response(302, headers={"location": "/login"}),
        httpx.Response(200, text='<form><input type="password"></form>'),
    ],
)
def test_announcement_rejection_is_recorded_before_leaving_session(response):
    vault = SessionVault()
    _login(vault)
    urp = UrpServicesClient(vault, transport=httpx.MockTransport(lambda req: response))
    with pytest.raises(AppError) as exc:
        urp.get_course_selection_announcement()
    assert exc.value.code == "needs_browser_sso"
    assert vault.status()["urp_state"] == "invalid"
    assert vault.status()["tronclass_state"] == "unverified"


@pytest.mark.parametrize("tutoring", [True, False])
@pytest.mark.parametrize(
    "previously_valid,error,expected",
    [(False, "invalid session", "invalid"), (True, "invalid session", "invalid"), (True, "forbidden", "verified")],
)
def test_urp_error_envelope_respects_login_evidence(tutoring, previously_valid, error, expected):
    from unittest.mock import Mock

    from test_urp_services import SAMPLE_SIR_HTML

    vault = SessionVault()
    _login(vault)
    vault.record_session_check(vault.load(), URP_HOST, valid=previously_valid)

    def respond(req):
        if req.url.path == "/bootstrap":
            return httpx.Response(200, text=SAMPLE_SIR_HTML)
        return httpx.Response(200, json={"Errors": [error], "Sirs": []})

    tc = Mock()
    tc.find_campus_app_url.return_value = f"https://{URP_HOST}/bootstrap"
    urp = UrpServicesClient(vault, transport=httpx.MockTransport(respond), tronclass=tc)
    with pytest.raises(AppError) as exc:
        if tutoring:
            urp.search_teacher_tutoring()
        else:
            urp.get_course_selection_announcement()
    assert exc.value.code == "urp_parse_error"
    assert vault.status()["urp_state"] == expected


def test_portal_language_preference_alone_is_not_a_session():
    vault = SessionVault()
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[
                StoredCookie(name="NINJA_LANG", value="zh-TW", domain=URP_HOST),
            ],
        )
    )
    assert vault.status()["urp_state"] == "missing"
    assert not vault.status()["urp_session"]


@pytest.mark.parametrize("switch", [True, False])
def test_status_verify_reports_only_the_current_login(monkeypatch, capsys, switch):
    from cityu_tronclass_mcp import cli

    vault = SessionVault()
    _login(vault)

    def respond(req):
        if switch:
            _login(vault, lineage="changed", account="two")
        return httpx.Response(200, json={"semesters": []})

    monkeypatch.setattr(
        cli, "TronClassHttpClient", lambda v: TronClassHttpClient(v, transport=httpx.MockTransport(respond))
    )
    rc = cli.main(["status", "--verify"])
    out = capsys.readouterr()
    if switch:
        assert rc == 1 and not out.out
        assert json.loads(out.err)["error"]["code"] == "auth_verify_failed"
    else:
        assert rc == 0 and json.loads(out.out)["verified_online"]


@pytest.mark.parametrize(
    "payload,invalid",
    [
        ({"errors": [{"errorCode": "401"}]}, True),
        ({"data": {"error": "not_authenticated"}}, True),
        ({"data": {"code": 401}}, True),
        ({"statusCode": "401 Unauthorized"}, True),
        ({"data": {"code": 403}}, False),
        ({"errors": [{"errorCode": "403"}]}, False),
        ({"error": "forbidden", "user": {"code": 401}}, False),
    ],
)
def test_verification_after_prior_success_distinguishes_login_and_permission_errors(payload, invalid):
    from cityu_tronclass_mcp.tronclass import TronClassClient

    vault = SessionVault()
    _login(vault)
    replies = iter([{"semesters": []}, payload])
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=next(replies)))
    client = TronClassClient(TronClassHttpClient(vault, transport=transport))
    assert client.list_semesters()["ok"]
    assert vault.status()["tronclass_state"] == "verified"
    with pytest.raises(AppError) as exc:
        client.list_semesters()
    assert vault.status()["tronclass_state"] == ("invalid" if invalid else "verified")
    if invalid:
        assert exc.value.code == "not_authenticated"


@pytest.mark.parametrize(
    "response,state",
    [
        (httpx.Response(200, text='<form><input type="password"></form>'), "invalid"),
        (httpx.Response(302, headers={"location": "/login"}), "invalid"),
        (httpx.Response(200, json={"ok": True}), "unverified"),
    ],
)
def test_terminal_post_response_waiting_for_business_validation(response, state):
    vault = SessionVault()
    _login(vault)
    urp = UrpServicesClient(vault, transport=httpx.MockTransport(lambda req: response))
    with urp._session_client() as client:
        client.post(f"https://{URP_HOST}/mock")
    assert vault.status()["urp_state"] == state
