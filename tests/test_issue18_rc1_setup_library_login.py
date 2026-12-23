"""Cross-layer regressions for Issue #18 RC-1 (Setup web library login)."""

from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cityu_tronclass_mcp import config, library_login, setup_web
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
)


class _FakeProc:
    pid = 731001

    def poll(self) -> None:
        return None


def _seed_record(account_key: str) -> SessionRecord:
    return SessionRecord(
        cookies=[
            StoredCookie(
                name="session",
                value="tronclass-existing-session",
                domain=config.TRONCLASS_HOST,
            ),
            StoredCookie(
                name="URP_SESSION",
                value="urp-existing-session",
                domain=config.URP_HOST,
            ),
        ],
        auth_method="browser_sso",
        account_hint="B22****99",
        account_key=account_key,
        tronclass_lineage_id="tc-lineage-existing",
    )


def _patch_library_browser_primitives(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reader_id: str,
    on_terminate: Any | None = None,
) -> None:
    """Stub only browser/CDP/Primo-online primitives; keep real login + commit code."""
    monkeypatch.delenv(config.EPHEMERAL_ENV, raising=False)
    profile_dir = config.resolve_paths().data_dir / "browser-profile"

    def fake_prepare(
        *,
        ephemeral: bool | None = None,
        paths: Any = None,
    ) -> tuple[Path, bool]:
        del ephemeral, paths
        return profile_dir, False

    def fake_verify(cookies: list[StoredCookie]) -> bool:
        library_login._remember_primo_identity(cookies, reader_id)
        return True

    monkeypatch.setattr(
        library_login,
        "find_system_browser",
        lambda _override="": Path("/fake/browser"),
    )
    monkeypatch.setattr(library_login, "_pick_free_port", lambda: 9561)
    monkeypatch.setattr(library_login, "_prepare_browser_profile", fake_prepare)
    monkeypatch.setattr(
        library_login,
        "subprocess",
        SimpleNamespace(
            DEVNULL=subprocess.DEVNULL,
            Popen=lambda *_args, **_kwargs: _FakeProc(),
        ),
    )
    monkeypatch.setattr(
        library_login,
        "_list_cdp_pages",
        lambda _port: [
            {
                "url": f"https://{config.PRIMO_HOST}/discovery/account?vid={config.PRIMO_VID}",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9561/devtools/page/PRIMO",
            }
        ],
    )
    monkeypatch.setattr(library_login, "_get_cdp_browser_ws", lambda _port: "")
    monkeypatch.setattr(
        library_login,
        "_cdp_get_cookies",
        lambda _ws: [
            {
                "name": "JSESSIONID",
                "value": "primo-session-value",
                "domain": config.PRIMO_HOST,
                "path": "/",
            }
        ],
    )
    monkeypatch.setattr(library_login, "_verify_primo_cookies", fake_verify)
    monkeypatch.setattr(library_login, "_cdp_close_browser", lambda *_args: None)
    monkeypatch.setattr(
        library_login,
        "_terminate_browser_tree",
        on_terminate or (lambda _proc: None),
    )
    monkeypatch.setattr(library_login, "_cleanup_temp_dir", lambda _path: None)


