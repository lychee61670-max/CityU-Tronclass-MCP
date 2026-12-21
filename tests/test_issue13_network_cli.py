"""Regression tests for Issue #13 network/download/CLI findings (reviewer C)."""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import json
import stat
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from cityu_tronclass_mcp import cli, config, http_server
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.download_links import (
    DownloadLinkBroker,
    PreparedDownload,
    _validate_public_base_url,
    attach_asgi_download_route,
)
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    TronClassHttpClient,
    build_valid_cookies,
    ensure_allowed_url,
    persist_cookie_jar_updates,
    stream_download_verified,
)
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _seed_vault(
    vault: SessionVault,
    *,
    cookies: list[StoredCookie] | None = None,
    **kwargs: Any,
) -> None:
    vault.save(
        SessionRecord(
            cookies=cookies
            or [StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method=kwargs.pop("auth_method", "browser_sso"),
            **kwargs,
        )
    )


def _make_broker(
    vault: SessionVault,
    cache_dir: Path,
    *,
    transport: httpx.BaseTransport | None = None,
    **kwargs: Any,
) -> DownloadLinkBroker:
    http_cli = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=transport
        or httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    return DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=cache_dir,
        public_base_url=kwargs.pop("public_base_url", "https://mcp.example.com"),
        allow_local_server=kwargs.pop("allow_local_server", False),
        **kwargs,
    )


def _token_from_link(link: dict[str, Any]) -> str:
    return str(link["download_url"]).rsplit("/", 1)[-1]


def test_p1_06_ticket_is_bound_to_session_identity_and_logout(isolated_env: Path, tmp_path: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(
        vault,
        login_lineage_id="lineage-A",
        account_key="account-key-A",
    )
    broker = _make_broker(vault, tmp_path)
    try:
        token = _token_from_link(broker.issue(upload_id=1, course_id=2, filename="a.txt"))
        # Switching account (even with the same lineage) invalidates issued tickets.
        _seed_vault(
            vault,
            login_lineage_id="lineage-A",
            account_key="account-key-B",
        )
        with pytest.raises(AppError) as switched:
            broker.consume(token)
        assert switched.value.code == "not_authenticated"

        token2 = _token_from_link(broker.issue(upload_id=1, course_id=2, filename="a.txt"))
        _seed_vault(vault, login_lineage_id="lineage-B", account_key="account-key-B")
        with pytest.raises(AppError) as lineage_changed:
            broker.consume_and_prepare(token2)
        assert lineage_changed.value.code == "not_authenticated"

        token3 = _token_from_link(broker.issue(upload_id=1, course_id=2, filename="a.txt"))
        vault.clear()
        with pytest.raises(AppError) as logged_out:
            broker.consume(token3)
        assert logged_out.value.code == "not_authenticated"

        with pytest.raises(AppError) as issue_logged_out:
            broker.issue(upload_id=1, course_id=2, filename="a.txt")
        assert issue_logged_out.value.code == "not_authenticated"
    finally:
        broker.close()


def test_p1_06_external_auth_requires_target_cookie_and_rejects_login_html_pdf(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault, login_lineage_id="lineage-A", account_key="account-key-A")
    calls: list[str] = []

    def no_cookie_transport(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=b"%PDF-1.4 should not be requested")

    broker = _make_broker(vault, tmp_path)
    broker.media_transport = httpx.MockTransport(no_cookie_transport)
    try:
        link = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret.pdf?sig=1",
            filename="GradCert.pdf",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=True,
        )
        with pytest.raises(AppError) as no_cookie:
            broker.consume_and_prepare(_token_from_link(link))
        assert no_cookie.value.code == "not_authenticated"
        assert calls == []

        # A valid URP cookie is sent, but an HTML login page must never be served as PDF.
        _seed_vault(
            vault,
            cookies=[
                StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST),
                StoredCookie(name="ASP.NET_SessionId", value="urp-cookie", domain=config.URP_HOST),
            ],
            login_lineage_id="lineage-A",
            account_key="account-key-A",
        )
        login_html = b"<html><body><form><input type='password' name='password'></form></body></html>"
        broker.media_transport = httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                content=login_html,
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        )
        link2 = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret.pdf?sig=2",
            filename="GradCert.pdf",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=True,
        )
        with pytest.raises(AppError) as html_pdf:
            broker.consume_and_prepare(_token_from_link(link2))
        assert html_pdf.value.code == "not_authenticated"
        assert not list(broker.cache_dir.glob(".agent_*.part"))

        # Redirect to the identity provider is intercepted as session expiry.
        broker.media_transport = httpx.MockTransport(
            lambda _request: httpx.Response(
                302,
                headers={"Location": "https://tcidentity.cityu.edu.mo/auth/login"},
            )
        )
        link3 = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret.pdf?sig=3",
            filename="GradCert.pdf",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=True,
        )
        with pytest.raises(AppError) as redirect_login:
            broker.consume_and_prepare(_token_from_link(link3))
        assert redirect_login.value.code == "not_authenticated"

        # Wrong magic bytes for a claimed PDF are rejected.
        broker.media_transport = httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                content=b"this is definitely not a pdf payload",
                headers={"Content-Type": "application/octet-stream"},
            )
        )
        link4 = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret.pdf?sig=4",
            filename="GradCert.pdf",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=True,
        )
        with pytest.raises(AppError) as bad_magic:
            broker.consume_and_prepare(_token_from_link(link4))
        assert bad_magic.value.code == "download_failed"
        assert not list(broker.cache_dir.glob(".agent_*.part"))

        valid_pdf = b"%PDF-1.7\nvalid graduation certificate"
        broker.media_transport = httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                content=valid_pdf,
                headers={"Content-Type": "application/pdf"},
            )
        )
        link5 = broker.issue_external_url(
            external_url="https://urp.cityu.edu.mo/Edurp.Web/secret.pdf?sig=5",
            filename="GradCert.pdf",
            allowed_hosts={config.URP_HOST},
            use_auth_cookies=True,
        )
        prepared = broker.consume_and_prepare(_token_from_link(link5))
        try:
            assert prepared.filename == "GradCert.pdf"
            assert prepared.path.read_bytes() == valid_pdf
        finally:
            prepared.path.unlink(missing_ok=True)
    finally:
        broker.close()


