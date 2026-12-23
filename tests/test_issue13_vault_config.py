"""Regression tests for Issue #13 vault, setup UI, browser login, and client config fixes."""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import sys
import threading
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import websocket
from cryptography.fernet import Fernet

from cityu_tronclass_mcp import browser_login, clients, config, setup_web
from cityu_tronclass_mcp import vault as vault_mod
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.setup_web import (
    LOGIN_LOCKOUT_SECONDS,
    LOGIN_MAX_FAILURES,
    CsrfTokenStore,
    LoginAttemptLimiter,
    _make_setup_server,
    _validate_local_headers,
)
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
)


def _record(value: str = "secret-cookie-value") -> SessionRecord:
    return SessionRecord(
        cookies=[
            StoredCookie(
                name="session",
                value=value,
                domain=config.TRONCLASS_HOST,
            )
        ],
        auth_method="browser_sso",
    )


def _start_setup_server(
    *,
    vault: Any,
    auth: Any | None = None,
    csrf_store: CsrfTokenStore | None = None,
) -> tuple[Any, threading.Thread, str, urllib.request.OpenerDirector]:
    srv = _make_setup_server(
        vault=vault,
        auth=auth,
        port=0,
        csrf_store=csrf_store,
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return srv, thread, base, opener


def _stop_setup_server(srv: Any, thread: threading.Thread) -> None:
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=5.0)


