"""Regression tests for GitHub Issue #4 (v0.6.3 security and docs follow-ups)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import pytest

from cityu_tronclass_mcp import browser_login, cli, config, http_client
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp.config import resolve_paths
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import (
    CircuitBreaker,
    RateLimiter,
    TronClassHttpClient,
    request_get_with_retry,
)
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_timetable import UrpTimetableClient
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
            cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )


def test_login_browser_warns_once_and_keeps_json_stdout_clean(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[dict[str, object]] = []

    def fake_login(**kwargs: object) -> SessionRecord:
        calls.append(dict(kwargs))
        return SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )

    monkeypatch.setattr(cli, "login_via_browser", fake_login)

    assert cli.main(["login-browser"]) == 0
    first = capsys.readouterr()
    assert json.loads(first.out)["ok"] is True
    assert "風險提示" in first.err
    assert "Fernet" in first.err
    assert calls[0]["ephemeral"] is False

    assert cli.main(["login-browser"]) == 0
    second = capsys.readouterr()
    assert json.loads(second.out)["ok"] is True
    assert "風險提示" not in second.err
    assert (resolve_paths().data_dir / browser_login.PROFILE_RISK_WARNING_MARKER).exists()


def test_ephemeral_env_login_leaves_no_persistent_browser_profile(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(config.EPHEMERAL_ENV, "1")
    commands: list[list[str]] = []
    temp_profiles: list[str] = []

    class FakeProc:
        pid = 424242

        def __init__(self, cmd: list[str], **_kwargs: object) -> None:
            self.cmd = cmd
            commands.append(cmd)
            for part in cmd:
                if part.startswith("--user-data-dir="):
                    temp_profiles.append(part.split("=", 1)[1])

        def poll(self) -> int | None:
            return None

    monkeypatch.setattr(browser_login, "find_system_browser", lambda *_a, **_k: Path("/fake/browser"))
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: 45678)
    monkeypatch.setattr(browser_login.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(
        browser_login,
        "_list_cdp_pages",
        lambda _port: [
            {
                "url": f"{config.BASE_URL}/user/index",
                "webSocketDebuggerUrl": "ws://127.0.0.1:45678/devtools/page/1",
            }
        ],
    )
    monkeypatch.setattr(
        browser_login,
        "_cdp_get_cookies",
        lambda _ws: [{"name": "session", "value": "tc", "domain": config.TRONCLASS_HOST, "path": "/"}],
    )
    monkeypatch.setattr(
        browser_login,
        "_verify_and_find_timetable_url",
        lambda _cookies: ("B22****34", None, ""),
    )
    monkeypatch.setattr(browser_login, "_cdp_close_browser", lambda *_a, **_k: None)
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", lambda _proc: None)

    record = browser_login.login_via_browser(include_urp_sso=False, paths=resolve_paths())
    assert record.cookies[0].value == "tc"
    assert "--remote-debugging-port=45678" in commands[0]
    assert not (resolve_paths().data_dir / "browser-profile").exists()
    assert temp_profiles and not Path(temp_profiles[0]).exists()


def test_cdp_dynamic_port_and_timeout_terminates_browser_tree(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[list[str]] = []
    terminated: list[object] = []
    ports = iter([41234, 41235])

    class FakeProc:
        def __init__(self, cmd: list[str], **_kwargs: object) -> None:
            self.cmd = cmd
            self.pid = 515151
            commands.append(cmd)

        def poll(self) -> int | None:
            return None

    class FakeTime:
        def __init__(self) -> None:
            self._values = iter([0.0, 0.0, 100.0])

        def monotonic(self) -> float:
            return next(self._values)

        def sleep(self, _seconds: float) -> None:
            return None

    monkeypatch.setattr(browser_login, "find_system_browser", lambda *_a, **_k: Path("/fake/browser"))
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: next(ports))
    monkeypatch.setattr(browser_login.subprocess, "Popen", FakeProc)
    monkeypatch.setattr(browser_login, "_list_cdp_pages", lambda _port: [])
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", terminated.append)

    for _ in range(2):
        monkeypatch.setattr(browser_login, "time", FakeTime())
        with pytest.raises(AppError) as timeout:
            browser_login.login_via_browser(timeout_seconds=30, ephemeral=True)
        assert timeout.value.code == "login_timeout"

    assert "--remote-debugging-port=41234" in commands[0]
    assert "--remote-debugging-port=41235" in commands[1]
    assert len(terminated) == 2


def test_download_ticket_expires_after_121_seconds_and_uses_constant_time_compare(
    isolated_env: Path,
) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)
    now = [1000.0]
    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(lambda _r: httpx.Response(404)))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=resolve_paths().cache_dir,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        clock=lambda: now[0],
    )
    issued = broker.issue(upload_id=1, course_id=2, filename="a.txt")
    token = urlparse(issued["download_url"]).path.rsplit("/", 1)[-1]
    assert len(token) >= 32
    with pytest.raises(AppError) as wrong:
        broker.consume("錯口令")
    assert wrong.value.code == "download_ticket_invalid"
    now[0] += 121
    with pytest.raises(AppError) as expired:
        broker.consume(token)
    assert expired.value.code == "download_ticket_invalid"


def test_download_link_concurrent_single_use_and_no_token_in_logs(
    isolated_env: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)

    def handler(request: httpx.Request) -> httpx.Response:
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
            return httpx.Response(200, content=b"local download")
        return httpx.Response(404)

    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=resolve_paths().cache_dir,
        allow_local_server=True,
    )

    def fetch(url: str) -> int:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=5.0) as response:
                response.read()
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    try:
        with caplog.at_level(logging.DEBUG):
            issued = broker.issue(upload_id=7, course_id=5, filename="notes.txt")
            token = urlparse(issued["download_url"]).path.rsplit("/", 1)[-1]
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                statuses = sorted(pool.map(fetch, [issued["download_url"], issued["download_url"]]))
            captured = capsys.readouterr()
        assert statuses == [200, 404]
        assert token not in caplog.text
        assert token not in captured.out
        assert token not in captured.err
    finally:
        broker.close()


def test_active_rollcalls_whitelist_omits_signin_secrets(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    _seed_vault(vault)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/radar/rollcalls":
            return httpx.Response(
                200,
                json={
                    "rollcalls": [
                        {
                            "rollcall_id": 77,
                            "course_id": 51860,
                            "course_name": "公司金融",
                            "start_time": "2026-12-17T10:00:00+08:00",
                            "is_active": True,
                            "number_code": "839201",
                            "qr": "qr-secret-payload",
                            "pin": "4321",
                            "location": {"lat": 22.18, "lng": 113.54},
                            "latitude": 22.18,
                            "course": {
                                "id": 51860,
                                "name": "公司金融",
                                "location": "G402",
                                "teacher_name": "不應出現",
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404)

    tc = TronClassClient(TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler)))
    result = tc.list_active_rollcalls()
    dumped = json.dumps(result, ensure_ascii=False)
    assert result["rollcalls"][0]["rollcall_id"] == 77
    assert result["rollcalls"][0]["course_name"] == "公司金融"
    assert result["rollcalls"][0]["start_time"] == "2026-12-17T10:00:00+08:00"
    assert result["rollcalls"][0]["course"]["id"] == 51860
    for secret in (
        "number_code",
        "839201",
        "qr-secret-payload",
        "4321",
        "latitude",
        "22.18",
        "G402",
        "teacher_name",
        "不應出現",
    ):
        assert secret not in dumped


def test_circuit_breaker_opens_after_repeated_429_and_recovers_with_status(
    isolated_env: Path,
) -> None:
    now = [0.0]
    calls = 0
    fail = True

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429 if fail else 200, json={"ok": True})

    breaker = CircuitBreaker(
        name=config.TRONCLASS_HOST,
        threshold=3,
        cooldown_seconds=60.0,
        clock=lambda: now[0],
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        for _ in range(3):
            resp = request_get_with_retry(
                client,
                f"https://{config.TRONCLASS_HOST}/api/test",
                circuit_breaker=breaker,
                max_retries=0,
                sleeper=lambda _seconds: None,
            )
            assert resp.status_code == 429
        assert breaker.snapshot()["state"] == "open"
        assert breaker.snapshot()["label"] == "已熔斷"
        with pytest.raises(AppError) as opened:
            request_get_with_retry(
                client,
                f"https://{config.TRONCLASS_HOST}/api/test",
                circuit_breaker=breaker,
                max_retries=0,
            )
        assert opened.value.code == "circuit_open"
        assert calls == 3

        now[0] = 61.0
        fail = False
        recovered = request_get_with_retry(
            client,
            f"https://{config.TRONCLASS_HOST}/api/test",
            circuit_breaker=breaker,
            max_retries=0,
        )
        assert recovered.status_code == 200
        assert breaker.snapshot()["state"] == "closed"
        assert breaker.snapshot()["label"] == "正常"

    http_client.reset_shared_rate_limiters()
    try:
        shared = http_client.get_shared_circuit_breaker(config.TRONCLASS_HOST)
        for _ in range(3):
            shared.record_status(429)
        status = SessionVault(resolve_paths()).status()
        assert status["circuit_breakers"][config.TRONCLASS_HOST]["label"] == "已熔斷"
        assert status["circuit_breakers"][config.URP_HOST]["label"] == "正常"
    finally:
        http_client.reset_shared_rate_limiters()


def test_circuit_breaker_counts_403_responses() -> None:
    breaker = CircuitBreaker(name=config.URP_HOST, threshold=3, cooldown_seconds=60.0)
    for _ in range(3):
        breaker.record_status(403)
    snapshot = breaker.snapshot()
    assert snapshot["state"] == "open"
    assert snapshot["label"] == "已熔斷"
    assert snapshot["last_failure_status"] == 403


def test_urp_requests_use_retry_backoff_and_circuit_breaker(isolated_env: Path) -> None:
    vault = SessionVault(resolve_paths())
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(200, text="ok")

    urp = UrpTimetableClient(vault, rate_limiter=RateLimiter(rpm=6000))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        resp = urp._follow_urp_url(client, f"https://{config.URP_HOST}/page")
    assert resp.status_code == 200
    assert attempts == 2


def test_disable_tools_env_and_minimal_profile(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        server_mod.DISABLE_TOOLS_ENV,
        "get_academic_records, get_tuition_bills,get_capabilities",
    )
    srv = server_mod.build_server(paths=resolve_paths(), vault=SessionVault(resolve_paths()))
    names = {tool.name for tool in asyncio.run(srv.list_tools())}
    assert "get_academic_records" not in names
    assert "get_tuition_bills" not in names
    assert "get_capabilities" in names

    denied = asyncio.run(srv.call_tool("get_academic_records", {}))
    assert denied.is_error is True
    assert _tool_payload(denied)["error"]["code"] == "tool_disabled"

    caps = _tool_payload(asyncio.run(srv.call_tool("get_capabilities", {})))
    assert caps["disabled_tool_count"] == 2
    assert "disabled_tools" not in caps
    dumped_caps = json.dumps(caps, ensure_ascii=False)
    assert "get_academic_records" not in dumped_caps
    assert "get_tuition_bills" not in dumped_caps
    assert "get_academic_records" not in caps["authenticated_tools"]
    assert "get_tuition_bills" not in caps["authenticated_tools"]
    enumerated = {"get_capabilities"} | set(caps["public_tools"]) | set(caps["authenticated_tools"])
    assert enumerated == names

    monkeypatch.delenv(server_mod.DISABLE_TOOLS_ENV, raising=False)
    minimal = server_mod.build_server(
        paths=resolve_paths(),
        vault=SessionVault(resolve_paths()),
        profile="minimal",
    )
    minimal_names = {tool.name for tool in asyncio.run(minimal.list_tools())}
    assert set(server_mod.MINIMAL_PROFILE_DISABLED_TOOLS).isdisjoint(minimal_names)
    assert "list_courses" in minimal_names
    denied_minimal = asyncio.run(minimal.call_tool("get_tuition_bills", {}))
    assert denied_minimal.is_error is True

    parsed = cli._build_parser().parse_args(["serve", "--profile", "minimal"])
    assert parsed.profile == "minimal"