def test_p1_06_stream_download_rejects_login_redirect_html_and_bad_pdf(tmp_path: Path) -> None:
    def login_redirect(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "https://tcidentity.cityu.edu.mo/auth/login"})
        if request.url.path == "/login-page":
            return httpx.Response(
                200,
                text="<html><title>登入</title><body><input type='password'></body></html>",
                headers={"Content-Type": "text/html"},
            )
        if request.url.path == "/login-plain":
            return httpx.Response(200, text="<html><body>Please login to continue</body></html>")
        return httpx.Response(200, content=b"plain text", headers={"Content-Type": "text/plain"})

    transport = httpx.MockTransport(login_redirect)
    with pytest.raises(AppError) as redirect_err:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/redirect",
            tmp_path / "redirect.pdf",
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024,
            transport=transport,
        )
    assert redirect_err.value.code == "not_authenticated"
    assert not list(tmp_path.glob("*.pdf"))

    with pytest.raises(AppError) as html_err:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/login-page",
            tmp_path / "login.pdf",
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024,
            transport=transport,
        )
    assert html_err.value.code == "not_authenticated"

    with pytest.raises(AppError) as plain_html_err:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/login-plain",
            tmp_path / "login-plain.pdf",
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024,
            transport=transport,
        )
    assert plain_html_err.value.code == "not_authenticated"

    with pytest.raises(AppError) as magic_err:
        stream_download_verified(
            "https://tcmedia.cityu.edu.mo/not-pdf",
            tmp_path / "not-pdf.pdf",
            allowed_hosts=config.ALLOWED_MEDIA_HOSTS,
            max_bytes=1024,
            transport=transport,
        )
    assert magic_err.value.code == "download_failed"
    assert not list(tmp_path.glob("*.part"))
    assert not (tmp_path / "not-pdf.pdf").exists()


