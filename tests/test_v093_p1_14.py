"""Regression tests for Issue #13 P1-14 room booking redirect handling."""

from __future__ import annotations

import importlib.util
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from cityu_tronclass_mcp import config
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "v093_p1_14_room_helper",
        Path(__file__).with_name("test_urp_rooms.py"),
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.RoomMockServer


def _seed_vault() -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(
                    name="ASP.NET_SessionId",
                    value="urp-session",
                    domain=config.URP_HOST,
                )
            ],
            auth_method="browser_sso",
        )
    )
    return vault


def _freeze_room_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)


def _client_with_redirect(
    mock: Any,
    *,
    status: int,
    location: str,
    record_application: bool = False,
    form_name: str = "圖書館（氹仔校區）研討室借用申請",
) -> UrpServicesClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            mock.post_paths.append(request.url.path)
            if record_application:
                app_no = str(9000 + len(mock.my_applications) + 1)
                mock.my_applications.append((app_no, form_name))
            return httpx.Response(status, headers={"Location": location})
        return mock.handler(request)

    return UrpServicesClient(
        _seed_vault(),
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )


def _book(client: UrpServicesClient) -> dict[str, Any]:
    return client.book_seminar_room(
        "taipa",
        "2026-12-19",
        "10:00",
        "11:00",
        "HLG101",
    )


def test_p1_14_uppercase_workflow_my_redirect_does_not_confirm_a_new_number(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    client = _client_with_redirect(
        mock,
        status=302,
        location=f"https://{config.URP_HOST}/URP/ICAN/Workflow/My",
        record_application=True,
    )

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert "9002" in {app_no for app_no, _ in mock.my_applications}


def test_p1_14_uppercase_workflow_my_redirect_without_new_application_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    client = _client_with_redirect(
        mock,
        status=302,
        location=f"https://{config.URP_HOST}/URP/ICAN/Workflow/My",
    )

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


def test_p1_14_same_domain_detail_redirect_and_new_number_remain_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    client = _client_with_redirect(
        mock,
        status=302,
        location="/urp/ican/workflow/9002/history-task",
        record_application=True,
    )

    with pytest.raises(AppError) as unknown:
        _book(client)
    assert unknown.value.code == "booking_result_unknown"
    assert "較高申請編號" in unknown.value.message
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
    assert "9002" in {app_no for app_no, _ in mock.my_applications}


def test_p1_14_same_domain_detail_redirect_without_new_application_is_unknown(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    mock.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    client = _client_with_redirect(
        mock,
        status=302,
        location="/urp/ican/workflow/8000/history-task",
    )

    with pytest.raises(AppError) as unknown:
        _book(client)

    assert unknown.value.code == "booking_result_unknown"
    assert "切勿自動重試" in unknown.value.hint
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1


@pytest.mark.parametrize(
    "location",
    [
        "/signin",
        "/URP/SignIn?ReturnUrl=%2Furp%2Fican%2Fworkflow%2Fnew",
        "/user/login",
        "https://tcidentity.cityu.edu.mo/auth/realms/cityu/protocol/cas/login",
    ],
)
def test_p1_14_login_redirects_raise_needs_browser_sso(
    location: str,
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_room_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    mock = RoomMockServer()
    client = _client_with_redirect(mock, status=302, location=location)

    with pytest.raises(AppError) as login:
        _book(client)

    assert login.value.code == "needs_browser_sso"
    assert mock.post_paths.count("/urp/ican/workflow/new") == 1
