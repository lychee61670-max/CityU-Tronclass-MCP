"""Regression tests for v0.3.0 security hardening and P1-P3 code review fixes."""

from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path

import httpx
import pytest
from bs4 import BeautifulSoup
from mcp.server.mcpserver import MCPServer

from cityu_tronclass_mcp import clients as clients_mod
from cityu_tronclass_mcp.config import ALLOWED_MEDIA_HOSTS, resolve_paths
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient, stream_download_verified
from cityu_tronclass_mcp.http_server import BearerTokenASGIApp, build_authenticated_http_app
from cityu_tronclass_mcp.ics_export import resolve_safe_ics_output_path
from cityu_tronclass_mcp.materials import download_and_read_upload
from cityu_tronclass_mcp.setup_web import _validate_local_headers
from cityu_tronclass_mcp.urp_timetable import parse_weekly_schedule_table
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def test_ics_output_path_sandbox_and_overwrite_guard(tmp_path: Path) -> None:
    allowed = [tmp_path / "workspace", tmp_path / "downloads"]
    allowed[0].mkdir(parents=True)
    allowed[1].mkdir(parents=True)

    # Traversal outside allowed root must fail
    with pytest.raises(AppError) as trav:
        resolve_safe_ics_output_path(str(allowed[0] / ".." / "escape.ics"), allowed_roots=allowed)
    assert trav.value.code == "disallowed_output_path"

    # Non-.ics suffix must fail
    with pytest.raises(AppError) as bad_ext:
        resolve_safe_ics_output_path(str(allowed[0] / "notes.txt"), allowed_roots=allowed)
    assert bad_ext.value.code == "invalid_output_path"

    # Valid path inside allowed root succeeds
    target = allowed[0] / "sub" / "schedule.ics"
    resolved, root = resolve_safe_ics_output_path(str(target), allowed_roots=allowed)
    assert resolved == target.resolve()
    assert root == allowed[0].resolve()

    # Existing file refuses overwrite by default
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("existing", encoding="utf-8")
    with pytest.raises(AppError) as exists_exc:
        resolve_safe_ics_output_path(str(target), allow_overwrite=False, allowed_roots=allowed)
    assert exists_exc.value.code == "file_exists"

    # Explicit overwrite=True allows replacement
    resolved2, _ = resolve_safe_ics_output_path(str(target), allow_overwrite=True, allowed_roots=allowed)
    assert resolved2 == target.resolve()


def test_http_server_auth_and_remote_guard() -> None:
    srv = MCPServer("dummy")
    with pytest.raises(AppError) as forbid:
        build_authenticated_http_app(srv, host="0.0.0.0", allow_remote=False)
    assert forbid.value.code == "remote_http_forbidden"

    with pytest.raises(AppError) as need_tok:
        build_authenticated_http_app(srv, host="0.0.0.0", allow_remote=True, auth_token="short")
    assert need_tok.value.code == "http_auth_required"

    async def dummy_asgi(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/plain"), (b"content-length", b"2")],
            }
        )
        await send({"type": "http.response.body", "body": b"ok"})

    protected = BearerTokenASGIApp(dummy_asgi, "super-secret-token-123456")

    async def run_req(headers: list[tuple[bytes, bytes]]) -> tuple[int, bytes]:
        status = 0
        body = b""

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(msg):
            nonlocal status, body
            if msg["type"] == "http.response.start":
                status = msg["status"]
            elif msg["type"] == "http.response.body":
                body += msg.get("body", b"")

        await protected({"type": "http", "headers": headers}, receive, send)
        return status, body

    st_unauth, _ = asyncio.run(run_req([]))
    assert st_unauth == 401
    st_wrong, _ = asyncio.run(run_req([(b"authorization", b"Bearer wrong")]))
    assert st_wrong == 401
    st_ok, ok_body = asyncio.run(run_req([(b"authorization", b"Bearer super-secret-token-123456")]))
    assert st_ok == 200 and ok_body == b"ok"


def test_codex_toml_windows_backslash_escaping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        clients_mod,
        "_resolve_server_command",
        lambda: (r"C:\Users\alice\AppData\Local\Programs\Python\python.exe", ["-m", "cityu_tronclass_mcp", "serve"]),
    )
    res = clients_mod.build_client_snippet("codex")
    parsed = tomllib.loads(res["codex_toml"])
    entry = parsed["mcp_servers"]["cityu-tronclass"]
    assert entry["command"] == r"C:\Users\alice\AppData\Local\Programs\Python\python.exe"
    assert entry["args"] == ["-m", "cityu_tronclass_mcp", "serve"]