def test_p1_08_cookie_merge_uses_domain_specific_lineage(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    old_record = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc-old", domain=config.TRONCLASS_HOST),
            StoredCookie(name="JSESSIONID", value="primo-old", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        saved_at="2026-12-19T00:00:00+00:00",
        login_lineage_id="legacy-1",
        tronclass_lineage_id="tc-A",
        library_lineage_id="lib-A",
    )
    vault.save(old_record)
    latest = old_record.model_copy(
        update={
            "login_lineage_id": "legacy-2",
            "library_lineage_id": "lib-B",
        }
    )
    vault.save(latest)

    # A TronClass/URP cookie writeback is unaffected by a library-only lineage change.
    updated_tc = old_record.model_copy(
        update={
            "cookies": [
                StoredCookie(name="session", value="tc-new", domain=config.TRONCLASS_HOST),
                StoredCookie(name="JSESSIONID", value="primo-old", domain=config.PRIMO_HOST),
            ]
        }
    )
    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(updated_tc).jar)
    current = vault.load()
    assert current is not None
    by_domain = {c.domain: c.value for c in current.cookies}
    assert by_domain[config.TRONCLASS_HOST] == "tc-new"
    assert by_domain[config.PRIMO_HOST] == "primo-old"

    # Conversely, a Primo cookie writeback from the old library lineage is rejected.
    updated_primo = old_record.model_copy(
        update={
            "cookies": [
                StoredCookie(name="session", value="tc-old", domain=config.TRONCLASS_HOST),
                StoredCookie(name="JSESSIONID", value="primo-new", domain=config.PRIMO_HOST),
            ]
        }
    )
    persist_cookie_jar_updates(vault, old_record, build_valid_cookies(updated_primo).jar)
    current_after_primo = vault.load()
    assert current_after_primo is not None
    by_domain_after = {c.domain: c.value for c in current_after_primo.cookies}
    assert by_domain_after[config.PRIMO_HOST] == "primo-old"
    assert by_domain_after[config.TRONCLASS_HOST] == "tc-new"


def test_p1_10_p1_11_http_authority_validation_and_reverse_proxy(isolated_env: Path) -> None:
    srv = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=SessionVault(config.resolve_paths()),
    )
    token = "network-cli-test-token-123456"
    init_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }

    # Loopback bind must honor explicit allowed-hosts/public-url for reverse proxies.
    app = http_server.build_authenticated_http_app(
        srv,
        host="127.0.0.1",
        auth_token=token,
        public_url="https://mcp.example.com:8443",
        allowed_hosts=["mcp.example.com:8443"],
    )
    base_headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with TestClient(app, base_url="https://mcp.example.com:8443") as client:
        ok = client.post(
            "/mcp",
            headers={
                **base_headers,
                "Host": "MCP.Example.COM:8443",
                "Origin": "HTTPS://MCP.Example.COM:8443",
            },
            json=init_body,
        )
        assert ok.status_code == 200

        wrong_origin_port = client.post(
            "/mcp",
            headers={**base_headers, "Origin": "https://mcp.example.com:9999"},
            json=init_body,
        )
        assert wrong_origin_port.status_code == 403

        # HTTPS-only public host must not accept plaintext HTTP Origin.
        plaintext_origin = client.post(
            "/mcp",
            headers={**base_headers, "Origin": "http://mcp.example.com:8443"},
            json=init_body,
        )
        assert plaintext_origin.status_code == 403

    # Explicit fixed ports must not be widened to :*.
    fixed_port_app = http_server.build_authenticated_http_app(
        srv,
        host="0.0.0.0",
        allow_remote=True,
        auth_token=token,
        trust_proxy=True,
        allowed_hosts=["mcp.example.com:8443"],
    )
    with TestClient(fixed_port_app, base_url="https://mcp.example.com:8443") as client:
        assert client.post("/mcp", headers=base_headers, json=init_body).status_code == 200
        assert (
            client.post(
                "/mcp",
                headers={**base_headers, "Host": "mcp.example.com:9999"},
                json=init_body,
            ).status_code
            == 421
        )
        assert (
            client.post(
                "/mcp",
                headers={**base_headers, "Origin": "http://mcp.example.com:8443"},
                json=init_body,
            ).status_code
            == 403
        )

    # Loopback Host/Origin defaults remain usable; malformed ports/userinfo are rejected.
    loopback_app = http_server.build_authenticated_http_app(
        srv,
        host="127.0.0.1",
        auth_token=token,
    )
    with TestClient(loopback_app, base_url="http://127.0.0.1:8765") as client:
        assert client.post("/mcp", headers=base_headers, json=init_body).status_code == 200
        for bad_host in ("localhost:evil", "localhost:0", "localhost:65536", "mcp.example.com@evil"):
            response = client.post(
                "/mcp",
                headers={**base_headers, "Host": bad_host},
                json=init_body,
            )
            assert response.status_code == 421
        for bad_origin in (
            "http://localhost:evil",
            "http://localhost:0",
            "http://localhost:80@evil.example",
            "https://127.0.0.1:8765/path",
            "null",
        ):
            response = client.post(
                "/mcp",
                headers={**base_headers, "Origin": bad_origin},
                json=init_body,
            )
            assert response.status_code == 403

    # Loopback allowlisted hosts may use http Origin even without --insecure-http.
    container_app = http_server.build_authenticated_http_app(
        srv,
        host="0.0.0.0",
        allow_remote=True,
        auth_token=token,
        trust_proxy=True,
        allowed_hosts=["127.0.0.1", "localhost"],
    )
    with TestClient(container_app, base_url="http://localhost:8765") as client:
        response = client.post(
            "/mcp",
            headers={**base_headers, "Origin": "http://localhost:8765"},
            json=init_body,
        )
        assert response.status_code == 200

    for bad_allowed in ("mcp.example.com:0", "mcp.example.com:65536", "mcp.example.com:abc"):
        with pytest.raises(AppError) as bad_allowed_err:
            http_server.build_authenticated_http_app(
                srv,
                host="127.0.0.1",
                auth_token=token,
                allowed_hosts=[bad_allowed],
            )
        assert bad_allowed_err.value.code == "invalid_allowed_hosts"

    with pytest.raises(AppError) as bad_public:
        http_server.build_authenticated_http_app(
            srv,
            host="127.0.0.1",
            auth_token=token,
            public_url="https://mcp.example.com:abc",
        )
    assert bad_public.value.code == "invalid_public_url"


