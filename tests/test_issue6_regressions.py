"""Regression tests for GitHub Issue #6 (v0.7.0 hardening)."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import materials, setup_web
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.download_links import AGENT_ORPHAN_UPLOAD_RE, DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.setup_web import CsrfTokenStore, LoginAttemptLimiter, _make_setup_server
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault(vault: SessionVault) -> None:
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )


def test_csrf_token_store_rotates_has_ttl_and_bounds_size() -> None:
    now = [0.0]
    store = CsrfTokenStore(ttl_seconds=600.0, max_tokens=2, clock=lambda: now[0])
    first = store.issue()
    second = store.issue()
    assert first != second
    assert store.validate(first)
    assert store.validate(second)
    assert not store.validate("not-a-real-token")

    third = store.issue()
    assert not store.validate(first)  # oldest token evicted when max_tokens=2
    assert store.validate(second)
    assert store.validate(third)

    now[0] = 601.0
    assert not store.validate(second)
    assert not store.validate(third)


def test_login_attempt_limiter_locks_after_failures_and_recovers() -> None:
    now = [0.0]
    limiter = LoginAttemptLimiter(max_failures=5, lockout_seconds=60.0, clock=lambda: now[0])
    for _ in range(5):
        limiter.check()
        limiter.record_failure()
    assert limiter.retry_after_seconds() == 60
    with pytest.raises(AppError) as blocked:
        limiter.check()
    assert blocked.value.code == "too_many_attempts"

    now[0] = 61.0
    limiter.check()
    limiter.record_success()
    assert limiter.retry_after_seconds() == 0


def test_setup_server_rotates_csrf_and_limits_password_failures(isolated_env: Path) -> None:
    class FakeVault:
        def __init__(self) -> None:
            self.saved: list[object] = []

        def status(self, *, include_local_path: bool = False) -> dict[str, object]:
            return {"logged_in": bool(self.saved), "include_local_path": include_local_path}

        def save(self, record: object) -> None:
            self.saved.append(record)

        def clear(self) -> bool:
            self.saved.clear()
            return True

    class FakeAuth:
        def __init__(self, limiter: LoginAttemptLimiter) -> None:
            self.calls = 0
            self.limiter = limiter

        def login_with_password(self, username: str, password: str) -> object:
            self.limiter.check()
            self.calls += 1
            if password == "correct-password":
                self.limiter.record_success()
                return SessionRecord(
                    auth_method="keycloak_cas",
                    cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
                )
            self.limiter.record_failure()
            raise AppError("invalid_credentials", "帳號或密碼錯誤。")

        def import_cookie_header(self, cookie_header: str, *, verify: bool = True) -> object:
            raise AssertionError("not used")

        def login_retry_after_seconds(self) -> int:
            return self.limiter.retry_after_seconds()

    now = [0.0]
    vault = FakeVault()
    csrf_store = CsrfTokenStore(ttl_seconds=600.0, clock=lambda: now[0])
    limiter = LoginAttemptLimiter(max_failures=5, lockout_seconds=60.0, clock=lambda: now[0])
    auth = FakeAuth(limiter)
    server = _make_setup_server(
        vault=vault,  # type: ignore[arg-type]
        auth=auth,  # type: ignore[arg-type]
        port=0,
        csrf_store=csrf_store,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def get_csrf() -> str:
        request = urllib.request.Request(
            base + "/api/session-auth",
            data=b"",
            headers={
                "Origin": base,
                "X-Setup-Token": server.setup_token,  # type: ignore[attr-defined]
            },
            method="POST",
        )
        with opener.open(request, timeout=5.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
        assert payload["ok"] is True
        return str(payload["csrf_token"])

    def post_login(token: str, password: str) -> tuple[int, dict[str, object]]:
        body = urllib.parse.urlencode(
            {
                "csrf_token": token,
                "username": "B22000000",
                "password": password,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            base + "/api/login",
            data=body,
            headers={
                "Origin": base,
                "Content-Type": "application/x-www-form-urlencoded",
                "X-Setup-Token": server.setup_token,  # type: ignore[attr-defined]
            },
            method="POST",
        )
        try:
            with opener.open(request, timeout=5.0) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    try:
        first_csrf = get_csrf()
        second_csrf = get_csrf()
        assert first_csrf != second_csrf

        status, payload = post_login("wrong-csrf", "bad")
        assert status == 403
        assert "CSRF" in str(payload)

        for _ in range(5):
            status, payload = post_login(second_csrf, "wrong")
            assert status == 400
            assert payload["error"]["code"] == "invalid_credentials"  # type: ignore[index]
        assert auth.calls == 5

        status, payload = post_login(second_csrf, "wrong")
        assert status == 429
        assert payload["error"]["code"] == "too_many_attempts"  # type: ignore[index]
        assert auth.calls == 5

        now[0] = 61.0
        status, payload = post_login(second_csrf, "correct-password")
        assert status == 200
        assert payload["ok"] is True
        assert auth.calls == 6
        assert vault.saved
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


def test_local_download_server_rate_limits_and_recovers(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)
    now = [0.0]
    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=resolve_paths().cache_dir,
        allow_local_server=True,
        local_max_requests=2,
        local_rate_window_seconds=10.0,
        local_rate_clock=lambda: now[0],
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request_status(url: str) -> int:
        try:
            with opener.open(url, timeout=5.0) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    try:
        base = broker._ensure_base_url()
        url = f"{base}/downloads/{'x' * 43}"
        assert request_status(url) == 404
        assert request_status(url) == 404

        dropped = False
        try:
            opener.open(url, timeout=5.0)
        except urllib.error.HTTPError:
            dropped = False
        except (urllib.error.URLError, OSError):
            dropped = True
        assert dropped is True

        now[0] = 10.1
        assert request_status(url) == 404
    finally:
        broker.close()


def test_material_cache_purge_skips_busy_upload_and_rechecks(isolated_env: Path) -> None:
    target = resolve_paths().materials_cache_dir
    target.mkdir(parents=True, exist_ok=True)
    cached = target / "upload_7.txt"
    cached.write_text("fresh content", encoding="utf-8")
    meta = target / "upload_7.meta.json"
    meta.write_text(
        json.dumps({"cached_file": cached.name, "extracted_file": "", "cached_at": 0}),
        encoding="utf-8",
    )
    orphan = target / ".upload_7_old.download"
    orphan.write_bytes(b"stale")
    stale_time = time.time() - (materials.ORPHAN_DOWNLOAD_MAX_AGE_SECONDS + 60)
    os.utime(orphan, (stale_time, stale_time))

    lock = materials._get_upload_lock(target, 7)
    lock.acquire()
    worker = threading.Thread(
        target=lambda: materials.purge_expired_material_cache(target, 3600),
        daemon=True,
    )
    worker.start()
    try:
        worker.join(timeout=2.0)
        assert not worker.is_alive()
        assert orphan.exists()
        assert cached.exists()
        # Simulate the writer refreshing the cache before the next cleanup pass.
        meta.write_text(
            json.dumps({"cached_file": cached.name, "extracted_file": "", "cached_at": time.time()}),
            encoding="utf-8",
        )
    finally:
        lock.release()
    assert materials.purge_expired_material_cache(target, 3600) == 1
    assert not orphan.exists()
    assert cached.exists()
    assert meta.exists()


def test_agent_orphan_purge_skips_busy_upload(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)
    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=resolve_paths().cache_dir,
        allow_local_server=True,
    )
    broker.cache_dir.mkdir(parents=True, exist_ok=True)
    orphan = broker.cache_dir / ".agent_7_old.part"
    orphan.write_bytes(b"stale")
    stale_time = time.time() - 3600
    os.utime(orphan, (stale_time, stale_time))

    lock = materials._get_upload_lock(broker.cache_dir, 7)
    lock.acquire()
    worker = threading.Thread(target=broker._purge_orphan_downloads, daemon=True)
    worker.start()
    try:
        worker.join(timeout=2.0)
        assert not worker.is_alive()
        assert orphan.exists()
    finally:
        lock.release()
    broker._purge_orphan_downloads()
    assert not orphan.exists()


def test_agent_orphan_regex_matches_generated_staging_name(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    vault = SessionVault(resolve_paths())

    def fake_download(vault, upload_id, staged_path, **kwargs):  # type: ignore[no-untyped-def]
        staged_path.write_bytes(b"ok")
        return "notes.txt", {}, "https://tronclass.cityu.edu.mo/api/uploads/7/blob"

    monkeypatch.setattr(materials, "_download_upload_to_staged_path", fake_download)
    staged_path, filename = materials.download_upload_to_temp(vault, 7, tmp_path)
    match = AGENT_ORPHAN_UPLOAD_RE.match(staged_path.name)
    assert match is not None
    assert match.group(1) == "7"
    assert filename == "notes.txt"
    staged_path.unlink()


def test_setup_web_exports_expected_names() -> None:
    assert setup_web.CSRF_TOKEN_TTL_SECONDS == 600.0
    assert setup_web.LOGIN_MAX_FAILURES == 5
