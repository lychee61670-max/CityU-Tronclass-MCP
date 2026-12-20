"""Regression tests for Issue #13 P2-07 (vault key cache) and P2-09 (setup CSRF)."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import pytest
from cryptography.fernet import Fernet, InvalidToken

from cityu_tronclass_mcp import config, setup_web
from cityu_tronclass_mcp import vault as vault_mod
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.setup_web import CsrfTokenStore
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _record(value: str, *, hint: str = "B22****01") -> SessionRecord:
    return SessionRecord(
        cookies=[
            StoredCookie(
                name="session",
                value=value,
                domain=config.TRONCLASS_HOST,
            )
        ],
        auth_method="browser_sso",
        account_hint=hint,
    )


class _NativeKeyring:
    __module__ = "keyring.backends.macos"

    def __init__(self, value: str | None = None) -> None:
        self.value = value

    def get_password(self, _service: str, _account: str) -> str | None:
        return self.value

    def set_password(self, _service: str, _account: str, value: str) -> None:
        self.value = value

    def delete_password(self, _service: str, _account: str) -> None:
        self.value = None


def _vault_paths(tmp_path: Any, name: str = "vault-p2-07") -> config.AppPaths:
    return config.AppPaths(
        data_dir=tmp_path / f"{name}-data",
        cache_dir=tmp_path / f"{name}-cache",
    )


def test_p2_07_external_keyring_rotation_invalidates_save_key_cache(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    monkeypatch.delenv(config.VAULT_KEY_ENV, raising=False)

    first_key = Fernet.generate_key().decode("utf-8")
    rotated_key = Fernet.generate_key().decode("utf-8")
    backend = _NativeKeyring(first_key)
    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: backend)

    paths = _vault_paths(tmp_path)
    vault = SessionVault(paths)
    vault.save(_record("before-rotation", hint="OLD"))
    assert vault.load() is not None
    assert vault.status()["key_backend"] == "keyring"
    assert not paths.fallback_key_file.exists()

    # Another process rotates (replaces) the OS keyring entry. The long-lived
    # vault must not keep encrypting with its cached old key.
    backend.value = rotated_key
    vault.save(_record("after-rotation", hint="NEW"))

    raw = paths.session_file.read_bytes()
    assert Fernet(rotated_key.encode("utf-8")).decrypt(raw)
    with pytest.raises(InvalidToken):
        Fernet(first_key.encode("utf-8")).decrypt(raw)

    fresh = SessionVault(paths).load()
    assert fresh is not None
    assert fresh.account_hint == "NEW"
    assert fresh.cookies[0].value == "after-rotation"
    # The same long-lived instance must also be able to read what it just saved.
    reloaded = vault.load()
    assert reloaded is not None and reloaded.account_hint == "NEW"


def test_p2_07_runtime_keyring_disable_does_not_use_cached_key_or_record(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    monkeypatch.delenv(config.VAULT_KEY_ENV, raising=False)

    backend = _NativeKeyring(Fernet.generate_key().decode("utf-8"))
    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: backend)

    paths = _vault_paths(tmp_path, "vault-disable")
    vault = SessionVault(paths)
    vault.save(_record("original", hint="ORIGINAL"))
    before_bytes = paths.session_file.read_bytes()

    # Disable keyring in the running process: both cached-key load and save
    # must fail closed instead of silently using the stale cached key.
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", "1")
    with pytest.raises(AppError) as load_exc:
        vault.load()
    assert load_exc.value.code == "vault_keyring_unavailable"

    with pytest.raises(AppError) as save_exc:
        vault.save(_record("should-not-write", hint="BLOCKED"))
    assert save_exc.value.code == "vault_keyring_unavailable"
    assert paths.session_file.read_bytes() == before_bytes

    # Re-enabling keyring restores access to the untouched original session.
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING")
    restored = SessionVault(paths).load()
    assert restored is not None
    assert restored.account_hint == "ORIGINAL"
    assert restored.cookies[0].value == "original"


def test_p2_07_removed_or_unavailable_keyring_does_not_reuse_stale_key(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    monkeypatch.delenv(config.VAULT_KEY_ENV, raising=False)

    original_key = Fernet.generate_key().decode("utf-8")
    backend = _NativeKeyring(original_key)
    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: backend)

    paths = _vault_paths(tmp_path, "vault-removed")
    vault = SessionVault(paths)
    vault.save(_record("original", hint="KEEP"))
    before_bytes = paths.session_file.read_bytes()

    backend.value = None
    with pytest.raises(AppError) as removed_exc:
        vault.save(_record("must-not-reencrypt", hint="BAD"))
    assert removed_exc.value.code == "vault_keyring_unavailable"
    assert paths.session_file.read_bytes() == before_bytes

    backend.value = original_key
    fresh = SessionVault(paths)
    loaded = fresh.load()
    assert loaded is not None and loaded.account_hint == "KEEP"

    def broken_get_password(_service: str, _account: str) -> str | None:
        raise RuntimeError("keyring locked")

    monkeypatch.setattr(_NativeKeyring, "get_password", broken_get_password)
    with pytest.raises(AppError) as locked_load:
        fresh.load()
    assert locked_load.value.code == "vault_keyring_unavailable"
    with pytest.raises(AppError) as locked_save:
        fresh.save(_record("must-not-write", hint="BAD"))
    assert locked_save.value.code == "vault_keyring_unavailable"
    assert paths.session_file.read_bytes() == before_bytes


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


def _start_setup_server(
    *,
    vault: Any,
    csrf_store: CsrfTokenStore | None = None,
) -> tuple[Any, threading.Thread, str, urllib.request.OpenerDirector]:
    server = setup_web._make_setup_server(
        vault=vault,
        port=0,
        csrf_store=csrf_store,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return server, thread, base, opener


def _stop_setup_server(server: Any, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5.0)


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


def _post_with_csrf(
    opener: urllib.request.OpenerDirector,
    base: str,
    setup_token: str,
    path: str,
    csrf: str,
) -> tuple[int, dict[str, Any]]:
    status, _headers, raw = _request(
        opener,
        base + path,
        method="POST",
        data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
        headers={
            "Origin": base,
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Setup-Token": setup_token,
        },
    )
    return status, json.loads(raw.decode("utf-8"))


def test_p2_09_csrf_store_clear_revokes_every_issued_token() -> None:
    now = [0.0]
    store = CsrfTokenStore(ttl_seconds=600.0, max_tokens=8, clock=lambda: now[0])
    first = store.issue()
    second = store.issue()
    assert store.validate(first)
    assert store.validate(second)

    store.clear()
    assert not store.validate(first)
    assert not store.validate(second)
    store.clear()  # idempotent

    fresh = store.issue()
    assert store.validate(fresh)


def test_p2_09_logout_revokes_all_csrf_tokens_and_blocks_replay(
    isolated_env: Any,
) -> None:
    vault = SessionVault(config.resolve_paths())
    vault.save(_record("setup-session"))
    store = CsrfTokenStore(ttl_seconds=600.0)
    server, thread, base, opener = _start_setup_server(vault=vault, csrf_store=store)
    try:
        auth_status, auth_payload = _session_auth(opener, base, server.setup_token)
        assert auth_status == 200
        csrf_one = auth_payload["csrf_token"]
        auth_status, auth_payload = _session_auth(opener, base, server.setup_token)
        assert auth_status == 200
        csrf_two = auth_payload["csrf_token"]
        assert csrf_one and csrf_two and csrf_one != csrf_two

        logout_status, logout_payload = _post_with_csrf(
            opener,
            base,
            server.setup_token,
            "/api/logout",
            csrf_one,
        )
        assert logout_status == 200
        assert logout_payload["ok"] is True
        assert logout_payload["status"]["logged_in"] is False
        assert vault.load() is None
        assert not vault.paths.session_file.exists()
        assert not store.validate(csrf_one)
        assert not store.validate(csrf_two)

        # Replaying either pre-logout token must be rejected by CSRF validation.
        for replayed in (csrf_one, csrf_two):
            status, payload = _post_with_csrf(
                opener,
                base,
                server.setup_token,
                "/api/verify",
                replayed,
            )
            assert status == 403
            assert payload["ok"] is False
            assert payload["error"]["code"] == "csrf_invalid"
            assert "#token=" in payload["error"]["message"]
            assert "請重新整理頁面" not in payload["error"]["message"]
        assert not vault.paths.session_file.exists()
    finally:
        _stop_setup_server(server, thread)


def test_p2_09_expired_csrf_returns_terminal_link_guidance(
    isolated_env: Any,
) -> None:
    now = [100.0]
    store = CsrfTokenStore(ttl_seconds=1.0, clock=lambda: now[0])
    vault = SessionVault(config.resolve_paths())
    server, thread, base, opener = _start_setup_server(vault=vault, csrf_store=store)
    try:
        auth_status, auth_payload = _session_auth(opener, base, server.setup_token)
        assert auth_status == 200
        expired_csrf = auth_payload["csrf_token"]
        assert store.validate(expired_csrf)

        now[0] += 2.0
        assert not store.validate(expired_csrf)

        status, payload = _post_with_csrf(
            opener,
            base,
            server.setup_token,
            "/api/verify",
            expired_csrf,
        )
        assert status == 403
        assert payload["error"]["code"] == "csrf_invalid"
        message = payload["error"]["message"]
        assert "CSRF" in message
        assert "#token=" in message
        assert "終端機" in message
        assert "請重新整理頁面" not in message

        # Reopening the terminal #token=... link triggers a fresh session-auth
        # handshake, which issues a new usable CSRF token.
        auth_status, fresh_payload = _session_auth(opener, base, server.setup_token)
        assert auth_status == 200
        fresh_csrf = fresh_payload["csrf_token"]
        assert fresh_csrf != expired_csrf
        logout_status, logout_payload = _post_with_csrf(
            opener,
            base,
            server.setup_token,
            "/api/logout",
            fresh_csrf,
        )
        assert logout_status == 200
        assert logout_payload["ok"] is True
    finally:
        _stop_setup_server(server, thread)


def test_p2_09_rendered_page_locks_controls_and_guides_reopen_link() -> None:
    html = setup_web._render_page(
        csrf_token="",
        status={"logged_in": False},
        csp_nonce="n",
    )
    assert "請重新整理頁面" not in html
    assert "請重新整理" not in html
    assert "請重新開啟終端機列印的 #token=... 設定連結。" in html
    assert "已清除本地加密會話與金鑰。" in html
    assert "以繼續使用設定頁" in html
    assert "lockSetupActions" in html
    assert "button, input, textarea" in html
    assert "el.disabled = true;" in html
    assert "SETUP_LOCKED = true;" in html
    assert "csrf_invalid" in html
    assert "history.replaceState" in html
    assert html.count("if (!SETUP_LOCKED) btn.disabled = false;") == 2
    assert 'SETUP_TOKEN = "";' in html
    assert 'CSRF_TOKEN = "";' in html
