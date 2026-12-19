"""Regression tests for Issue #12 P0 findings."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import (
    browser_login,
    cli,
    config,
    http_server,
    library_login,
    privacy,
)
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp import vault as vault_mod
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.library_account import LibraryAccountClient, _format_loan
from cityu_tronclass_mcp.library_login import save_preserving_library
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
)


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "issue12_room_helper",
        Path(__file__).with_name("test_urp_rooms.py"),
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.RoomMockServer


def _seed_vault(cookies: list[StoredCookie], **kwargs: Any) -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=cookies,
            auth_method=kwargs.pop("auth_method", "browser_sso"),
            account_hint=kwargs.pop("account_hint", ""),
            login_lineage_id=kwargs.pop("login_lineage_id", ""),
            **kwargs,
        )
    )
    return vault


def test_p0_1_docker_compose_supplies_download_public_url_and_vault_key() -> None:
    compose = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8")
    assert "CITYU_TRONCLASS_MCP_PUBLIC_URL" in compose
    assert "http://127.0.0.1:8765" in compose
    assert "CITYU_TRONCLASS_MCP_VAULT_KEY" in compose
    assert "image: cityu-tronclass-mcp:0.9.1" in compose


def test_p0_2_insecure_http_public_url_is_explicitly_allowed(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _seed_vault([StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)])
    http_cli = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(lambda _r: httpx.Response(404)))

    with pytest.raises(AppError) as rejected:
        DownloadLinkBroker(
            vault,
            http_client=http_cli,
            tronclass=TronClassClient(http_cli),
            cache_dir=config.resolve_paths().cache_dir,
            public_base_url="http://192.168.1.10:8765",
            allow_local_server=False,
        )
    assert rejected.value.code == "insecure_download_public_url"

    broker = DownloadLinkBroker(
        vault,
        http_client=http_cli,
        tronclass=TronClassClient(http_cli),
        cache_dir=config.resolve_paths().cache_dir,
        public_base_url="http://192.168.1.10:8765",
        allow_local_server=False,
        allow_insecure_http=True,
    )
    try:
        issued = broker.issue(upload_id=1, course_id=2, filename="a.pdf")
        assert issued["download_url"].startswith("http://192.168.1.10:8765/downloads/")
    finally:
        broker.close()

    token = "http-security-strong-token-987654"
    monkeypatch.setenv(http_server.HTTP_TOKEN_ENV, token)
    monkeypatch.setattr("uvicorn.run", lambda *_a, **_k: None)
    rc = cli.main(
        [
            "serve",
            "--transport",
            "streamable-http",
            "--host",
            "192.168.1.10",
            "--allow-remote",
            "--insecure-http",
            "--public-url",
            "http://192.168.1.10:8765",
            "--allowed-hosts",
            "192.168.1.10",
        ]
    )
    assert rc == 0


def test_p0_3_fingerprints_use_stable_lineage_not_rolling_cookies(isolated_env: Path) -> None:
    class FakeRooms:
        def book_seminar_room(self, **kwargs: object) -> dict[str, object]:
            return {
                "ok": True,
                "status": "submitted" if kwargs.get("submit", True) else "preview",
                "campus": "taipa",
                "date": "2026-12-19",
                "start_time": "10:00",
                "end_time": "11:00",
                "room_id": "HLG101",
                "purpose": "自習",
            }

    class FakeLib:
        def __init__(self, vault: SessionVault) -> None:
            self.vault = vault
            self.calls: list[tuple[bool, bool]] = []
            self.loans = [{"loan_id": "L1", "can_renew": True}, {"loan_id": "L2", "can_renew": True}]

        def renew_loans(
            self,
            *,
            loan_id: str = "",
            renew_all: bool = False,
            submit: bool = True,
        ) -> dict[str, Any]:
            self.calls.append((renew_all, submit))
            if not submit:
                # Simulate a rolling Set-Cookie arriving during the pre-submit refresh.
                if self.calls.count((True, False)) >= 2:
                    self.vault.update_cookies(
                        lambda current: current.model_copy(
                            update={
                                "cookies": [
                                    StoredCookie(
                                        name="JSESSIONID",
                                        value=f"rotated-{len(self.calls)}",
                                        domain=config.PRIMO_HOST,
                                    )
                                ]
                            }
                        )
                    )
                return {"ok": True, "status": "preview", "loans": list(self.loans)}
            return {"ok": True, "status": "submitted", "renewed_count": len(self.loans)}

    vault = _seed_vault(
        [
            StoredCookie(name="ASP.NET_SessionId", value="urp-1", domain=config.URP_HOST),
            StoredCookie(name="session", value="tc-1", domain=config.TRONCLASS_HOST),
            StoredCookie(name="JSESSIONID", value="primo-1", domain=config.PRIMO_HOST),
        ],
        account_hint="B22****01",
        login_lineage_id="lineage-A",
    )
    fake_lib = FakeLib(vault)
    srv = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        urp_services=FakeRooms(),  # type: ignore[arg-type]
        library_account=fake_lib,  # type: ignore[arg-type]
    )

    # renew_all preview -> rolling cookie during pre-submit preview -> still succeeds.
    prev = asyncio.run(srv.call_tool("preview_library_renewal", {"renew_all": True}))
    assert prev.is_error is False
    renew_token = prev.structured_content["confirmation_token"]  # type: ignore[index]
    done = asyncio.run(
        srv.call_tool(
            "renew_library_loans",
            {"renew_all": True, "confirmation_token": renew_token},
        )
    )
    assert done.is_error is False
    assert done.structured_content["status"] == "submitted"  # type: ignore[index]
    assert any(c.value.startswith("rotated-") for c in (vault.load() or SessionRecord(auth_method="x")).cookies)

    # An unrelated read-only tool rotating TronClass cookies does not burn a booking token.
    room_prev = asyncio.run(
        srv.call_tool(
            "preview_seminar_room_booking",
            {
                "campus": "taipa",
                "date": "2026-12-19",
                "start_time": "10:00",
                "end_time": "11:00",
                "room_id": "HLG101",
            },
        )
    )
    assert room_prev.is_error is False
    room_token = room_prev.structured_content["confirmation_token"]  # type: ignore[index]
    vault.update_cookies(
        lambda current: current.model_copy(
            update={
                "cookies": [
                    *current.cookies,
                    StoredCookie(name="session", value="tc-rolled", domain=config.TRONCLASS_HOST),
                ]
            }
        )
    )
    booked = asyncio.run(
        srv.call_tool(
            "book_seminar_room",
            {
                "campus": "taipa",
                "date": "2026-12-19",
                "start_time": "10:00",
                "end_time": "11:00",
                "room_id": "HLG101",
                "confirmation_token": room_token,
            },
        )
    )
    assert booked.is_error is False

    # A bogus token must be rejected before any network/preview call.
    calls_before = len(fake_lib.calls)
    bogus = asyncio.run(
        srv.call_tool(
            "renew_library_loans",
            {"renew_all": True, "confirmation_token": "bogus"},
        )
    )
    assert bogus.is_error is True
    assert bogus.structured_content["error"]["code"] == "confirmation_invalid"  # type: ignore[index]
    assert len(fake_lib.calls) == calls_before


def test_p0_4_primo_string_booleans_and_camelcase_sections(isolated_env: Path) -> None:
    for raw, expected in (("N", False), ("false", False), ("0", False), ("Y", True), ("true", True), (True, True)):
        loan = _format_loan({"id": "L1", "canRenew": raw})
        assert loan["can_renew"] is expected

    vault = _seed_vault([StoredCookie(name="JSESSIONID", value="p1", domain=config.PRIMO_HOST)])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/myaccount/loans"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "hasAlerts": "N",
                    "data": {
                        "loans": {
                            "loan": [
                                {"id": "L1", "canRenew": "N"},
                                {"id": "L2", "canRenew": "false"},
                                {"id": "L3", "canRenew": "0"},
                                {"id": "L4", "canRenew": "Y"},
                            ],
                            "showMore": ["Y"],
                            "historicLoans": "N",
                        }
                    },
                },
            )
        if request.url.path.endswith("/myaccount/blocks_messages"):
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "blocksMessages": {
                            "blockMessage": [{"message": "Blocked"}]
                        }
                    },
                },
            )
        return httpx.Response(404)

    acct = LibraryAccountClient(vault, transport=httpx.MockTransport(handler))
    loans = acct.get_loans()
    assert [item["can_renew"] for item in loans["loans"]] == [False, False, False, True]
    assert loans["has_more"] is True
    assert loans["historic_loans_available"] is False
    assert loans["has_alerts"] is False
    blocks = acct.get_blocks()
    assert blocks["count"] == 1
    assert blocks["items"][0]["message"] == "Blocked"

    # Missing historicLoans defaults to False rather than True.
    vault2 = _seed_vault([StoredCookie(name="JSESSIONID", value="p2", domain=config.PRIMO_HOST)])
    acct2 = LibraryAccountClient(
        vault2,
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={"status": "ok", "data": {"loans": {"loan": [{"id": "L1", "canRenew": "N"}]}}},
            )
        ),
    )
    assert acct2.get_loans()["historic_loans_available"] is False


def test_p0_5_room_booking_requires_positive_confirmation(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)
    RoomMockServer = _room_mock_cls()
    vault = _seed_vault([StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST)])

    def svc(mock: Any) -> UrpServicesClient:
        return UrpServicesClient(vault, rpm=6000, transport=httpx.MockTransport(mock.handler))

    def book(client: UrpServicesClient) -> dict[str, Any]:
        return client.book_seminar_room("taipa", "2026-12-19", "10:00", "11:00", "HLG101")

    # Unknown dict, empty JSON body, and old same-room application are not evidence of success.
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"foo": "bar"}
    with pytest.raises(AppError) as unknown_dict:
        book(svc(mock))
    assert unknown_dict.value.code == "booking_result_unknown"

    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = ""
    mock.workflow_post_content_type = "application/json"
    with pytest.raises(AppError) as empty_body:
        book(svc(mock))
    assert empty_body.value.code == "booking_result_unknown"

    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.my_applications = [("8000", "HLG101 研討室借用申請")]
    mock.workflow_post_raw_text = ""
    mock.workflow_post_content_type = "application/json"
    with pytest.raises(AppError) as historical:
        book(svc(mock))
    assert historical.value.code == "booking_result_unknown"

    # Explicit JSON failure flags are rejected.
    for body in (
        {"status": False, "message": "失敗"},
        {"success": "false"},
        {"ok": 0},
        {"Result": False},
    ):
        mock = RoomMockServer()
        mock.record_successful_booking = False
        mock.workflow_post_json = body
        with pytest.raises(AppError) as rejected:
            book(svc(mock))
        assert rejected.value.code == "urp_booking_failed"

    # Explicit JSON success still succeeds even if the list endpoint cannot be read.
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_json = {"success": True}
    assert book(svc(mock))["status"] == "submitted"

    # Gateway timeout is unknown, not definite failure.
    for status in (502, 504):
        mock = RoomMockServer()
        mock.workflow_post_status = status
        mock.record_successful_booking = False
        with pytest.raises(AppError) as gateway:
            book(svc(mock))
        assert gateway.value.code == "booking_result_unknown"
        assert mock.post_paths.count("/urp/ican/workflow/new") == 1

    # Success HTML containing console.error or hidden validation markup is not a failure
    # when a new application appears in the list.
    mock = RoomMockServer()
    mock.workflow_post_raw_text = (
        "<html><script>console.error('ignore me')</script>"
        '<body><span style="display:none">日期格式錯誤</span>OK</body></html>'
    )
    mock.workflow_post_content_type = "text/html; charset=utf-8"
    assert book(svc(mock))["status"] == "submitted"

    # A visible rejection page is still a definite failure.
    mock = RoomMockServer()
    mock.record_successful_booking = False
    mock.workflow_post_raw_text = '<html><body><div class="alert-danger">超過借用次數</div></body></html>'
    mock.workflow_post_content_type = "text/html"
    with pytest.raises(AppError) as html_rejected:
        book(svc(mock))
    assert html_rejected.value.code == "urp_booking_failed"


def test_p0_6_keyring_chainer_cannot_fall_back_to_plaintext(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    plaintext_calls: list[str] = []
    global_calls: list[str] = []

    class PlaintextAlt:
        __module__ = "keyrings.alt.file"

        def get_password(self, _service: str, _account: str) -> str | None:
            plaintext_calls.append("get")
            return None

        def set_password(self, _service: str, _account: str, _pw: str) -> None:
            plaintext_calls.append("set")

        def delete_password(self, _service: str, _account: str) -> None:
            plaintext_calls.append("delete")

    class NativeReadOnly:
        __module__ = "keyring.backends.secretservice"

        def get_password(self, _service: str, _account: str) -> str | None:
            return None

        def set_password(self, _service: str, _account: str, _pw: str) -> None:
            raise NotImplementedError

        def delete_password(self, _service: str, _account: str) -> None:
            raise NotImplementedError

    class FakeChainer:
        __module__ = "keyring.backends.chainer"

        def __init__(self) -> None:
            self.backends = [NativeReadOnly(), PlaintextAlt()]

    def fail_global(*_args: object, **_kwargs: object) -> None:
        global_calls.append("called")
        raise AssertionError("global keyring API must not be used")

    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: FakeChainer())
    monkeypatch.setattr(vault_mod.keyring, "get_password", fail_global)
    monkeypatch.setattr(vault_mod.keyring, "set_password", fail_global)
    monkeypatch.setattr(vault_mod.keyring, "delete_password", fail_global)

    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )
    assert vault.status()["key_backend"] == "fallback_file"
    assert plaintext_calls == []
    assert global_calls == []

    # clear() must also resolve the safe backend directly and never touch PlaintextAlt.
    assert vault.clear() is True
    assert plaintext_calls == []
    assert global_calls == []

    # A writable native backend inside Chainer is used directly; plaintext stays untouched.
    native_store: dict[str, str] = {}
    native_calls: list[str] = []

    class NativeWritable:
        __module__ = "keyring.backends.secretservice"

        def get_password(self, service: str, account: str) -> str | None:
            native_calls.append("get")
            return native_store.get(f"{service}:{account}")

        def set_password(self, service: str, account: str, pw: str) -> None:
            native_calls.append("set")
            native_store[f"{service}:{account}"] = pw

        def delete_password(self, service: str, account: str) -> None:
            native_calls.append("delete")
            native_store.pop(f"{service}:{account}", None)

    class WritableChainer:
        __module__ = "keyring.backends.chainer"

        def __init__(self) -> None:
            self.backends = [NativeWritable(), PlaintextAlt()]

    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: WritableChainer())
    vault2 = SessionVault(config.resolve_paths())
    vault2.save(
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc2", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
        )
    )
    assert vault2.status()["key_backend"] == "keyring"
    assert native_store
    assert plaintext_calls == []
    assert global_calls == []
    vault2.clear()
    assert native_store == {}
    assert plaintext_calls == []


def test_p0_7_library_cookie_merge_prefers_new_import_and_isolates_accounts(
    isolated_env: Path,
) -> None:
    vault = SessionVault(config.resolve_paths())
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="old-tc", domain=config.TRONCLASS_HOST),
            StoredCookie(name="OLD_PRIMO", value="old-primo", domain=config.PRIMO_HOST),
            StoredCookie(name="STALE", value="stale", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_hint="B21****11",
        login_lineage_id="lineage-old",
    )
    vault.save(existing)

    incoming = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="new-tc", domain=config.TRONCLASS_HOST),
            StoredCookie(name="NEW_PRIMO", value="new-primo", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_hint="B21****11",
        login_lineage_id="lineage-new",
    )
    merged = save_preserving_library(vault, incoming)
    by_name = {c.name: c.value for c in merged.cookies}
    assert by_name == {"session": "new-tc", "NEW_PRIMO": "new-primo"}
    assert merged.login_lineage_id == "lineage-new"

    # Different student: never inherit A's (even valid) library cookie.
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="JSESSIONID", value="valid-a", domain=config.PRIMO_HOST),
            ],
            auth_method="browser_sso",
            account_hint="B21****11",
        )
    )
    merged_b = save_preserving_library(
        vault,
        SessionRecord(
            cookies=[StoredCookie(name="session", value="tc-b", domain=config.TRONCLASS_HOST)],
            auth_method="browser_sso",
            account_hint="B22****99",
        ),
    )
    assert {c.domain for c in merged_b.cookies} == {config.TRONCLASS_HOST}

    # Same account without new Primo cookies: preserve only non-expired old Primo cookies.
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="VALID", value="keep", domain=config.PRIMO_HOST),
                StoredCookie(
                    name="EXPIRED",
                    value="drop",
                    domain=config.PRIMO_HOST,
                    expires=int(time.time()) - 60,
                ),
            ],
            auth_method="browser_sso",
            account_hint="B21****11",
        )
    )
    merged_same = save_preserving_library(
        vault,
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc-new", domain=config.TRONCLASS_HOST),
                StoredCookie(name="evil", value="x", domain="evil.example.com"),
            ],
            auth_method="browser_sso",
            account_hint="B21****11",
        ),
    )
    names = {c.name for c in merged_same.cookies}
    assert names == {"session", "VALID"}


def test_p0_8_browser_tabs_cookie_tombstones_and_library_retry(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for url in (
        "brave://settings",
        "chrome-extension://abcdefg/popup.html",
        f"https://{config.PRIMO_HOST}/discovery/account?vid=x",
        f"https://{config.LIBRARY_CAS_HOST}/cas/login",
        "https://login.live.com/oauth20_authorize.srf",
        "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "https://evil.example.com/steal",
    ):
        assert library_login._is_allowed_library_tab(url) == browser_login._is_allowed_cdp_tab_url(url)
    assert browser_login._is_allowed_cdp_tab_url("brave://settings") is True
    assert browser_login._is_allowed_cdp_tab_url("chrome-extension://abc/popup.html") is True
    assert browser_login._is_allowed_cdp_tab_url(f"https://{config.PRIMO_HOST}/discovery/account") is True
    assert browser_login._is_allowed_cdp_tab_url("https://evil.example.com/x") is False

    raw = [
        {
            "name": "session",
            "value": "deleted",
            "domain": ".tronclass.cityu.edu.mo",
            "path": "/",
            "expires": 0,
            "session": False,
        },
        {
            "name": "session",
            "value": "valid",
            "domain": "tronclass.cityu.edu.mo",
            "path": "/",
            "expires": 4102444800,
            "session": True,
        },
        {
            "name": "old",
            "value": "expired",
            "domain": "tronclass.cityu.edu.mo",
            "path": "/",
            "expires": 1,
        },
    ]
    filtered = browser_login.filter_allowed_cdp_cookies(raw)
    assert [(c.name, c.value) for c in filtered] == [("session", "valid")]
    assert filtered[0].expires == 4102444800

    # Both login flows disable session restore to avoid cross-flow tab conflicts.
    captured: list[list[str]] = []

    class ClosedProc:
        pid = 12345

        def poll(self) -> int:
            return 1

    def fake_popen(cmd: list[str], **_kwargs: object) -> ClosedProc:
        captured.append(cmd)
        return ClosedProc()

    fake_subprocess = type(
        "FakeSubprocessModule",
        (),
        {"DEVNULL": subprocess.DEVNULL, "Popen": staticmethod(fake_popen)},
    )
    monkeypatch.setattr(browser_login, "find_system_browser", lambda _p="": Path("/bin/echo"))
    monkeypatch.setattr(browser_login, "_pick_free_port", lambda: 9500)
    monkeypatch.setattr(browser_login, "subprocess", fake_subprocess)
    monkeypatch.setattr(browser_login, "_terminate_browser_tree", lambda _p: None)
    with pytest.raises(AppError):
        browser_login.login_via_browser(timeout_seconds=30, ephemeral=True)
    assert "--disable-restore-session-state" in captured[-1]

    monkeypatch.setattr(library_login, "find_system_browser", lambda _p="": Path("/bin/echo"))
    monkeypatch.setattr(library_login, "_pick_free_port", lambda: 9501)
    monkeypatch.setattr(library_login, "subprocess", fake_subprocess)
    monkeypatch.setattr(library_login, "_terminate_browser_tree", lambda _p: None)
    monkeypatch.setattr(library_login, "_cdp_close_browser", lambda *_a: None)
    with pytest.raises(AppError):
        library_login.login_library_via_browser(timeout_seconds=30, ephemeral=True)
    assert "--disable-restore-session-state" in captured[-1]

    # A failed first verification is retried after the cooldown, not locked for 240s.
    verify_calls = 0
    now_mono = [0.0]

    class RunningProc:
        pid = 54321

        def poll(self) -> None:
            return None

    running_subprocess = type(
        "RunningSubprocessModule",
        (),
        {"DEVNULL": subprocess.DEVNULL, "Popen": staticmethod(lambda *_a, **_k: RunningProc())},
    )
    monkeypatch.setattr(library_login, "subprocess", running_subprocess)
    monkeypatch.setattr(
        library_login,
        "_list_cdp_pages",
        lambda _port: [
            {
                "url": f"https://{config.PRIMO_HOST}/discovery/account",
                "webSocketDebuggerUrl": "ws://127.0.0.1:9503/devtools/page/PRIMO",
            }
        ],
    )
    monkeypatch.setattr(
        library_login,
        "_cdp_get_cookies",
        lambda _ws: [
            {
                "name": "JSESSIONID",
                "value": "primo-session",
                "domain": config.PRIMO_HOST,
                "path": "/",
            }
        ],
    )

    def verify_twice(_cookies: list[StoredCookie]) -> bool:
        nonlocal verify_calls
        verify_calls += 1
        return verify_calls >= 2

    def advance(_seconds: float) -> None:
        now_mono[0] += 6.0

    monkeypatch.setattr(library_login, "_verify_primo_cookies", verify_twice)
    monkeypatch.setattr(library_login.time, "monotonic", lambda: now_mono[0])
    monkeypatch.setattr(library_login.time, "sleep", advance)
    vault = SessionVault(config.resolve_paths())
    record = library_login.login_library_via_browser(timeout_seconds=30, ephemeral=True, vault=vault)
    assert verify_calls == 2
    assert any(c.value == "primo-session" for c in record.cookies)
    assert record.login_lineage_id


def test_p0_9_app_path_privacy_nested_names_html_and_video_visits(isolated_env: Path) -> None:
    app = TronClassClient._sanitize_app_entry(
        {
            "name": "選科小表",
            "url": (
                "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login?"
                "service=https%3A%2F%2Furp.cityu.edu.mo%2FClassSelectWeb%2FClassList%2F"
                "StudentClassList%2FB22091234"
            ),
        }
    )
    assert "B22091234" not in app["target_path"]
    assert "{uid}" in app["target_path"]

    scrubbed = privacy.scrub_sensitive_fields(
        {
            "login_name": "student_login",
            "chinese_name": "陳大文",
            "first_name": "Tai",
            "last_name": "Man",
            "avatar_big_url": "https://example.test/avatar.jpg",
            "phone_no": "12345678",
            "tel": "87654321",
            "email1": "student@example.test",
            "user": {"profile": {"name": "Nested Name"}},
        }
    )
    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in (
        "student_login",
        "陳大文",
        "Tai",
        "Man",
        "avatar.jpg",
        "12345678",
        "87654321",
        "student@example.test",
        "Nested Name",
    ):
        assert secret not in dumped
    assert scrubbed["user"]["profile"]["name"] == "<redacted>"

    assert privacy.html_to_plain_text("Use std::vector<int> here") == "Use std::vector<int> here"
    assert privacy.html_to_plain_text("<p>Hello <b>world</b></p>") == "Hello world"

    vault = _seed_vault([StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            return httpx.Response(
                200,
                text="<html><body><script>globalData = { user: { id: 85584 } };</script></body></html>",
            )
        if request.url.path == "/api/stat/students/85584/courses/49190":
            return httpx.Response(
                200,
                json={
                    "study_completeness": 10,
                    "course_avg": {"attendance": 90},
                    "student_stats": {"attendance": 80},
                },
            )
        if request.url.path == "/api/stat/courses/49190/video-visit":
            return httpx.Response(
                200,
                json=[
                    {
                        "video_id": 9,
                        "duration": 300,
                        "watched": 120,
                        "userId": 85584,
                        "createdById": 85584,
                        "displayName": "Private Student",
                    }
                ],
            )
        return httpx.Response(404)

    tc = TronClassClient(
        TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    )
    result = tc.get_course_learning_analytics(49190)
    visits = result["video_visits"]
    assert visits and visits[0]["video_id"] == 9
    visits_dump = json.dumps(visits, ensure_ascii=False)
    assert "85584" not in visits_dump
    assert "Private Student" not in visits_dump