def test_p1_10_cli_validates_public_url_and_streamable_port(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    captured_build: dict[str, Any] = {}
    captured_http: dict[str, Any] = {}

    class DummyServer:
        pass

    monkeypatch.setattr(
        cli,
        "build_server",
        lambda **kwargs: (captured_build.update(kwargs), DummyServer())[1],
    )
    monkeypatch.setattr(
        cli,
        "build_authenticated_http_app",
        lambda _server, **kwargs: (captured_http.update(kwargs), object())[1],
    )
    monkeypatch.setattr("uvicorn.run", lambda *_args, **_kwargs: None)

    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--public-url",
            "http://mcp.example.com",
            "--allowed-hosts",
            "mcp.example.com",
        ]
    )
    assert rc == 0
    assert captured_build["download_base_url"] == ""
    assert captured_http["public_url"] == ""
    assert captured_http["allowed_hosts"] == ["mcp.example.com"]
    assert "已拒絕 --public-url" in capsys.readouterr().err

    # Container bind with loopback public URL: judge the public hostname, not the bind address.
    captured_build.clear()
    captured_http.clear()
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_PUBLIC_URL", "http://127.0.0.1:8765")
    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "0.0.0.0",
            "--allow-remote",
            "--trust-proxy",
            "--allowed-hosts",
            "127.0.0.1,localhost,[::1]",
        ]
    )
    assert rc == 0
    assert captured_build["download_base_url"] == "http://127.0.0.1:8765"
    assert captured_http["public_url"] == "http://127.0.0.1:8765"
    capsys.readouterr()

    for bad_port in ("0", "65536"):
        rc = cli.main(
            [
                "serve",
                "--transport",
                "streamable-http",
                "--port",
                bad_port,
            ]
        )
        assert rc == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert json.loads(captured.err)["error"]["code"] == "invalid_port"


