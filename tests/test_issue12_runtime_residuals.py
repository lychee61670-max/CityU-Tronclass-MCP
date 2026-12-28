"""Runtime residual regression tests for Issue #12 P1-5, P1-13, P2-5, and P2-6."""

from __future__ import annotations

import json
import re
import stat
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cityu_tronclass_mcp import clients, config, download_links, setup_web
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    _cross_process_lock,
)


def _record(value: str = "old") -> SessionRecord:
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


def _seed_vault(base: Path, value: str = "old") -> tuple[SessionVault, config.AppPaths]:
    paths = config.AppPaths(data_dir=base / "data", cache_dir=base / "cache")
    vault = SessionVault(paths)
    vault.save(_record(value))
    return vault, paths


def test_p1_5_merge_and_save_only_treats_absent_session_as_empty(
    tmp_path: Path,
) -> None:
    empty_paths = config.AppPaths(data_dir=tmp_path / "empty" / "data", cache_dir=tmp_path / "empty" / "cache")
    empty_vault = SessionVault(empty_paths)
    merged = empty_vault.merge_and_save(lambda existing: _record("created") if existing is None else existing)
    assert merged.cookies[0].value == "created"
    assert SessionVault(empty_paths).load().cookies[0].value == "created"  # type: ignore[union-attr]

    missing_vault, missing_paths = _seed_vault(tmp_path / "missing-key")
    before_missing = missing_paths.session_file.read_bytes()
    missing_paths.fallback_key_file.unlink()
    with pytest.raises(AppError) as missing_err:
        missing_vault.merge_and_save(lambda _existing: _record("must-not-overwrite"))
    assert missing_err.value.code == "vault_key_missing"
    assert missing_paths.session_file.read_bytes() == before_missing

    corrupt_vault, corrupt_paths = _seed_vault(tmp_path / "corrupt-session")
    corrupt_bytes = b"not-a-valid-fernet-token"
    corrupt_paths.session_file.write_bytes(corrupt_bytes)
    with pytest.raises(AppError) as corrupt_err:
        corrupt_vault.merge_and_save(lambda _existing: _record("must-not-overwrite"))
    assert corrupt_err.value.code == "vault_corrupted"
    assert corrupt_paths.session_file.read_bytes() == corrupt_bytes

    meta_vault, meta_paths = _seed_vault(tmp_path / "corrupt-meta")
    before_meta = meta_paths.session_file.read_bytes()
    (meta_paths.data_dir / "vault.meta.json").write_text("{broken-json", encoding="utf-8")
    with pytest.raises(AppError) as meta_err:
        meta_vault.merge_and_save(lambda _existing: _record("must-not-overwrite"))
    assert meta_err.value.code == "vault_corrupted"
    assert meta_paths.session_file.read_bytes() == before_meta


def test_p1_5_clear_acquires_browser_profile_lock_first(
    isolated_env: Path,
) -> None:
    paths = config.resolve_paths()
    vault = SessionVault(paths)
    vault.save(_record())
    profile = paths.data_dir / "browser-profile"
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_text("browser profile", encoding="utf-8")
    lock_path = paths.data_dir / ".browser-profile.lock"

    held = threading.Event()
    release = threading.Event()
    clear_started = threading.Event()
    clear_done = threading.Event()
    result: dict[str, Any] = {}

    def hold_profile_lock() -> None:
        with _cross_process_lock(lock_path):
            held.set()
            release.wait(timeout=5.0)

    def clear_vault() -> None:
        clear_started.set()
        try:
            result["cleared"] = vault.clear()
        except BaseException as exc:  # noqa: BLE001
            result["error"] = exc
        finally:
            clear_done.set()

    holder = threading.Thread(target=hold_profile_lock, daemon=True)
    holder.start()
    assert held.wait(timeout=5.0)
    clearer = threading.Thread(target=clear_vault, daemon=True)
    clearer.start()
    try:
        assert clear_started.wait(timeout=5.0)
        assert not clear_done.wait(timeout=0.25)
        assert paths.session_file.exists()
        assert profile.exists()
        release.set()
        assert clear_done.wait(timeout=5.0)
    finally:
        release.set()
        holder.join(timeout=5.0)
        clearer.join(timeout=5.0)

    assert "error" not in result
    assert result["cleared"] is True
    assert not paths.session_file.exists()
    assert not profile.exists()