def _start_setup_server(
    vault: SessionVault,
) -> tuple[Any, threading.Thread, str, urllib.request.OpenerDirector]:
    server = setup_web._make_setup_server(vault=vault, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return server, thread, base, opener


def _stop_setup_server(server: Any, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=5.0)


def _post_form(
    opener: urllib.request.OpenerDirector,
    url: str,
    *,
    base: str,
    setup_token: str,
    csrf: str,
    timeout: float = 8.0,
) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(
        url,
        data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
        headers={
            "Origin": base,
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Setup-Token": setup_token,
        },
        method="POST",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def _setup_csrf(
    opener: urllib.request.OpenerDirector,
    base: str,
    setup_token: str,
) -> str:
    request = urllib.request.Request(
        base + "/api/session-auth",
        data=b"",
        headers={"Origin": base, "X-Setup-Token": setup_token},
        method="POST",
    )
    with opener.open(request, timeout=5.0) as response:
        payload = json.loads(response.read().decode("utf-8"))
    assert payload["ok"] is True
    return str(payload["csrf_token"])


def test_issue18_rc1_setup_library_login_commits_to_real_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader_id = "B22000099"
    account_key = account_key_from_identifier(reader_id)
    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_seed_record(account_key))
    expected_epoch = vault.logout_epoch()
    seen_expected_epochs: list[str | None] = []
    original_merge_and_save = vault.merge_and_save

    def recording_merge_and_save(
        merger: Any,
        *,
        expected_logout_epoch: str | None = None,
    ) -> SessionRecord:
        seen_expected_epochs.append(expected_logout_epoch)
        return original_merge_and_save(
            merger,
            expected_logout_epoch=expected_logout_epoch,
        )

    monkeypatch.setattr(vault, "merge_and_save", recording_merge_and_save)
    _patch_library_browser_primitives(monkeypatch, reader_id=reader_id)

    server, thread, base, opener = _start_setup_server(vault)
    try:
        csrf = _setup_csrf(opener, base, server.setup_token)
        status, payload = _post_form(
            opener,
            base + "/api/login-library",
            base=base,
            setup_token=server.setup_token,
            csrf=csrf,
        )
    finally:
        _stop_setup_server(server, thread)

    assert status == 200, payload
    assert payload["ok"] is True
    assert payload["status"]["library_session"] is True
    assert payload["status"]["tronclass_session"] is True
    assert payload["status"]["urp_session"] is True
    assert seen_expected_epochs == [expected_epoch]

    reloaded = SessionVault(paths).load()
    assert reloaded is not None
    by_domain = {
        (cookie.domain or "").lstrip(".").lower(): cookie.value
        for cookie in reloaded.cookies
    }
    assert by_domain[config.TRONCLASS_HOST] == "tronclass-existing-session"
    assert by_domain[config.URP_HOST] == "urp-existing-session"
    assert by_domain[config.PRIMO_HOST] == "primo-session-value"
    assert reloaded.account_key == account_key
    assert reloaded.library_account_key == account_key
    assert reloaded.tronclass_lineage_id == "tc-lineage-existing"
    assert reloaded.library_lineage_id


def test_issue18_rc1_logout_during_setup_library_login_is_no_deadlock_and_not_resurrected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader_id = "B22000099"
    account_key = account_key_from_identifier(reader_id)
    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_seed_record(account_key))

    cleanup_entered = threading.Event()
    release_cleanup = threading.Event()

    def blocking_terminate(_proc: object) -> None:
        cleanup_entered.set()
        assert release_cleanup.wait(timeout=5.0)

    _patch_library_browser_primitives(
        monkeypatch,
        reader_id=reader_id,
        on_terminate=blocking_terminate,
    )

    clear_entered = threading.Event()
    original_clear = vault.clear

    def recording_clear(*args: Any, **kwargs: Any) -> bool:
        clear_entered.set()
        return original_clear(*args, **kwargs)

    monkeypatch.setattr(vault, "clear", recording_clear)

    server, thread, base, opener = _start_setup_server(vault)
    try:
        csrf = _setup_csrf(opener, base, server.setup_token)
        login_result: dict[str, Any] = {}
        logout_result: dict[str, Any] = {}

        def run_login() -> None:
            status, payload = _post_form(
                opener,
                base + "/api/login-library",
                base=base,
                setup_token=server.setup_token,
                csrf=csrf,
            )
            login_result["status"] = status
            login_result["payload"] = payload

        login_worker = threading.Thread(target=run_login, daemon=True)
        login_worker.start()
        assert cleanup_entered.wait(timeout=5.0)

        def run_logout() -> None:
            status, payload = _post_form(
                opener,
                base + "/api/logout",
                base=base,
                setup_token=server.setup_token,
                csrf=csrf,
            )
            logout_result["status"] = status
            logout_result["payload"] = payload

        logout_worker = threading.Thread(target=run_logout, daemon=True)
        logout_worker.start()
        assert clear_entered.wait(timeout=5.0)
        time.sleep(0.15)
        assert logout_worker.is_alive(), "logout should wait for the active browser profile lock"

        release_cleanup.set()
        logout_worker.join(timeout=5.0)
        login_worker.join(timeout=5.0)
    finally:
        release_cleanup.set()
        _stop_setup_server(server, thread)

    assert not logout_worker.is_alive(), "logout deadlocked with login"
    assert not login_worker.is_alive(), "login deadlocked with logout"
    assert logout_result["status"] == 200
    assert logout_result["payload"]["status"]["logged_in"] is False
    assert login_result["status"] == 400
    assert login_result["payload"]["error"]["code"] == "login_superseded"
    assert not paths.session_file.exists()
    assert SessionVault(paths).load() is None


def test_issue18_rc1_corrupted_session_is_not_silently_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader_id = "B22000099"
    account_key = account_key_from_identifier(reader_id)
    paths = config.resolve_paths()
    seed_vault = SessionVault(paths)
    seed_vault.save(_seed_record(account_key))
    corrupt_bytes = b"corrupted-session-enc-not-a-fernet-token"
    paths.session_file.write_bytes(corrupt_bytes)
    vault = SessionVault(paths)
    _patch_library_browser_primitives(monkeypatch, reader_id=reader_id)

    server, thread, base, opener = _start_setup_server(vault)
    try:
        csrf = _setup_csrf(opener, base, server.setup_token)
        status, payload = _post_form(
            opener,
            base + "/api/login-library",
            base=base,
            setup_token=server.setup_token,
            csrf=csrf,
        )
    finally:
        _stop_setup_server(server, thread)

    assert status == 400, payload
    assert payload["ok"] is False
    assert payload["error"]["code"] == "vault_corrupted"
    assert paths.session_file.read_bytes() == corrupt_bytes