def test_p2_07_asgi_cancel_cleans_part_broker_close_and_failure_limits(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault, login_lineage_id="lineage-A", account_key="account-key-A")
    broker = _make_broker(vault, tmp_path)
    app = Starlette()
    attach_asgi_download_route(app, broker)
    token = _token_from_link(broker.issue(upload_id=1, course_id=2, filename="a.pdf"))
    started = threading.Event()
    release = threading.Event()
    partial_path = broker.cache_dir / ".agent_1_cancel.part"

    def slow_prepare(_ticket: Any) -> PreparedDownload:
        broker.cache_dir.mkdir(parents=True, exist_ok=True)
        partial_path.write_bytes(b"partial")
        started.set()
        release.wait(5.0)
        return PreparedDownload(path=partial_path, filename="a.pdf", size_bytes=7)

    monkeypatch.setattr(broker, "prepare_consumed_ticket", slow_prepare)

    async def _run_cancelled_request() -> None:
        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(_message: dict[str, Any]) -> None:
            return None

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": f"/downloads/{token}",
            "raw_path": f"/downloads/{token}".encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"mcp.example.com")],
            "client": ("127.0.0.1", 12345),
            "server": ("mcp.example.com", 443),
        }
        task = asyncio.create_task(app(scope, receive, send))
        await asyncio.to_thread(started.wait, 2.0)
        assert started.is_set()
        task.cancel()
        release.set()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(_run_cancelled_request())
    assert not partial_path.exists()
    assert not list(broker.cache_dir.glob(".agent_*.part"))

    residual = broker.cache_dir / ".agent_999_residual.part"
    residual.parent.mkdir(parents=True, exist_ok=True)
    residual.write_bytes(b"leftover")
    broker.close()
    assert not residual.exists()

    clock = [0.0]
    vault2 = SessionVault(config.resolve_paths())
    _seed_vault(vault2, login_lineage_id="lineage-A", account_key="account-key-A")
    ipv6_broker = _make_broker(
        vault2,
        tmp_path / "ipv6",
        local_max_requests=2,
        global_failure_max_requests=10,
        local_rate_window_seconds=60.0,
        local_rate_clock=lambda: clock[0],
    )
    try:
        # IPv6 addresses in the same /64 share one failure budget.
        assert ipv6_broker.allow_failed_request("2001:db8:1:2::1")
        assert ipv6_broker.allow_failed_request("2001:db8:1:2::ffff")
        assert not ipv6_broker.allow_failed_request("2001:db8:1:2::3")
        assert ipv6_broker.allow_failed_request("2001:db8:1:3::1")
    finally:
        ipv6_broker.close()

    global_broker = _make_broker(
        vault2,
        tmp_path / "global",
        local_max_requests=2,
        global_failure_max_requests=2,
        local_rate_window_seconds=60.0,
        local_rate_clock=lambda: clock[0],
    )
    try:
        # Even rotating across unrelated IPs cannot exceed the global failure cap.
        assert global_broker.allow_failed_request("203.0.113.1")
        assert global_broker.allow_failed_request("203.0.113.2")
        assert not global_broker.allow_failed_request("203.0.113.3")
    finally:
        global_broker.close()


def test_p2_08_403_probe_limits_json_and_url_validation(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault, login_lineage_id="lineage-A", account_key="account-key-A")
    probe_payload: dict[str, Any] = {"html": True}

    class RecordingLimiter:
        def __init__(self) -> None:
            self.waits = 0

        def wait(self) -> None:
            self.waits += 1

    class RecordingBreaker:
        def __init__(self) -> None:
            self.ensures = 0
            self.statuses: list[int] = []

        def ensure_allowed(self) -> None:
            self.ensures += 1

        def record_status(self, status_code: int) -> None:
            self.statuses.append(status_code)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/forbidden":
            return httpx.Response(403)
        if request.url.path == "/api/my-semesters":
            if probe_payload.get("html"):
                return httpx.Response(
                    200,
                    text="<html><body>login page</body></html>",
                    headers={"Content-Type": "text/html"},
                )
            return httpx.Response(200, json=probe_payload.get("json"))
        return httpx.Response(404)

    limiter = RecordingLimiter()
    breaker = RecordingBreaker()
    client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
        rate_limiter=limiter,  # type: ignore[arg-type]
        circuit_breaker=breaker,  # type: ignore[arg-type]
    )

    with pytest.raises(AppError) as html_probe:
        client.get_raw("/api/forbidden")
    assert html_probe.value.code == "not_authenticated"
    assert limiter.waits >= 2
    assert breaker.ensures >= 2

    probe_payload.clear()
    probe_payload.update({"json": {"ok": True}})
    with pytest.raises(AppError) as bad_json_probe:
        client.get_raw("/api/forbidden")
    assert bad_json_probe.value.code == "not_authenticated"

    probe_payload.clear()
    probe_payload.update({"json": {"semesters": []}})
    with pytest.raises(AppError) as valid_session_probe:
        client.get_raw("/api/forbidden")
    assert valid_session_probe.value.code == "forbidden"

    with pytest.raises(AppError) as empty_userinfo:
        ensure_allowed_url(
            "https://:@tronclass.cityu.edu.mo/",
            allowed_hosts=config.ALLOWED_AUTH_HOSTS,
        )
    assert empty_userinfo.value.code == "disallowed_host"

    with pytest.raises(AppError) as fullwidth_at:
        ensure_allowed_url(
            "https://tronclass.cityu.edu.mo＠evil.example/",
            allowed_hosts=config.ALLOWED_AUTH_HOSTS,
        )
    assert fullwidth_at.value.code == "disallowed_host"

    for bad_url in (
        "https://mcp.example.com:abc",
        "https://mcp.example.com:0",
        "https://mcp.example.com:65536",
        "https://:@mcp.example.com",
    ):
        with pytest.raises(AppError) as bad_public_url:
            _validate_public_base_url(bad_url)
        assert bad_public_url.value.code == "invalid_download_public_url"