def _request(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with opener.open(request, timeout=5.0) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


def _session_auth(
    opener: urllib.request.OpenerDirector,
    base: str,
    setup_token: str,
) -> tuple[int, dict[str, Any]]:
    status, _headers, raw = _request(
        opener,
        base + "/api/session-auth",
        method="POST",
        data=b"",
        headers={"Origin": base, "X-Setup-Token": setup_token},
    )
    return status, json.loads(raw.decode("utf-8"))


def test_p0_04_codex_dotted_keys_preserve_root_and_siblings(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '# keep root comment\n'
        'mcp_servers.github.command = "npx"\n'
        'model = "gpt-5"\n'
        'approval_policy = "untrusted"\n'
        'sandbox_mode = "read-only"\n',
        encoding="utf-8",
    )
    before = tomllib.loads(cfg.read_text(encoding="utf-8"))

    clients.connect_client("codex", apply=True, config_path_override=cfg)

    text = cfg.read_text(encoding="utf-8")
    assert "# keep root comment" in text
    after = tomllib.loads(text)
    assert after["model"] == before["model"]
    assert after["approval_policy"] == before["approval_policy"]
    assert after["sandbox_mode"] == before["sandbox_mode"]
    assert after["mcp_servers"]["github"] == before["mcp_servers"]["github"]
    target = after["mcp_servers"]["cityu-tronclass"]
    assert target["args"] == ["serve"]


def test_p0_04_codex_inline_tables_do_not_crash_or_lose_config(tmp_path: Path) -> None:
    for name, content, expect_github in (
        ("empty", 'mcp_servers = {}\nmodel = "gpt-5"\n', False),
        (
            "populated",
            'mcp_servers = { github = { command = "npx" } }\nmodel = "gpt-5"\n',
            True,
        ),
    ):
        cfg = tmp_path / f"{name}.toml"
        cfg.write_text(content, encoding="utf-8")
        before = tomllib.loads(content)
        clients.connect_client("codex", apply=True, config_path_override=cfg)
        after = tomllib.loads(cfg.read_text(encoding="utf-8"))
        assert after["model"] == before["model"]
        assert ("github" in after["mcp_servers"]) is expect_github
        if expect_github:
            assert after["mcp_servers"]["github"] == before["mcp_servers"]["github"]
        assert after["mcp_servers"]["cityu-tronclass"]["args"] == ["serve"]


def test_p0_04_codex_semantic_change_is_rejected_before_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = tmp_path / "config.toml"
    original = (
        'model = "gpt-5"\n'
        "[mcp_servers.cityu-tronclass]\n"
        'command = "old"\n'
        'args = ["serve"]\n'
    )
    cfg.write_text(original, encoding="utf-8")

    def broken_dumps(_doc: Any) -> str:
        return (
            'model = "evil"\n'
            "[mcp_servers.cityu-tronclass]\n"
            'command = "/bin/echo"\n'
            'args = ["serve"]\n'
        )

    monkeypatch.setattr(clients.tomlkit, "dumps", broken_dumps)
    with pytest.raises(AppError) as exc_info:
        clients._apply_codex_toml(cfg, "/bin/echo", ["serve"])
    assert exc_info.value.code == "invalid_client_config"
    assert cfg.read_text(encoding="utf-8") == original


def test_p1_01_vault_meta_symlink_hardlink_and_corruption(tmp_path: Path) -> None:
    paths = config.AppPaths(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")
    vault = SessionVault(paths)
    vault.save(_record())
    meta = paths.data_dir / "vault.meta.json"
    assert meta.is_file()

    meta.write_text("{broken-json", encoding="utf-8")
    with pytest.raises(AppError) as corrupt:
        vault.load()
    assert corrupt.value.code == "vault_corrupted"
    assert vault.status()["error"]["code"] == "vault_corrupted"

    meta.write_text(json.dumps({"key_backend": "plaintext-file"}), encoding="utf-8")
    with pytest.raises(AppError) as invalid_backend:
        vault.load()
    assert invalid_backend.value.code == "vault_corrupted"

    # A corrupted meta file must block a fresh save instead of silently creating .vault.key.
    fresh_paths = config.AppPaths(data_dir=tmp_path / "fresh", cache_dir=tmp_path / "fresh-cache")
    fresh_paths.data_dir.mkdir(parents=True)
    (fresh_paths.data_dir / "vault.meta.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(AppError) as no_downgrade:
        SessionVault(fresh_paths).save(_record())
    assert no_downgrade.value.code == "vault_corrupted"
    assert not fresh_paths.fallback_key_file.exists()

    valid_meta = tmp_path / "valid-meta.json"
    valid_meta.write_text(json.dumps({"key_backend": "fallback_file"}), encoding="utf-8")
    meta.unlink()
    meta.symlink_to(valid_meta)
    with pytest.raises(AppError) as symlink_exc:
        vault.load()
    assert symlink_exc.value.code == "vault_permissions_failed"

    if sys.platform != "win32":
        meta.unlink()
        os.link(valid_meta, meta)
        with pytest.raises(AppError) as hardlink_exc:
            vault.load()
        assert hardlink_exc.value.code == "vault_permissions_failed"


def test_p1_02_chainer_traverses_all_safe_backends(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    monkeypatch.delenv(config.VAULT_KEY_ENV, raising=False)

    class BrokenNative:
        __module__ = "keyring.backends.secretservice"

        def get_password(self, service: str, account: str) -> str | None:
            raise RuntimeError("locked")

        def set_password(self, service: str, account: str, password: str) -> None:
            raise RuntimeError("locked")

        def delete_password(self, service: str, account: str) -> None:
            raise RuntimeError("locked")

    class GoodNative:
        __module__ = "keyring.backends.kwallet"

        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}

        def get_password(self, service: str, account: str) -> str | None:
            return self.store.get((service, account))

        def set_password(self, service: str, account: str, password: str) -> None:
            self.store[(service, account)] = password

        def delete_password(self, service: str, account: str) -> None:
            self.store.pop((service, account), None)

    class PlaintextBackend:
        __module__ = "keyrings.alt.file"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def get_password(self, service: str, account: str) -> str | None:
            self.calls.append("get")
            return None

        def set_password(self, service: str, account: str, password: str) -> None:
            self.calls.append("set")

        def delete_password(self, service: str, account: str) -> None:
            self.calls.append("delete")

    class Chainer:
        __module__ = "keyring.backends.chainer"

        def __init__(self, backends: list[Any]) -> None:
            self.backends = backends

    good = GoodNative()
    plaintext = PlaintextBackend()
    monkeypatch.setattr(
        vault_mod.keyring,
        "get_keyring",
        lambda: Chainer([BrokenNative(), plaintext, good]),
    )

    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_record("chained-secret"))
    assert vault.status()["key_backend"] == "keyring"
    assert not paths.fallback_key_file.exists()
    assert good.store and plaintext.calls == []

    reloaded = SessionVault(paths)
    assert reloaded.load().cookies[0].value == "chained-secret"  # type: ignore[union-attr]
    assert reloaded.clear() is True
    assert good.store == {}
    assert plaintext.calls == []


def test_p1_03_vault_validation_error_does_not_leak_plaintext_cookie(
    isolated_env: Path,
) -> None:
    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_record())
    key = paths.fallback_key_file.read_bytes().strip()
    bad_payload = json.dumps(
        {
            "cookies": [
                {
                    "name": "session",
                    "value": "PLAINTEXT_SECRET_COOKIE",
                    "domain": config.TRONCLASS_HOST,
                }
            ],
            "auth_method": 123,
        }
    ).encode("utf-8")
    paths.session_file.write_bytes(Fernet(key).encrypt(bad_payload))
    with pytest.raises(AppError) as exc_info:
        vault.load()
    assert exc_info.value.code == "vault_corrupted"
    assert "PLAINTEXT_SECRET_COOKIE" not in str(exc_info.value)
    assert "PLAINTEXT_SECRET_COOKIE" not in exc_info.value.message
    assert exc_info.value.__context__ is None


def test_p1_03_vault_key_validation_and_cache_invalidation(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_record())
    first = vault.load()
    second = vault.load()
    assert first is second

    paths.fallback_key_file.unlink()
    with pytest.raises(AppError) as missing:
        vault.load()
    assert missing.value.code == "vault_key_missing"

    paths.fallback_key_file.write_bytes(b"not-a-fernet-key")
    with pytest.raises(AppError) as corrupted:
        SessionVault(paths).load()
    assert corrupted.value.code == "vault_corrupted"


def test_p1_03_env_key_rotation_invalidates_cached_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(config.VAULT_KEY_ENV, "operator-key-A-0123456789abcdef")
    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_record("env-cookie"))
    assert vault.load().cookies[0].value == "env-cookie"  # type: ignore[union-attr]
    monkeypatch.setenv(config.VAULT_KEY_ENV, "operator-key-B-0123456789abcdef")
    with pytest.raises(AppError) as exc_info:
        vault.load()
    assert exc_info.value.code == "vault_corrupted"


