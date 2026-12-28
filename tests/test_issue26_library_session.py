"""Primo VE account access requires both the browser session and its authorization header."""

import base64
import json

import httpx
import pytest
from test_issue13_library import _patch_httpx_client
from test_issue18_rc1_setup_library_login import _patch_library_browser_primitives, _seed_record

from cityu_tronclass_mcp import config, library_login
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.library_account import LibraryAccountClient
from cityu_tronclass_mcp.vault import SessionVault, StoredCookie, account_key_from_identifier

_USER = "B22000011"
_PAYLOAD = base64.urlsafe_b64encode(json.dumps({"sub": _USER}).encode()).decode().rstrip("=")
_TOKEN = f"test.{_PAYLOAD}.signature"


def test_browser_to_vault_to_private_account(monkeypatch):
    vault = SessionVault()
    key = account_key_from_identifier(_USER)
    vault.save(_seed_record(key))
    verify = library_login._verify_primo_cookies
    _patch_library_browser_primitives(monkeypatch, reader_id=_USER)
    monkeypatch.setattr(library_login, "_verify_primo_cookies", verify)
    tokens = iter([None, json.dumps(_TOKEN)])
    calls = []

    def page(ws, method, params):
        assert method == "Runtime.evaluate" and params["returnByValue"]
        assert f"location.origin === 'https://{config.PRIMO_HOST}'" in params["expression"]
        return {"result": {"result": {"value": next(tokens)}}}

    def respond(request):
        assert request.method == "GET" and request.url.host == config.PRIMO_HOST
        assert "JSESSIONID" in request.headers["Cookie"]
        name = request.url.path.rsplit("/", 1)[1]
        calls.append(name)
        if "Authorization" not in request.headers:
            return httpx.Response(400)
        assert request.headers["Authorization"] == f"Bearer {_TOKEN}"
        data = {
            "counters": {"listofactions": {"action": []}},
            "personal_settings": {"editable": "false"},
            "fines": {},
            "blocks_messages": {"blocksmessages": {"blockmessage": []}},
        }
        return httpx.Response(200, json={"status": "ok", "data": data[name]})

    monkeypatch.setattr(library_login, "_cdp_call", page)
    _patch_httpx_client(monkeypatch, respond)
    monkeypatch.setattr(library_login.time, "sleep", lambda _: None)
    library_login.login_library_via_browser(vault=vault, ephemeral=True, timeout_seconds=30)
    restored = SessionVault()
    record = restored.load()
    assert record.account_key == record.library_account_key == key
    assert record.library_access_token == _TOKEN and _TOKEN not in repr(record)
    assert _TOKEN not in json.dumps(restored.status())
    assert _TOKEN.encode() not in restored.paths.session_file.read_bytes()
    assert restored.status()["urp_session"] and restored.status()["tronclass_session"]
    client = LibraryAccountClient(restored)
    assert client.get_fines()["total_fines"] is None
    assert client.get_blocks()["items"] == []
    assert calls == ["counters", "counters", "personal_settings", "fines", "blocks_messages"]


@pytest.mark.parametrize("value", [None, "invalid", '""', '"x.y.z\\r\\nother"', '{"access":"x.y.z"}'])
def test_unavailable_or_malformed_primo_storage_cannot_set_a_header(monkeypatch, value):
    monkeypatch.setattr(library_login, "_cdp_call", lambda *a: {"result": {"result": {"value": value}}})
    assert library_login._primo_page_token("unused") == ""


def test_authorization_follows_only_the_verified_library_account():
    account = account_key_from_identifier(_USER)
    other = account_key_from_identifier("B22000022")
    cookies = [StoredCookie(name="JSESSIONID", domain=config.PRIMO_HOST, value="test")]
    first = library_login.merge_library_cookies(
        _seed_record(account), cookies, library_account_key=account, library_access_token=_TOKEN
    )
    merge = library_login._merge_preserving_existing_library
    assert merge(first, _seed_record(account)).library_access_token == _TOKEN
    assert not merge(first, _seed_record(other)).library_access_token
    assert not merge(None, first.model_copy(update={"account_key": other})).library_access_token
    assert not library_login.merge_library_cookies(first, cookies, library_account_key=other).library_access_token


def test_bad_saved_token_is_never_sent():
    vault = SessionVault()
    vault.save(library_login.merge_library_cookies(
        None, [StoredCookie(name="JSESSIONID", domain=config.PRIMO_HOST, value="test")],
        library_access_token="invalid\r\nother",
    ))
    client = LibraryAccountClient(vault, transport=httpx.MockTransport(lambda req: pytest.fail("sent")))
    with pytest.raises(AppError) as error:
        client.get_fines()
    assert error.value.code == "library_login_required"


def test_same_cookies_do_not_reuse_other_primo_identity():
    cookies = [StoredCookie(name="JSESSIONID", domain=config.PRIMO_HOST, value="reused")]
    library_login._remember_primo_identity(cookies, _USER, access_token=_TOKEN)
    assert library_login._cached_primo_identity(cookies, access_token=_TOKEN) == account_key_from_identifier(_USER)
    assert library_login._cached_primo_identity(cookies, access_token="other.session.token") == ""
    assert library_login._cached_primo_identity(cookies) == ""


def test_private_account_redirect_never_forwards_authorization():
    vault = SessionVault()
    vault.save(library_login.merge_library_cookies(
        None, [StoredCookie(name="JSESSIONID", domain=config.PRIMO_HOST, value="test")],
        library_access_token=_TOKEN,
    ))
    hosts = []

    def handler(req):
        hosts.append(req.url.host)
        return httpx.Response(302, headers={"Location": "https://example.org/"})

    client = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    with pytest.raises(AppError):
        client.get_blocks()
    assert hosts == [config.PRIMO_HOST]