def test_p2_21_cli_error_stream_atomic_export_and_rooms_yes(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["status", "--verify"])
    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "not_authenticated"

    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault, login_lineage_id="lineage-A", account_key="account-key-A")
    out_path = tmp_path / "session.bundle"
    out_path.write_text("old", encoding="utf-8")
    out_path.chmod(0o644)
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_SESSION_PASSPHRASE", "network-cli-strong-passphrase-123")
    rc = cli.main(["export-session", "--out", str(out_path)])
    assert rc == 0
    if sys.platform != "win32":
        assert stat.S_IMODE(out_path.stat().st_mode) == 0o600
    exported = json.loads(out_path.read_text(encoding="utf-8"))
    assert exported["format"] == "CITYU-MCP-SESSION-V1"
    assert exported["salt"]
    assert exported["payload"]
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert not list(tmp_path.glob(".tmp-*.part"))

    class FakeRooms:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def book_seminar_room(self, **kwargs: Any) -> dict[str, Any]:
            self.calls.append(kwargs)
            return {
                "ok": True,
                "status": "submitted" if kwargs.get("submit", True) else "preview",
            }

    rooms = FakeRooms()
    monkeypatch.setattr(cli, "UrpServicesClient", lambda _vault: rooms)
    rc = cli.main(
        [
            "rooms",
            "book",
            "taipa",
            "--date",
            "2026-12-19",
            "--start",
            "10:00",
            "--end",
            "11:00",
            "--room",
            "HLG101",
            "--yes",
        ]
    )
    assert rc == 0
    assert len(rooms.calls) == 1
    assert rooms.calls[0].get("submit", True) is True
    assert json.loads(capsys.readouterr().out)["status"] == "submitted"

    rooms.calls.clear()

    class TtyStdin:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(cli.sys, "stdin", TtyStdin())
    monkeypatch.setattr(
        builtins,
        "input",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(EOFError()),
    )
    rc = cli.main(
        [
            "rooms",
            "book",
            "taipa",
            "--date",
            "2026-12-19",
            "--start",
            "10:00",
            "--end",
            "11:00",
            "--room",
            "HLG101",
        ]
    )
    assert rc == 1
    captured_eof = capsys.readouterr()
    assert captured_eof.out == ""
    assert "已取消" in captured_eof.err
    assert "確認向 URP 提交" in captured_eof.err
    assert len(rooms.calls) == 1
    assert rooms.calls[0].get("submit") is False

    with pytest.raises(SystemExit) as help_exit:
        cli.main(["connect", "--help"])
    assert help_exit.value.code == 0
    assert "claude-code" in capsys.readouterr().out


def test_p3_02_local_download_head_405_and_global_request_limiter(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault, login_lineage_id="lineage-A", account_key="account-key-A")
    clock = [0.0]
    broker = _make_broker(
        vault,
        tmp_path,
        public_base_url="",
        allow_local_server=True,
        local_max_requests=1,
        local_rate_window_seconds=10.0,
        local_rate_clock=lambda: clock[0],
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        issued = broker.issue(upload_id=7, course_id=5, filename="notes.txt")
        url = str(issued["download_url"])
        head_request = urllib.request.Request(url, method="HEAD")
        with pytest.raises(urllib.error.HTTPError) as head_err:
            opener.open(head_request, timeout=5.0)
        assert head_err.value.code == 405
        assert head_err.value.headers.get("Allow") == "GET"

        # HEAD consumed the local request window but never consumed the ticket.
        second_head = urllib.request.Request(url, method="HEAD")
        dropped = False
        try:
            opener.open(second_head, timeout=5.0)
        except urllib.error.HTTPError:
            dropped = False
        except (urllib.error.URLError, OSError):
            dropped = True
        assert dropped is True

        ticket = broker.consume(_token_from_link(issued))
        assert ticket.upload_id == 7
    finally:
        broker.close()