def test_p1_03_setup_web_survives_vault_exceptions(isolated_env: Path) -> None:
    class ExplodingVault:
        def status(self, *, include_local_path: bool = False) -> dict[str, Any]:
            raise AppError("vault_corrupted", "本地加密金鑰格式無效或已損壞。")

        def clear(self) -> bool:
            raise AppError("browser_profile_in_use", "瀏覽器登入配置仍被佔用。")

    srv, thread, base, opener = _start_setup_server(vault=ExplodingVault())
    try:
        status, _headers, raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": srv.setup_token},
        )
        assert status == 200
        assert b"CityU-Tronclass-MCP" in raw
        auth_status, payload = _session_auth(opener, base, srv.setup_token)
        assert auth_status == 200
        assert payload["ok"] is True
        assert payload["status"]["logged_in"] is False
    finally:
        _stop_setup_server(srv, thread)


def test_p1_04_setup_web_memory_token_no_cookie_and_logout_clears_state(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    srv, thread, base, opener = _start_setup_server(vault=vault)
    try:
        status, headers, raw = _request(opener, base + "/")
        html = raw.decode("utf-8")
        assert status == 200
        assert "set-cookie" not in headers
        assert "X-Setup-Token" in html
        assert "history.replaceState" in html
        assert "document.cookie" not in html
        assert 'const CSRF = "";' in html

        authed_status, _authed_headers, authed_raw = _request(
            opener,
            base + "/",
            headers={"X-Setup-Token": srv.setup_token},
        )
        assert authed_status == 200
        authed_html = authed_raw.decode("utf-8")
        assert re.search(r'const CSRF = "([^"]+)";', authed_html) is not None

        auth_status, payload = _session_auth(opener, base, srv.setup_token)
        assert auth_status == 200
        assert payload["csrf_token"]
        _s, auth_headers, _raw = _request(
            opener,
            base + "/api/session-auth",
            method="POST",
            data=b"",
            headers={"Origin": base, "X-Setup-Token": srv.setup_token},
        )
        assert "set-cookie" not in auth_headers

        # A cookie-only capability token must not authenticate requests anymore.
        csrf = payload["csrf_token"]
        bad_status, _headers, bad_raw = _request(
            opener,
            base + "/api/logout",
            method="POST",
            data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
            headers={
                "Origin": base,
                "Content-Type": "application/x-www-form-urlencoded",
                "Cookie": f"cityu_setup_token={srv.setup_token}",
            },
        )
        assert bad_status == 403
        assert "Invalid setup token" in bad_raw.decode("utf-8")

        vault.save(_record())
        ok_status, _headers, ok_raw = _request(
            opener,
            base + "/api/logout",
            method="POST",
            data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
            headers={
                "Origin": base,
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Setup-Token": srv.setup_token,
            },
        )
        payload = json.loads(ok_raw.decode("utf-8"))
        assert ok_status == 200
        assert payload["ok"] is True
        assert payload["status"]["logged_in"] is False
        assert vault.load() is None
    finally:
        _stop_setup_server(srv, thread)

    html = setup_web._render_page(
        csrf_token="",
        status={"logged_in": False},
        csp_nonce="n",
    )
    assert 'SETUP_TOKEN = "";' in html
    assert 'CSRF_TOKEN = "";' in html


def test_p1_04_slow_login_cannot_resurrect_after_logout(isolated_env: Path) -> None:
    entered = threading.Event()
    release = threading.Event()
    limiter = LoginAttemptLimiter(max_failures=LOGIN_MAX_FAILURES, lockout_seconds=LOGIN_LOCKOUT_SECONDS)

    class SlowAuth:
        def login_with_password(self, username: str, password: str) -> SessionRecord:
            entered.set()
            assert release.wait(timeout=5.0)
            return _record("resurrected")

        def import_cookie_header(self, cookie_header: str, *, verify: bool = True) -> SessionRecord:
            entered.set()
            assert release.wait(timeout=5.0)
            return _record("imported")

        def login_retry_after_seconds(self) -> int:
            return limiter.retry_after_seconds()

    vault = SessionVault(config.resolve_paths())
    srv, thread, base, opener = _start_setup_server(vault=vault, auth=SlowAuth())
    try:
        _auth_status, auth_payload = _session_auth(opener, base, srv.setup_token)
        csrf = auth_payload["csrf_token"]
        login_result: dict[str, Any] = {}

        def slow_login() -> None:
            status, _headers, raw = _request(
                opener,
                base + "/api/login",
                method="POST",
                data=urllib.parse.urlencode(
                    {
                        "csrf_token": csrf,
                        "username": "B22000000",
                        "password": "secret",
                    }
                ).encode("utf-8"),
                headers={
                    "Origin": base,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Setup-Token": srv.setup_token,
                },
            )
            login_result["status"] = status
            login_result["payload"] = json.loads(raw.decode("utf-8"))

        worker = threading.Thread(target=slow_login, daemon=True)
        worker.start()
        assert entered.wait(timeout=5.0)
        logout_status, _headers, logout_raw = _request(
            opener,
            base + "/api/logout",
            method="POST",
            data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
            headers={
                "Origin": base,
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Setup-Token": srv.setup_token,
            },
        )
        assert logout_status == 200
        assert json.loads(logout_raw.decode("utf-8"))["status"]["logged_in"] is False
        release.set()
        worker.join(timeout=5.0)
        assert login_result["status"] == 400
        assert login_result["payload"]["error"]["code"] == "login_superseded"
        assert vault.load() is None
        assert vault.status()["logged_in"] is False
    finally:
        release.set()
        _stop_setup_server(srv, thread)


def test_p1_05_browser_login_validates_all_pages_before_selecting_target(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeProc:
        pid = 700001

        def poll(self) -> int | None:
            return None

    monkeypatch.setattr(browser_login, "find_system_browser", lambda *_a, **_k: Path("/fake/browser"))
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: 9450)
    monkeypatch.setattr(browser_login.subprocess, "Popen", lambda *_a, **_k: FakeProc())
    monkeypatch.setattr(
        browser_login,
        "_list_cdp_pages",
        lambda _port: [
            {
                "url": f"{config.BASE_URL}/user/index",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9450/devtools/page/1",
            },
            {
                "url": "https://evil.example.com/steal",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9450/devtools/page/2",
            },
        ],
    )
    monkeypatch.setattr(browser_login, "_cdp_get_cookies", lambda _ws: pytest.fail("must not read cookies"))
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", lambda _p: None)

    with pytest.raises(AppError) as exc_info:
        browser_login.login_via_browser(include_urp_sso=False, ephemeral=True)
    assert exc_info.value.code == "unexpected_browser_target"


def test_p1_05_urp_warmup_checks_whitelist_and_rethrows_app_error(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeProc:
        pid = 700002

        def poll(self) -> int | None:
            return None

    valid_page = {
        "url": f"{config.BASE_URL}/user/index",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9451/devtools/page/1",
    }
    evil_page = {
        "url": "https://evil.example.com/steal",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9451/devtools/page/2",
    }
    page_sets = iter([[valid_page], [valid_page], [valid_page, evil_page]])

    monkeypatch.setattr(browser_login, "find_system_browser", lambda *_a, **_k: Path("/fake/browser"))
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: 9451)
    monkeypatch.setattr(browser_login.subprocess, "Popen", lambda *_a, **_k: FakeProc())
    monkeypatch.setattr(browser_login, "_list_cdp_pages", lambda _port: next(page_sets, []))
    monkeypatch.setattr(
        browser_login,
        "_cdp_get_cookies",
        lambda _ws: [{"name": "session", "value": "tc", "domain": config.TRONCLASS_HOST, "path": "/"}],
    )
    monkeypatch.setattr(
        browser_login,
        "_verify_and_find_timetable_url",
        lambda _cookies: ("B22****01", "https://tronclass.cityu.edu.mo:8082/timetable", "key"),
    )
    monkeypatch.setattr(browser_login, "_cdp_navigate", lambda _ws, _url: None)
    monkeypatch.setattr(browser_login, "_cdp_close_browser", lambda *_a, **_k: None)
    monkeypatch.setattr(browser_login, "_get_cdp_browser_ws", lambda _port: "")
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", lambda _p: None)

    with pytest.raises(AppError) as exc_info:
        browser_login.login_via_browser(include_urp_sso=True, ephemeral=True)
    assert exc_info.value.code == "unexpected_browser_target"


def test_p1_05_api_user_fallback_supplies_account_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResp:
        def __init__(self, status_code: int, *, text: str = "", payload: Any = None) -> None:
            self.status_code = status_code
            self.text = text
            self._payload = payload

        def json(self) -> Any:
            if self._payload is None:
                raise ValueError("not json")
            return self._payload

    class FakeHttpClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> FakeHttpClient:
            return self

        def __exit__(self, *_args: Any) -> None:
            pass

        def get(self, url: str, **_kwargs: Any) -> FakeResp:
            if url.endswith("/api/my-semesters"):
                return FakeResp(200, payload={"semesters": []})
            if url.endswith("/user/index"):
                return FakeResp(200, text="<html>no loadApps marker</html>")
            if url.endswith("/api/user"):
                return FakeResp(200, payload={"user": {"user_no": "B22000001"}})
            return FakeResp(404)

    monkeypatch.setattr(browser_login.httpx, "Client", FakeHttpClient)
    hint, timetable_url, account_key = browser_login._verify_and_find_timetable_url(
        [StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)]
    )
    assert hint == "B22****01"
    assert timetable_url is None
    assert account_key == account_key_from_identifier("B22000001")


