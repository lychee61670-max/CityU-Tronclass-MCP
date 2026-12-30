"""TronClass cache identity and session rejection across response paths."""

import time

import httpx
import pytest

from cityu_tronclass_mcp.config import TRONCLASS_HOST, URP_HOST
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.materials import list_course_files
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _login(vault, lineage="first", *, expires=None, extra=()):
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            tronclass_lineage_id=lineage,
            cookies=[
                StoredCookie(name="session", value="tc", domain=TRONCLASS_HOST, expires=expires),
                StoredCookie(name="sid", value="urp", domain=URP_HOST),
                *extra,
            ],
        )
    )


def _course_response(request):
    resource = request.url.path.rsplit("/", 1)[-1]
    assert resource in {"activities", "modules"}
    return httpx.Response(200, json={resource: []})


def test_expiry_while_another_cookie_lives_invalidates_apps_and_materials(monkeypatch):
    expires = int(time.time()) + 100
    vault = SessionVault()
    _login(vault, expires=expires, extra=[StoredCookie(name="csrftoken", value="aux", domain=TRONCLASS_HOST)])
    sent = []

    def respond(request):
        if request.url.path == "/user/index":
            sent.append(request.headers["cookie"])
            if "session=tc" not in sent[-1]:
                return httpx.Response(401)
            return httpx.Response(200, text="loadApps(1, 2, 'UID')")
        if request.url.path.endswith("/permissions"):
            return httpx.Response(200, json={"groups": [{"apps": [{"name": "Test"}]}]})
        return _course_response(request)

    tc = TronClassClient(TronClassHttpClient(vault, transport=httpx.MockTransport(respond)))
    assert tc.list_campus_apps()["app_count"] == 1
    assert tc.list_campus_apps()["app_count"] == 1
    assert len(sent) == 1
    assert not list_course_files(tc, 1)["from_cache"]
    assert list_course_files(tc, 1)["from_cache"]
    monkeypatch.setattr(time, "time", lambda: expires)
    assert not list_course_files(tc, 1)["from_cache"]
    with pytest.raises(AppError) as exc:
        tc.list_campus_apps()
    assert exc.value.code == "not_authenticated"
    assert sent[-1] == "csrftoken=aux"


@pytest.mark.parametrize(("name", "value"), [("aux", ""), ("aux", "中文"), ("bad name", "x")])
def test_unsendable_cookie_cannot_enable_cache(name, value):
    vault = SessionVault()
    _login(vault, expires=1, extra=[StoredCookie(name=name, value=value, domain=TRONCLASS_HOST)])
    assert vault.status()["tronclass_state"] == "expired"
    assert TronClassClient(TronClassHttpClient(vault))._session_cache_key() is None


@pytest.mark.parametrize("relogin", [False, True])
@pytest.mark.parametrize("path", ["/", "/login", "/user/login"])
def test_html_rejection_belongs_to_request_login_and_invalidates_course_cache(path, relogin):
    vault = SessionVault()
    _login(vault)
    vault.record_session_check(vault.load(), TRONCLASS_HOST, valid=True)

    def respond(request):
        if request.url.path != path:
            return _course_response(request)
        if relogin:
            _login(vault, "new")
        html = "<script>globalData = {user: {}};</script>" if path == "/" else "<html>Login</html>"
        return httpx.Response(200, html=html)

    tc = TronClassClient(TronClassHttpClient(vault, transport=httpx.MockTransport(respond)))
    assert not list_course_files(tc, 1)["from_cache"]
    assert list_course_files(tc, 1)["from_cache"]
    with pytest.raises(AppError) as exc:
        if path == "/":
            tc.get_course_learning_analytics(1)
        else:
            tc.http.get_json(path)
    assert exc.value.code == "not_authenticated"
    assert vault.status()["tronclass_state"] == ("unverified" if relogin else "invalid")
    assert vault.status()["urp_state"] == "unverified"
    assert not list_course_files(tc, 1)["from_cache"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("location,invalid", [("/%6cogout", True), ("/help?next=/logout", False)])
def test_first_hop_observes_logout_without_following(stream, location, invalid):
    vault = SessionVault()
    _login(vault)
    vault.record_session_check(vault.load(), TRONCLASS_HOST, valid=True)
    transport = httpx.MockTransport(lambda _: httpx.Response(302, headers={"location": location}))
    http = TronClassHttpClient(vault, transport=transport)
    if stream:
        with http.stream_first_hop("/file") as result:
            assert result[0] == 302
    else:
        assert http.get_raw("/file", follow_redirects=False).status_code == 302
    assert vault.status()["tronclass_state"] == ("invalid" if invalid else "verified")
    assert vault.status()["urp_state"] == "unverified"


@pytest.mark.parametrize("location,expected", [("/logout", "invalid"), ("/login", "unverified")])
def test_identity_handoff_allows_login_but_observes_logout_on_the_request_host(location, expected):
    vault = SessionVault()
    _login(vault)
    transport = httpx.MockTransport(lambda _: httpx.Response(302, headers={"location": location}))
    http = TronClassHttpClient(vault, transport=transport)
    http.get_raw(f"https://{URP_HOST}/probe", allow_identity_redirect=True, follow_redirects=False)
    assert vault.status()["urp_state"] == expected
    assert vault.status()["tronclass_state"] == "unverified"


def test_unrecognized_html_does_not_mark_session_invalid():
    vault = SessionVault()
    _login(vault)
    vault.record_session_check(vault.load(), TRONCLASS_HOST, valid=True)
    transport = httpx.MockTransport(lambda _: httpx.Response(200, html="<html>Maintenance</html>"))
    tc = TronClassClient(TronClassHttpClient(vault, transport=transport))
    with pytest.raises(AppError) as err:
        tc.get_course_learning_analytics(1)
    assert err.value.code == "internal_user_id_not_found"
    for path in ("/api/page?next=/login", "/docs/login/help"):
        with pytest.raises(AppError) as err:
            tc.http.get_json(path)
        assert err.value.code == "invalid_json"
    assert vault.status()["tronclass_state"] == "verified"