def test_vault_key_pinning_and_complete_clear(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, str] = {}

    def fake_get(service: str, account: str) -> str | None:
        return store.get(f"{service}:{account}")

    def fake_set(service: str, account: str, pw: str) -> None:
        store[f"{service}:{account}"] = pw

    def fake_del(service: str, account: str) -> None:
        store.pop(f"{service}:{account}", None)

    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)

    class NativeKeyring:
        __module__ = "keyring.backends.macOS"

        def get_password(self, service: str, account: str) -> str | None:
            return fake_get(service, account)

        def set_password(self, service: str, account: str, pw: str) -> None:
            fake_set(service, account, pw)

        def delete_password(self, service: str, account: str) -> None:
            fake_del(service, account)

    monkeypatch.setattr("cityu_tronclass_mcp.vault.keyring.get_keyring", lambda: NativeKeyring())
    # The vault must call the concrete allowlisted backend directly, never global keyring.*.
    def fail_global(*_args, **_kwargs):
        raise AssertionError("global keyring API must not be used")

    monkeypatch.setattr("cityu_tronclass_mcp.vault.keyring.get_password", fail_global)
    monkeypatch.setattr("cityu_tronclass_mcp.vault.keyring.set_password", fail_global)
    monkeypatch.setattr("cityu_tronclass_mcp.vault.keyring.delete_password", fail_global)

    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="abc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    assert vault.status()["key_backend"] == "keyring"
    assert not vault.paths.fallback_key_file.exists()

    # Simulate transient keyring failure -> MUST raise vault_keyring_unavailable instead of creating fallback key
    def broken_get(service: str, account: str) -> str | None:
        raise RuntimeError("keyring locked")

    monkeypatch.setattr(NativeKeyring, "get_password", broken_get)
    with pytest.raises(AppError) as kr_exc:
        SessionVault(resolve_paths()).load()
    assert kr_exc.value.code == "vault_keyring_unavailable"
    assert not vault.paths.fallback_key_file.exists()

    # Restore keyring and test complete wipe on clear()
    monkeypatch.setattr(NativeKeyring, "get_password", lambda self, service, account: fake_get(service, account))
    assert vault.clear() is True
    assert store == {}
    assert not vault.paths.session_file.exists()
    assert not (vault.paths.data_dir / "vault.meta.json").exists()


def test_streaming_download_blocks_secondary_redirect_and_oversize(tmp_path: Path, isolated_env: Path) -> None:
    def hop_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "tcmedia.cityu.edu.mo" and request.url.path == "/hop1":
            return httpx.Response(302, headers={"Location": "https://evil.example.com/secret.pdf"})
        if request.url.host == "tcmedia.cityu.edu.mo" and request.url.path == "/huge":
            return httpx.Response(200, content=b"x" * 2048)
        return httpx.Response(404)

    transport = httpx.MockTransport(hop_handler)

    with pytest.raises(AppError) as redir_exc:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/hop1",
            tmp_path / "a.pdf",
            allowed_hosts=ALLOWED_MEDIA_HOSTS,
            max_bytes=4096,
            transport=transport,
            host_error_code="disallowed_media_host",
        )
    assert redir_exc.value.code == "disallowed_media_host"
    assert not (tmp_path / "a.pdf").exists()

    with pytest.raises(AppError) as size_exc:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/huge",
            tmp_path / "huge.pdf",
            allowed_hosts=ALLOWED_MEDIA_HOSTS,
            max_bytes=1024,
            transport=transport,
            size_error_code="file_too_large",
        )
    assert size_exc.value.code == "file_too_large"
    assert not (tmp_path / "huge.pdf").exists()
    assert not list(tmp_path.glob("*.part"))


def test_material_cache_ttl_and_metadata_sidecar(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )
    calls = 0

    def tc_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Files",
                            "uploads": [{"id": 7, "name": "note.txt", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path == "/api/courses/50/modules":
            return httpx.Response(404)
        if request.url.path != "/api/uploads/7/blob":
            return httpx.Response(404)
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            content=f"content-{calls}".encode(),
            headers={"Content-Disposition": 'attachment; filename="note.txt"'},
        )

    http_client = TronClassHttpClient(vault, rpm=600, transport=httpx.MockTransport(tc_handler))
    r1 = download_and_read_upload(vault, 7, course_id=50, http_client=http_client)
    assert r1["from_cache"] is False
    assert r1["text"] == "content-1"

    # Expired TTL triggers refresh download
    r2 = download_and_read_upload(vault, 7, course_id=50, cache_ttl_seconds=0, http_client=http_client)
    assert r2["from_cache"] is False
    assert r2["text"] == "content-2"
    meta = json.loads((resolve_paths().materials_cache_dir / "upload_7.meta.json").read_text(encoding="utf-8"))
    assert meta["filename"] == "note.txt"


def test_setup_web_header_validation_and_malformed_rowspan() -> None:
    assert _validate_local_headers("127.0.0.1:9000", "http://127.0.0.1:9000", expected_port=9000) is True
    assert _validate_local_headers("localhost:9000", "http://localhost:9000", expected_port=9000) is True
    assert _validate_local_headers("evil.local:9000", "", expected_port=9000) is False
    assert _validate_local_headers("127.0.0.1:9000", "https://evil.com", expected_port=9000) is False

    bad_html = """
    <table id="ContentPlaceHolder1_ucScheduleInAWeek_tabSchedule">
      <tr><th></th><th>21/9/2026<br/>星期一</th></tr>
      <tr><td>09:00 - 10:15</td><td class="Used" rowspan="oops"><div><span>FinTech<br/>Prof. A<br/>G401</span></div></td></tr>
    </table>
    """
    sessions, _ = parse_weekly_schedule_table(BeautifulSoup(bad_html, "html.parser"), week_label="第6周")
    assert len(sessions) == 1
    assert sessions[0].course_name == "FinTech"