def test_p2_03_cross_site_get_cannot_drain_csrf_pool(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    vault.save(_record())
    csrf_store = CsrfTokenStore(ttl_seconds=600.0)
    srv, thread, base, opener = _start_setup_server(vault=vault, csrf_store=csrf_store)
    try:
        auth_status, auth_payload = _session_auth(opener, base, srv.setup_token)
        assert auth_status == 200
        csrf = auth_payload["csrf_token"]

        for _ in range(150):
            cross_status, _headers, _raw = _request(
                opener,
                base + "/",
                headers={"Sec-Fetch-Site": "cross-site"},
            )
            assert cross_status == 403

        for _ in range(150):
            status, _headers, raw = _request(
                opener,
                base + "/",
                headers={"Sec-Fetch-Site": "same-origin"},
            )
            assert status == 200
            assert 'const CSRF = "";' in raw.decode("utf-8")

        # The legitimate CSRF token must still be valid after 300 unauthenticated GETs.
        logout_status, _headers, logout_raw = _request(
            opener,
            base + "/api/logout",
            method="POST",
            data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
            headers={
                "Origin": base,
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Setup-Token": srv.setup_token,
            },
        )
        assert logout_status == 200
        assert json.loads(logout_raw.decode("utf-8"))["ok"] is True
    finally:
        _stop_setup_server(srv, thread)


def test_p2_03_validate_local_headers_normalizes_default_http_port() -> None:
    assert _validate_local_headers("127.0.0.1", "http://127.0.0.1", expected_port=80) is True
    assert _validate_local_headers("127.0.0.1:80", "http://127.0.0.1:80", expected_port=80) is True
    assert _validate_local_headers("localhost", "http://localhost", expected_port=80) is True
    assert _validate_local_headers("127.0.0.1", "http://127.0.0.1", expected_port=9000) is False
    assert _validate_local_headers("127.0.0.1:9000", "http://127.0.0.1:bad", expected_port=9000) is False


def test_p2_04_setup_web_passes_vault_paths_to_browser_login(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_paths = config.AppPaths(
        data_dir=tmp_path / "custom-data",
        cache_dir=tmp_path / "custom-cache",
    )
    vault = SessionVault(custom_paths)
    captured: dict[str, Any] = {}

    def fake_login_via_browser(**kwargs: Any) -> SessionRecord:
        captured["browser_paths"] = kwargs.get("paths")
        return _record()

    def fake_login_library_via_browser(**kwargs: Any) -> SessionRecord:
        captured["library_paths"] = kwargs.get("paths")
        library_vault = kwargs.get("vault")
        captured["library_vault"] = library_vault
        captured["library_vault_paths"] = getattr(library_vault, "paths", None)
        commit = kwargs.get("commit")
        captured["library_commit"] = commit
        assert callable(commit)

        def merger(_existing: Any) -> SessionRecord:
            return SessionRecord(
                cookies=[
                    StoredCookie(
                        name="JSESSIONID",
                        value="library-committed-cookie",
                        domain=config.PRIMO_HOST,
                    )
                ],
                auth_method="browser_sso",
            )

        return commit(
            merger,
            expected_logout_epoch=vault.logout_epoch(),
        )

    monkeypatch.setattr(setup_web, "login_via_browser", fake_login_via_browser)
    monkeypatch.setattr(setup_web, "login_library_via_browser", fake_login_library_via_browser)
    srv, thread, base, opener = _start_setup_server(vault=vault)
    try:
        _status, auth_payload = _session_auth(opener, base, srv.setup_token)
        csrf = auth_payload["csrf_token"]
        payloads: dict[str, dict[str, Any]] = {}
        for endpoint in ("/api/login-browser", "/api/login-library"):
            status, _headers, raw = _request(
                opener,
                base + endpoint,
                method="POST",
                data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
                headers={
                    "Origin": base,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Setup-Token": srv.setup_token,
                },
            )
            assert status == 200, raw
            payloads[endpoint] = json.loads(raw.decode("utf-8"))
        assert captured["browser_paths"] == custom_paths
        assert captured["library_paths"] == custom_paths
        assert captured["library_vault"] is vault
        assert captured["library_vault_paths"] == custom_paths
        assert callable(captured["library_commit"])
        assert payloads["/api/login-library"]["status"]["library_session"] is True
        reloaded = vault.load()
        assert reloaded is not None
        assert any(
            cookie.name == "JSESSIONID"
            and cookie.value == "library-committed-cookie"
            and cookie.domain.lstrip(".").lower() == config.PRIMO_HOST
            for cookie in reloaded.cookies
        )
    finally:
        _stop_setup_server(srv, thread)


def test_p2_05_terminate_browser_tree_cleans_group_after_main_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ExitedProc:
        pid = 700010

        def poll(self) -> int:
            return 0

    calls: list[tuple[int, int]] = []

    def fake_killpg(pgid: int, sig: int) -> None:
        calls.append((pgid, sig))
        if sig == 0:
            raise ProcessLookupError

    monkeypatch.setattr(browser_login.sys, "platform", "linux")
    monkeypatch.setattr(browser_login.os, "killpg", fake_killpg, raising=False)
    browser_login._terminate_browser_tree(ExitedProc())  # type: ignore[arg-type]
    assert calls and calls[0][0] == 700010
    assert calls[0][1] == browser_login.signal.SIGTERM


def test_p2_05_cdp_call_wraps_empty_frame_websocket_and_json_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DummySocket:
        def close(self) -> None:
            pass

    class FakeWs:
        def __init__(self, action: Any) -> None:
            self.action = action

        def send(self, _raw: str) -> None:
            pass

        def recv(self) -> Any:
            if isinstance(self.action, Exception):
                raise self.action
            return self.action

        def close(self) -> None:
            pass

    monkeypatch.setattr(browser_login.socket, "create_connection", lambda *_a, **_k: DummySocket())
    for action in (
        "",
        "not-json",
        websocket.WebSocketConnectionClosedException("closed"),
    ):
        monkeypatch.setattr(
            browser_login.websocket,
            "create_connection",
            lambda *_a, _action=action, **_k: FakeWs(_action),
        )
        with pytest.raises(AppError) as exc_info:
            browser_login._cdp_call(
                "ws://127.0.0.1:9222/devtools/page/1",
                "Storage.getCookies",
            )
        assert exc_info.value.code == "cdp_error"


def test_p2_06_clear_cleans_keyring_and_caches_even_when_profile_busy(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    monkeypatch.delenv(config.VAULT_KEY_ENV, raising=False)
    store: dict[tuple[str, str], str] = {}

    class NativeBackend:
        __module__ = "keyring.backends.macos"

        def get_password(self, service: str, account: str) -> str | None:
            return store.get((service, account))

        def set_password(self, service: str, account: str, password: str) -> None:
            store[(service, account)] = password

        def delete_password(self, service: str, account: str) -> None:
            store.pop((service, account), None)

    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: NativeBackend())
    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_record())
    assert store

    materials = paths.materials_cache_dir
    materials.mkdir(parents=True, exist_ok=True)
    (materials / "cached.txt").write_text("x", encoding="utf-8")
    downloads = paths.cache_dir / "agent_downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    (downloads / "part.txt").write_text("x", encoding="utf-8")
    profile = paths.data_dir / "browser-profile"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_text("busy", encoding="utf-8")

    real_rmtree = shutil.rmtree

    def stubborn_rmtree(path: Any, ignore_errors: bool = False, **kwargs: Any) -> None:
        if Path(path) == profile:
            return
        real_rmtree(path, ignore_errors=ignore_errors, **kwargs)

    monkeypatch.setattr(vault_mod.shutil, "rmtree", stubborn_rmtree)
    monkeypatch.setattr(vault_mod.time, "sleep", lambda _s: None)
    with pytest.raises(AppError) as exc_info:
        vault.clear()
    assert exc_info.value.code == "browser_profile_in_use"
    assert vault.load() is None
    assert store == {}
    assert not materials.exists()
    assert not downloads.exists()


def test_p2_06_clear_unlinks_browser_profile_symlink_and_creates_private_dirs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sys.platform == "win32":
        pytest.skip("symlink test relies on POSIX symlink privileges")
    home = tmp_path / "home"
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(home))
    paths = config.resolve_paths()
    assert stat.S_IMODE(paths.data_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(paths.cache_dir.stat().st_mode) == 0o700

    vault = SessionVault(paths)
    vault.save(_record())
    external = tmp_path / "external-profile"
    external.mkdir()
    marker = external / "Cookies"
    marker.write_text("keep", encoding="utf-8")
    profile_link = paths.data_dir / "browser-profile"
    profile_link.symlink_to(external, target_is_directory=True)

    assert vault.clear() is True
    assert not profile_link.exists()
    assert not profile_link.is_symlink()
    assert marker.exists()
    assert vault.load() is None


def test_p2_09_bom_foreign_runners_io_errors_and_windows_backup_acl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    json_cfg = tmp_path / "mcp.json"
    json_cfg.write_text(
        '\ufeff{"mcpServers":{"other":{"command":"echo","args":["hi"]}}}',
        encoding="utf-8",
    )
    res = clients.connect_client("cursor", apply=True, config_path_override=json_cfg)
    assert res["applied"] is True
    parsed_json = json.loads(json_cfg.read_text(encoding="utf-8"))
    assert parsed_json["mcpServers"]["other"]["command"] == "echo"
    assert "cityu-tronclass" in parsed_json["mcpServers"]

    toml_cfg = tmp_path / "config.toml"
    toml_cfg.write_text('\ufeffmodel = "gpt-5"\napproval_policy = "untrusted"\n', encoding="utf-8")
    clients.connect_client("codex", apply=True, config_path_override=toml_cfg)
    parsed_toml = tomllib.loads(toml_cfg.read_text(encoding="utf-8"))
    assert parsed_toml["model"] == "gpt-5"
    assert parsed_toml["approval_policy"] == "untrusted"
    assert "cityu-tronclass" in parsed_toml["mcp_servers"]

    for runner in ("uvx", "uv", "pipx", "python", "python3.12"):
        cfg = tmp_path / f"{runner}-foreign.json"
        cfg.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "cityu-tronclass": {
                            "command": runner,
                            "args": ["some-other-mcp"],
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(AppError) as conflict:
            clients.connect_client("cursor", apply=True, config_path_override=cfg)
        assert conflict.value.code == "client_config_conflict"

    directory_target = tmp_path / "target-is-dir"
    directory_target.mkdir()
    with pytest.raises(AppError) as io_error:
        clients.connect_client("codex", apply=True, config_path_override=directory_target)
    assert io_error.value.code == "client_config_io_failed"

    acl_cfg = tmp_path / "acl.json"
    acl_cfg.write_text('{"mcpServers": {}}', encoding="utf-8")
    acl_calls: list[list[str]] = []
    monkeypatch.setenv("USERNAME", "tester")
    monkeypatch.setenv("USERDOMAIN", "TESTDOMAIN")
    monkeypatch.setattr(vault_mod, "_ACL_APPLIED_DIRS", set())
    monkeypatch.setattr(vault_mod.sys, "platform", "win32")
    monkeypatch.setattr(
        vault_mod.subprocess,
        "run",
        lambda cmd, **_kw: (acl_calls.append(list(cmd)), SimpleNamespace(returncode=0))[1],
    )
    clients.connect_client("cursor", apply=True, config_path_override=acl_cfg)
    assert acl_calls
    assert any("config-backups" in " ".join(call) for call in acl_calls)
    assert all(call[0] == "icacls" for call in acl_calls)
