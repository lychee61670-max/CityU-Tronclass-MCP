"""Concurrency, TLS verification, and Streamable HTTP ASGI protocol-level tests."""

from __future__ import annotations

import concurrent.futures
import ssl
import time
from http.cookiejar import Cookie
from pathlib import Path

import httpx
from starlette.testclient import TestClient

from cityu_tronclass_mcp.config import build_ssl_context, resolve_paths
from cityu_tronclass_mcp.http_client import RateLimiter, persist_cookie_jar_updates
from cityu_tronclass_mcp.http_server import build_authenticated_http_app, is_loopback_host
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def test_concurrent_vault_save_load_and_cookie_merge(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="seed", value="0", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )

    def worker(idx: int) -> None:
        jar = httpx.Cookies()
        jar.jar.set_cookie(
            Cookie(
                version=0,
                name=f"c_{idx}",
                value=f"v_{idx}",
                port=None,
                port_specified=False,
                domain="tronclass.cityu.edu.mo",
                domain_specified=True,
                domain_initial_dot=False,
                path="/",
                path_specified=True,
                secure=True,
                expires=int(time.time()) + 3600,
                discard=False,
                comment=None,
                comment_url=None,
                rest={},
            )
        )
        base = vault.load()
        assert base is not None
        persist_cookie_jar_updates(vault, base, jar.jar)

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(worker, range(16)))

    final = vault.load()
    assert final is not None
    names = {c.name for c in final.cookies}
    assert "seed" in names
    assert all(f"c_{i}" in names for i in range(16))
    assert not list(vault.paths.data_dir.glob(".vault_*.tmp"))


def test_rate_limiter_concurrency_and_tls_context(monkeypatch) -> None:
    limiter = RateLimiter(rpm=6000)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: limiter.wait(), range(24)))

    ctx = build_ssl_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True

    # Simulate truststore failure in stripped container environments -> OpenSSL default fallback
    build_ssl_context.cache_clear()
    try:
        monkeypatch.setattr(
            "cityu_tronclass_mcp.config.truststore.SSLContext",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("no OS store")),
        )
        fallback_ctx = build_ssl_context()
        assert type(fallback_ctx) is ssl.SSLContext
        assert fallback_ctx.verify_mode == ssl.CERT_REQUIRED
    finally:
        build_ssl_context.cache_clear()


def test_loopback_detection_and_streamable_http_protocol(isolated_env: Path) -> None:
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("[::1]") is True
    assert is_loopback_host("0.0.0.0") is False
    assert is_loopback_host("192.168.1.10") is False

    token = "protocol-test-secret-token"
    srv = build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))
    app = build_authenticated_http_app(srv, host="127.0.0.1", auth_token=token)

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Missing Bearer token returns 401 before touching MCP app
        unauth = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "unauthorized"

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        init_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )
        assert init_resp.status_code == 200
        session_id = init_resp.headers.get("mcp-session-id")
        if session_id:
            headers["Mcp-Session-Id"] = session_id

        # Send initialized notification
        client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        # Call get_capabilities via real Streamable HTTP JSON-RPC
        call_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_capabilities", "arguments": {}},
            },
        )
        assert call_resp.status_code == 200
        assert "list_academic_calendars" in call_resp.text
        assert "search_library_catalog" in call_resp.text