def test_p1_5_merge_and_save_rejects_login_after_logout_epoch_changes(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    vault.save(_record())
    epoch_before_logout = vault.logout_epoch()

    vault.clear()

    with pytest.raises(AppError) as exc_info:
        vault.merge_and_save(
            lambda _existing: _record("late-login"),
            expected_logout_epoch=epoch_before_logout,
        )
    assert exc_info.value.code == "login_superseded"
    assert not config.resolve_paths().session_file.exists()


def test_p1_5_windows_cache_dir_acl_and_posix_private_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_applied = set(config._ACL_APPLIED_DIRS)
    real_platform = sys.platform
    try:
        with monkeypatch.context() as m:
            m.setattr(config.sys, "platform", "win32")
            m.setenv("USERNAME", "tester")
            m.setenv("USERDOMAIN", "TESTDOMAIN")
            acl_calls: list[list[str]] = []

            def fake_run(cmd: list[str], **_kwargs: Any) -> SimpleNamespace:
                acl_calls.append(list(cmd))
                return SimpleNamespace(returncode=0)

            m.setattr(config.subprocess, "run", fake_run)
            config._ACL_APPLIED_DIRS.clear()
            paths = config.resolve_paths()

            assert len(acl_calls) == 2
            targets = {Path(call[1]) for call in acl_calls}
            assert targets == {paths.data_dir.resolve(), paths.cache_dir.resolve()}
            for call in acl_calls:
                assert call[0] == "icacls"
                assert "/inheritance:r" in call
                assert "/grant:r" in call
                assert "TESTDOMAIN\\tester:(OI)(CI)(F)" in call

            # Vault reuses the cached owner-only ACL for the data directory instead of reapplying it.
            SessionVault(paths)._ensure_secure_data_dir()
            assert len(acl_calls) == 2
    finally:
        config._ACL_APPLIED_DIRS.clear()
        config._ACL_APPLIED_DIRS.update(original_applied)

    if real_platform != "win32":
        posix_home = tmp_path / "posix-home"
        monkeypatch.setenv("CITYU_TRONCLASS_MCP_HOME", str(posix_home))
        posix_paths = config.resolve_paths()
        assert stat.S_IMODE(posix_paths.data_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(posix_paths.cache_dir.stat().st_mode) == 0o700


def test_p1_13_docker_and_podman_existing_configs_always_conflict(tmp_path: Path) -> None:
    for launcher in ("docker", "podman"):
        cfg = tmp_path / f"{launcher}.json"
        original = json.dumps(
            {
                "mcpServers": {
                    "cityu-tronclass": {
                        "command": launcher,
                        "args": [
                            "run",
                            "--rm",
                            "cityu-tronclass-mcp:0.9.4.4",
                            "serve",
                        ],
                    }
                }
            },
            indent=2,
        )
        cfg.write_text(original, encoding="utf-8")
        with pytest.raises(AppError) as exc_info:
            clients.connect_client("cursor", apply=True, config_path_override=cfg)
        assert exc_info.value.code == "client_config_conflict"
        assert cfg.read_text(encoding="utf-8") == original

    codex_cfg = tmp_path / "config.toml"
    original_toml = (
        "[mcp_servers.cityu-tronclass]\n"
        'command = "docker"\n'
        'args = ["run", "--rm", "cityu-tronclass-mcp:0.9.4.4", "serve"]\n'
    )
    codex_cfg.write_text(original_toml, encoding="utf-8")
    with pytest.raises(AppError) as codex_exc:
        clients.connect_client("codex", apply=True, config_path_override=codex_cfg)
    assert codex_exc.value.code == "client_config_conflict"
    assert codex_cfg.read_text(encoding="utf-8") == original_toml


def test_p1_13_merge_serve_args_uses_last_serve_and_preserves_custom_flags(tmp_path: Path) -> None:
    assert clients._merge_serve_args(
        ["serve"],
        [
            "-m",
            "cityu_tronclass_mcp",
            "serve",
            "--profile",
            "minimal",
            "serve",
            "--host",
            "127.0.0.1",
            "--allowed-hosts",
            "mcp.example.com",
        ],
    ) == ["serve", "--host", "127.0.0.1", "--allowed-hosts", "mcp.example.com"]
    assert clients._merge_serve_args(["serve"], ["serve", "--profile", "minimal"]) == [
        "serve",
        "--profile",
        "minimal",
    ]

    cfg = tmp_path / "cursor.json"
    cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cityu-tronclass": {
                        "command": sys.executable,
                        "args": [
                            "-m",
                            "cityu_tronclass_mcp",
                            "serve",
                            "--profile",
                            "minimal",
                            "serve",
                            "--host",
                            "127.0.0.1",
                        ],
                        "env": {"KEEP_ME": "1"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    clients.connect_client("cursor", apply=True, config_path_override=cfg)
    updated = json.loads(cfg.read_text(encoding="utf-8"))["mcpServers"]["cityu-tronclass"]
    assert updated["args"].count("serve") == 1
    assert updated["args"][-2:] == ["--host", "127.0.0.1"]
    assert "--profile" not in updated["args"]
    assert updated["env"] == {"KEEP_ME": "1"}


def _js_function_body(html: str, name: str) -> str:
    match = re.search(rf"async function {name}\(e\) \{{\n(.*?)\n    \}}", html, re.DOTALL)
    assert match is not None, f"{name} not found in rendered setup page"
    return match.group(1)


def test_p2_5_setup_page_shows_three_session_states_and_clears_forms_in_finally() -> None:
    html = setup_web._render_page(
        csrf_token="csrf-test-token",
        status={
            "logged_in": False,
            "tronclass_session": False,
            "urp_session": False,
            "library_session": True,
            "account_hint": "B22****01",
        },
        csp_nonce="nonce-test-token",
    )

    # CSP nonce and CSRF token plumbing remain intact.
    assert '<script nonce="nonce-test-token">' in html
    assert 'const CSRF = "csrf-test-token";' in html

    # Library-only sessions are distinguishable instead of a generic "not logged in".
    assert 'id="status-badge" class="badge ok">有本機會話' in html
    assert 'id="tronclass-badge" class="badge warn">TronClass：未登入' in html
    assert 'id="urp-badge" class="badge warn">URP：未登入' in html
    assert 'id="library-badge" class="badge ok">圖書館：本機已儲存' in html

    refresh_start = html.index("function refreshMeta(st)")
    refresh_end = html.index("async function postForm")
    refresh_js = html[refresh_start:refresh_end]
    for expected in (
        "tronclass_session",
        "urp_session",
        "library_session",
        "tronclass-badge",
        "urp-badge",
        "library-badge",
        "const anyActive = tronclassActive || urpActive || libraryActive;",
    ):
        assert expected in refresh_js

    password_body = _js_function_body(html, "submitPassword")
    assert password_body.index("try {") < password_body.index("finally {")
    assert "catch (err)" in password_body
    assert 'document.getElementById("password").value = "";' in password_body[password_body.index("finally {") :]

    cookie_body = _js_function_body(html, "submitCookie")
    assert cookie_body.index("try {") < cookie_body.index("finally {")
    assert "catch (err)" in cookie_body
    assert 'document.getElementById("cookie_header").value = "";' in cookie_body[
        cookie_body.index("finally {") :
    ]


def test_p2_5_logout_session_js_checks_all_session_flags() -> None:
    html = setup_web._render_page(
        csrf_token="csrf-test-token",
        status={"logged_in": False, "library_session": True},
        csp_nonce="nonce-test-token",
    )
    match = re.search(
        r"async function logoutSession\(\) \{\n(.*?)\n    \}",
        html,
        re.DOTALL,
    )
    assert match is not None
    body = match.group(1)
    for expected in (
        "res.status.logged_in",
        "res.status.tronclass_session",
        "res.status.urp_session",
        "res.status.library_session",
        "const anyActive",
    ):
        assert expected in body


def test_p2_5_failed_logout_does_not_invalidate_csrf_or_epoch(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.parse
    import urllib.request
    from urllib.error import HTTPError

    vault = SessionVault(config.resolve_paths())
    vault.save(_record())

    def failing_clear(**_kwargs: Any) -> bool:
        raise AppError("browser_profile_in_use", "瀏覽器配置仍被佔用。")

    monkeypatch.setattr(vault, "clear", failing_clear)
    srv = setup_web._make_setup_server(vault=vault, auth=object(), port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        auth_req = urllib.request.Request(
            base + "/api/session-auth",
            data=b"",
            headers={"Origin": base, "X-Setup-Token": srv.setup_token},
            method="POST",
        )
        with opener.open(auth_req, timeout=5.0) as resp:
            csrf = json.loads(resp.read().decode("utf-8"))["csrf_token"]

        def post_logout() -> tuple[int, dict[str, Any]]:
            req = urllib.request.Request(
                base + "/api/logout",
                data=urllib.parse.urlencode({"csrf_token": csrf}).encode("utf-8"),
                headers={
                    "Origin": base,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Setup-Token": srv.setup_token,
                },
                method="POST",
            )
            try:
                with opener.open(req, timeout=5.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        second_status = None
        first_code, first_payload = post_logout()
        second_code, second_payload = post_logout()
        second_status = second_code
        assert first_code == 400
        assert first_payload["error"]["code"] == "browser_profile_in_use"
        assert first_payload["status"]["logged_in"] is True
        assert second_status == 400
        assert second_payload["error"]["code"] == "browser_profile_in_use"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5.0)


def test_p2_6_download_server_thread_uses_fast_shutdown_poll_interval(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_server_cls = download_links.ThreadingHTTPServer
    seen_intervals: list[float] = []
    started = threading.Event()

    class RecordingServer(real_server_cls):  # type: ignore[valid-type, misc]
        def serve_forever(self, poll_interval: float = 0.5) -> None:
            seen_intervals.append(poll_interval)
            started.set()
            super().serve_forever(poll_interval=poll_interval)

    monkeypatch.setattr(download_links, "ThreadingHTTPServer", RecordingServer)
    broker = download_links.DownloadLinkBroker(
        SessionVault(config.resolve_paths()),
        http_client=object(),
        tronclass=object(),
        cache_dir=config.resolve_paths().cache_dir,
        allow_local_server=True,
    )
    try:
        broker._ensure_base_url()
        assert started.wait(timeout=5.0)
        assert seen_intervals == [0.05]
        started_at = time.monotonic()
        broker.close()
        assert time.monotonic() - started_at < 1.0
    finally:
        broker.close()
