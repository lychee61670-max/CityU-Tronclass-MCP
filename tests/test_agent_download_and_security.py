"""Regression tests for agent download links and the 2026-12 security fixes."""

from __future__ import annotations

import asyncio
import hmac
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse
from zipfile import ZipFile

import httpx
import pytest
from starlette.testclient import TestClient

from cityu_tronclass_mcp import browser_login, config, download_links, http_server, materials, urp_base
from cityu_tronclass_mcp import vault as vault_mod
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient, reset_shared_rate_limiters
from cityu_tronclass_mcp.server import build_server
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def _seed_vault(vault: SessionVault) -> None:
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain="tronclass.cityu.edu.mo")],
            auth_method="browser_sso",
        )
    )


def test_agent_download_link_flow_enforces_allow_download_and_is_single_use(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    blob_calls: list[str] = []
    path_counts: Counter[str] = Counter()

    def handler(request: httpx.Request) -> httpx.Response:
        path_counts[request.url.path] += 1
        if request.url.path == "/api/courses/50/modules":
            return httpx.Response(
                200,
                json={"modules": [{"id": 7, "title": "Chapter 1"}, {"id": 8, "title": "Chapter 2"}]},
            )
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Slides",
                            "type": "material",
                            "module_id": 7,
                            "uploads": [
                                {"id": 201, "name": "restricted.pdf", "allow_download": False},
                                {"id": 202, "name": "slides.txt", "size": 11, "allow_download": True},
                                {"id": 203, "name": "default.txt", "allow_download": None},
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/courses/51/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 2,
                            "title": "Other",
                            "uploads": [{"id": 999, "name": "other.txt", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path.startswith("/api/uploads/"):
            blob_calls.append(request.url.path)
            if request.url.path == "/api/uploads/202/blob":
                return httpx.Response(
                    200,
                    content=b"hello agent",
                    headers={"Content-Disposition": 'attachment; filename="slides.txt"'},
                )
            if request.url.path == "/api/uploads/203/blob":
                return httpx.Response(
                    200,
                    content=b"default allowed",
                    headers={"Content-Disposition": 'attachment; filename="default.txt"'},
                )
        return httpx.Response(404)

    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    tc = TronClassClient(http_cli)
    srv = build_server(
        paths=config.resolve_paths(),
        vault=vault,
        http_client=http_cli,
        tronclass=tc,
        download_base_url="http://127.0.0.1:8765",
        allow_local_download_server=False,
    )
    token = "agent-download-test-token-123456"
    app = http_server.build_authenticated_http_app(srv, host="127.0.0.1", auth_token=token)

    listing_result = asyncio.run(srv.call_tool("list_course_files", {"course_id": 50}))
    listing = _tool_payload(listing_result)
    assert listing is not None
    restricted = next(item for item in listing["files"] if item["upload_id"] == 201)
    assert restricted["downloadable"] is False
    assert restricted["module_title"] == "Chapter 1"
    assert restricted["location_text"] == "Chapter 1 → Slides → restricted.pdf"
    assert restricted["course_url"].endswith("/course/50/content#/")

    denied = asyncio.run(
        srv.call_tool("get_course_file_download_link", {"upload_id": 201, "course_id": 50})
    )
    assert denied.is_error is True
    assert _tool_payload(denied)["error"]["code"] == "download_not_allowed"
    assert blob_calls == []

    wrong_course = asyncio.run(
        srv.call_tool("get_course_file_download_link", {"upload_id": 201, "course_id": 51})
    )
    assert wrong_course.is_error is True
    assert _tool_payload(wrong_course)["error"]["code"] == "upload_not_found_in_course"
    assert blob_calls == []

    issued = asyncio.run(
        srv.call_tool("get_course_file_download_link", {"upload_id": 202, "course_id": 50})
    )
    assert issued.is_error is False
    payload = _tool_payload(issued)
    assert payload is not None
    assert payload["requires_bearer_token"] is False
    assert payload["single_use"] is True
    assert payload["download_url"].startswith("http://127.0.0.1:8765/downloads/")
    path = urlparse(payload["download_url"]).path

    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get(path)
        assert response.status_code == 200
        assert response.content == b"hello agent"
        assert "attachment" in response.headers["content-disposition"]
        assert response.headers["cache-control"] == "no-store"
        assert client.get(path).status_code == 404

    assert blob_calls == ["/api/uploads/202/blob"]
    assert path_counts["/api/courses/50/modules"] == 1
    assert path_counts["/api/courses/50/activities"] == 2  # listing cache + fresh redemption policy check
    assert path_counts["/api/uploads/202/blob"] == 1
    download_dir = config.resolve_paths().cache_dir / "agent_downloads"
    assert not list(download_dir.glob(".agent_*.part"))

    default_allowed = asyncio.run(
        srv.call_tool("get_course_file_download_link", {"upload_id": 203, "course_id": 50})
    )
    assert default_allowed.is_error is False


def test_download_link_rechecks_policy_when_agent_downloads(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    allow = {"value": True}
    blob_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Files",
                            "uploads": [
                                {
                                    "id": 202,
                                    "name": "slides.txt",
                                    "allow_download": allow["value"],
                                }
                            ],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/202/blob":
            blob_calls.append(request.url.path)
            return httpx.Response(200, content=b"should not download")
        return httpx.Response(404)

    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    srv = build_server(
        paths=config.resolve_paths(),
        vault=vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        download_base_url="http://127.0.0.1:8765",
        allow_local_download_server=False,
    )
    app = http_server.build_authenticated_http_app(srv, host="127.0.0.1", auth_token="agent-download-test-token-123456")

    listed = asyncio.run(srv.call_tool("list_course_files", {"course_id": 50}))
    assert listed.is_error is False
    issued = asyncio.run(
        srv.call_tool("get_course_file_download_link", {"upload_id": 202, "course_id": 50})
    )
    assert issued.is_error is False
    payload = _tool_payload(issued)
    assert payload is not None
    path = urlparse(payload["download_url"]).path

    allow["value"] = False
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        response = client.get(path)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "download_not_allowed"
    assert blob_calls == []


def test_local_stdio_download_broker_serves_file_once(isolated_env: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)

    def local_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/5/activities":
            return httpx.Response(
                200,
                json={
                    "activities": [
                        {
                            "id": 1,
                            "title": "Notes",
                            "uploads": [{"id": 7, "name": "notes.txt", "allow_download": True}],
                        }
                    ]
                },
            )
        if request.url.path == "/api/uploads/7/blob":
            return httpx.Response(
                200,
                content=b"local download",
                headers={"Content-Disposition": 'filename="notes.txt"'},
            )
        return httpx.Response(404)

    http_cli = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(local_handler),
    )
    tc = TronClassClient(http_cli)
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=tc,
        cache_dir=config.resolve_paths().cache_dir,
        allow_local_server=True,
    )
    try:
        issued = broker.issue(upload_id=7, course_id=5, filename="notes.txt")
        assert issued["download_url"].startswith("http://127.0.0.1:")
        assert issued["requires_bearer_token"] is False
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            response = client.get(issued["download_url"])
            assert response.status_code == 200
            assert response.content == b"local download"
            assert "notes.txt" in response.headers["content-disposition"]
            assert client.get(issued["download_url"]).status_code == 404
    finally:
        broker.close()


def test_download_ticket_expires_and_rejects_public_placeholders(tmp_path: Path) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    now = [1000.0]
    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        ttl_seconds=15,
        clock=lambda: now[0],
    )
    issued = broker.issue(upload_id=1, course_id=2, filename="a.txt")
    token = urlparse(issued["download_url"]).path.rsplit("/", 1)[-1]
    ticket = broker.consume(token)
    assert ticket.upload_id == 1
    with pytest.raises(AppError) as reused:
        broker.consume(token)
    assert reused.value.code == "download_ticket_invalid"

    expiring = broker.issue(upload_id=1, course_id=2, filename="a.txt")
    expiring_token = urlparse(expiring["download_url"]).path.rsplit("/", 1)[-1]
    now[0] += 16
    with pytest.raises(AppError) as expired:
        broker.consume(expiring_token)
    assert expired.value.code == "download_ticket_invalid"

    srv = build_server(paths=config.resolve_paths(), vault=vault)
    with pytest.raises(AppError) as placeholder:
        http_server.build_authenticated_http_app(
            srv,
            host="0.0.0.0",
            allow_remote=True,
            auth_token="replace-with-at-least-16-chars-token",
            has_tls=True,
        )
    assert placeholder.value.code == "http_auth_required"


def test_download_ticket_compare_count_is_fixed(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = SessionVault(config.resolve_paths())
    _seed_vault(vault)
    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=config.resolve_paths().cache_dir,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        max_pending=8,
    )
    compare_calls: list[tuple[bytes, bytes]] = []
    real_compare = hmac.compare_digest

    def counting_compare(left: bytes, right: bytes) -> bool:
        compare_calls.append((left, right))
        return real_compare(left, right)

    monkeypatch.setattr(
        download_links,
        "hmac",
        SimpleNamespace(compare_digest=counting_compare),
    )

    def issue_token() -> str:
        issued = broker.issue(upload_id=1, course_id=2, filename="a.txt")
        return urlparse(issued["download_url"]).path.rsplit("/", 1)[-1]

    first = issue_token()
    broker.consume(first)
    assert len(compare_calls) == 8

    compare_calls.clear()
    tokens = [issue_token() for _ in range(3)]
    broker.consume(tokens[1])
    assert len(compare_calls) == 8

    compare_calls.clear()
    with pytest.raises(AppError) as invalid:
        broker.consume("not-a-real-token")
    assert invalid.value.code == "download_ticket_invalid"
    assert len(compare_calls) == 8
    broker.close()


def test_cdp_call_ignores_http_proxy_and_rejects_remote_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    connect_calls: list[tuple[str, int]] = []
    ws_kwargs: dict = {}

    class DummySocket:
        def close(self) -> None:
            pass

    class DummyWs:
        def send(self, _raw: str) -> None:
            pass

        def recv(self) -> str:
            return json.dumps({"id": 1, "result": {}})

        def close(self) -> None:
            pass

    def fake_socket(address: tuple[str, int], timeout: float = 10) -> DummySocket:
        connect_calls.append(address)
        return DummySocket()

    def fake_ws(_url: str, **kwargs) -> DummyWs:
        ws_kwargs.update(kwargs)
        return DummyWs()

    monkeypatch.setattr(browser_login.socket, "create_connection", fake_socket)
    monkeypatch.setattr(browser_login.websocket, "create_connection", fake_ws)
    browser_login._cdp_call("ws://127.0.0.1:9222/devtools/page/1", "Storage.getCookies")
    assert connect_calls == [("127.0.0.1", 9222)]
    assert isinstance(ws_kwargs.get("socket"), DummySocket)
    assert "http_proxy_host" not in ws_kwargs

    with pytest.raises(AppError) as remote:
        browser_login._cdp_call("ws://evil.example:9222/devtools/page/1", "Storage.getCookies")
    assert remote.value.code == "invalid_cdp_target"


def test_office_archive_limits_and_windows_acl_failure_is_not_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive_path = tmp_path / "bomb.docx"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("word/document.xml", b"x" * 10_000)
    monkeypatch.setattr(materials, "MAX_ARCHIVE_ENTRY_BYTES", 1024)
    monkeypatch.setattr(materials, "MAX_ARCHIVE_UNCOMPRESSED_BYTES", 2048)
    with pytest.raises(AppError) as too_large:
        materials.extract_document_text(archive_path)
    assert too_large.value.code == "document_too_complex"

    target = tmp_path / "vault-dir"
    target.mkdir()
    monkeypatch.setattr(vault_mod.sys, "platform", "win32")
    monkeypatch.setenv("USERNAME", "tester")
    monkeypatch.setenv("USERDOMAIN", "TESTDOMAIN")
    vault_mod._ACL_APPLIED_DIRS.clear()
    monkeypatch.setattr(
        vault_mod.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=1),
    )
    assert SessionVault._restrict_path_permissions(target) is False
    assert target.resolve() not in vault_mod._ACL_APPLIED_DIRS


def test_rate_limits_default_faster_and_allow_env_override(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(config.TRONCLASS_RPM_ENV, raising=False)
    monkeypatch.delenv(config.URP_RPM_ENV, raising=False)
    reset_shared_rate_limiters()
    try:
        vault = SessionVault(config.resolve_paths())
        tronclass_client = TronClassHttpClient(vault)
        urp_client = urp_base.UrpBaseClient(vault)
        assert tronclass_client.rate_limiter._min_interval == pytest.approx(0.5)
        assert urp_client.rate_limiter._min_interval == pytest.approx(0.5)

        reset_shared_rate_limiters()
        monkeypatch.setenv(config.TRONCLASS_RPM_ENV, "30")
        monkeypatch.setenv(config.URP_RPM_ENV, "60")
        slower_tronclass = TronClassHttpClient(vault)
        slower_urp = urp_base.UrpBaseClient(vault)
        assert slower_tronclass.rate_limiter._min_interval == pytest.approx(2.0)
        assert slower_urp.rate_limiter._min_interval == pytest.approx(1.0)
    finally:
        reset_shared_rate_limiters()
