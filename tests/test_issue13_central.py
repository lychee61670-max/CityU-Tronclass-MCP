"""Regression tests for v0.9.1 audit fixes owned by the server/confirmation layer."""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import importlib.util
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from cryptography.fernet import Fernet

from cityu_tronclass_mcp import clients as clients_mod
from cityu_tronclass_mcp import config, privacy, setup_web
from cityu_tronclass_mcp import server as server_mod
from cityu_tronclass_mcp import urp_room_booking as room_booking_mod
from cityu_tronclass_mcp.auth import KeycloakCasAuth
from cityu_tronclass_mcp.confirmation import ConfirmationStore
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.ics_export import write_ics_file
from cityu_tronclass_mcp.library_login import merge_library_cookies
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.urp_services import UrpServicesClient
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    export_portable_session,
    import_portable_session,
)


def _tool_payload(result: Any) -> dict[str, Any]:
    assert result.structured_content is None
    assert result.content
    assert result.content[0].type == "text"
    payload = json.loads(result.content[0].text)
    assert isinstance(payload, dict)
    return payload


def _seed_vault(cookies: list[StoredCookie], **kwargs: Any) -> SessionVault:
    vault = SessionVault(config.resolve_paths())
    vault.save(
        SessionRecord(
            cookies=cookies,
            auth_method=str(kwargs.pop("auth_method", "browser_sso")),
            account_hint=str(kwargs.pop("account_hint", "")),
            **kwargs,
        )
    )
    return vault


def _room_mock_cls() -> Any:
    spec = importlib.util.spec_from_file_location(
        "issue13_room_helper",
        Path(__file__).with_name("test_urp_rooms.py"),
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.RoomMockServer


def _freeze_macau_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 8, 0, tzinfo=ZoneInfo("Asia/Macau"))
    monkeypatch.setattr("cityu_tronclass_mcp.urp_rooms.macau_now", lambda: fixed)
    monkeypatch.setattr("cityu_tronclass_mcp.urp_services.macau_now", lambda: fixed)


def test_confirmation_store_dedupes_per_action_and_preserves_mismatch() -> None:
    store = ConfirmationStore(max_pending=2)
    t1 = store.issue("a", "p1")["confirmation_token"]
    t2 = store.issue("a", "p2")["confirmation_token"]
    t1_refreshed = store.issue("a", "p1")["confirmation_token"]
    assert t1_refreshed != t1

    with pytest.raises(AppError) as old:
        store.consume(t1, "a", "p1")
    assert old.value.code == "confirmation_invalid"

    # Another action has its own quota and is not blocked by "a" being full.
    tb = store.issue("b", "x")["confirmation_token"]
    with pytest.raises(AppError) as full:
        store.issue("a", "p3")
    assert full.value.code == "confirmation_limit_exceeded"

    with pytest.raises(AppError) as mismatch:
        store.consume(t1_refreshed, "a", "wrong")
    assert mismatch.value.code == "confirmation_mismatch"
    # The mismatch did not destroy the valid token.
    store.consume(t1_refreshed, "a", "p1")
    with pytest.raises(AppError) as replay:
        store.consume(t1_refreshed, "a", "p1")
    assert replay.value.code == "confirmation_invalid"
    store.consume(t2, "a", "p2")
    store.consume(tb, "b", "x")


def test_renew_all_rejects_incomplete_previews_and_recovers_unused_token(
    isolated_env: Path,
) -> None:
    class FakeLibrary:
        def __init__(self) -> None:
            self.preview_payload: dict[str, Any] = {
                "ok": True,
                "status": "preview",
                "loans": [{"loan_id": "L1"}],
            }
            self.submit_calls = 0

        def renew_loans(
            self,
            *,
            loan_id: str = "",
            renew_all: bool = False,
            submit: bool = True,
            expected_loan_ids: list[str] | None = None,
            expected_session: str | None = None,
        ) -> dict[str, Any]:
            if not submit:
                return dict(self.preview_payload)
            self.submit_calls += 1
            return {"ok": True, "status": "submitted", "renewed_count": 1}

    vault = _seed_vault(
        [StoredCookie(name="JSESSIONID", value="p1", domain=config.PRIMO_HOST)],
        library_lineage_id="lib-1",
    )
    fake = FakeLibrary()
    srv = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        library_account=fake,  # type: ignore[arg-type]
        allow_local_download_server=False,
    )

    for payload in (
        {"ok": True, "status": "preview", "loans": [{"loan_id": "L1"}], "has_more": True},
        {"ok": True, "status": "preview", "loans": [{"title": "missing id"}]},
        {"ok": True, "status": "preview", "loans": []},
    ):
        fake.preview_payload = payload
        failed = asyncio.run(srv.call_tool("preview_library_renewal", {"renew_all": True}))
        assert failed.is_error is True
        assert _tool_payload(failed)["error"]["code"] == "renewal_preview_incomplete"

    fake.preview_payload = {"ok": True, "status": "preview", "loans": [{"loan_id": "L1"}]}
    preview = asyncio.run(srv.call_tool("preview_library_renewal", {"renew_all": True}))
    assert preview.is_error is False
    token = _tool_payload(preview)["confirmation_token"]

    fake.preview_payload = {
        "ok": True,
        "status": "preview",
        "loans": [{"loan_id": "L1"}],
        "has_more": True,
    }
    incomplete_submit = asyncio.run(
        srv.call_tool("renew_library_loans", {"renew_all": True, "confirmation_token": token})
    )
    assert incomplete_submit.is_error is True
    assert _tool_payload(incomplete_submit)["error"]["code"] == "renewal_preview_incomplete"
    assert fake.submit_calls == 0

    # The token was not burned by the incomplete pre-submit read.
    fake.preview_payload = {"ok": True, "status": "preview", "loans": [{"loan_id": "L1"}]}
    done = asyncio.run(
        srv.call_tool("renew_library_loans", {"renew_all": True, "confirmation_token": token})
    )
    assert done.is_error is False
    assert fake.submit_calls == 1


def test_domain_lineages_isolate_confirmations_and_minimal_profile(
    isolated_env: Path,
) -> None:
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

    class FakeLibrary:
        def renew_loans(
            self,
            *,
            loan_id: str = "",
            renew_all: bool = False,
            submit: bool = True,
            expected_loan_ids: list[str] | None = None,
            expected_session: str | None = None,
        ) -> dict[str, Any]:
            if not submit:
                return {
                    "ok": True,
                    "status": "preview",
                    "loans": [{"loan_id": "L1"}],
                }
            return {"ok": True, "status": "submitted", "renewed_count": 1}

    vault = _seed_vault(
        [
            StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST),
            StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST),
            StoredCookie(name="JSESSIONID", value="primo", domain=config.PRIMO_HOST),
        ],
        login_lineage_id="legacy",
        tronclass_lineage_id="tc-A",
        library_lineage_id="lib-A",
    )
    srv = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        urp_services=FakeRooms(),  # type: ignore[arg-type]
        library_account=FakeLibrary(),  # type: ignore[arg-type]
        allow_local_download_server=False,
    )

    room_args = {
        "campus": "taipa",
        "date": "2026-12-19",
        "start_time": "10:00",
        "end_time": "11:00",
        "room_id": "HLG101",
        "purpose": "自習",
    }
    room_prev = asyncio.run(srv.call_tool("preview_seminar_room_booking", room_args))
    room_token = _tool_payload(room_prev)["confirmation_token"]
    lib_prev = asyncio.run(srv.call_tool("preview_library_renewal", {"renew_all": True}))
    lib_token = _tool_payload(lib_prev)["confirmation_token"]

    record = vault.load()
    assert record is not None
    vault.save(
        record.model_copy(
            update={
                "library_lineage_id": "lib-B",
                "login_lineage_id": "legacy-2",
            }
        )
    )

    # Library login lineage changes must not invalidate an in-flight URP booking token.
    room_done = asyncio.run(
        srv.call_tool("book_seminar_room", {**room_args, "confirmation_token": room_token})
    )
    assert room_done.is_error is False

    # Conversely the library token is bound to the library lineage and becomes stale.
    stale_lib = asyncio.run(
        srv.call_tool(
            "renew_library_loans",
            {"renew_all": True, "confirmation_token": lib_token},
        )
    )
    assert stale_lib.is_error is True
    assert _tool_payload(stale_lib)["error"]["code"] == "confirmation_mismatch"

    fresh_lib = asyncio.run(srv.call_tool("preview_library_renewal", {"renew_all": True}))
    fresh_token = _tool_payload(fresh_lib)["confirmation_token"]
    record = vault.load()
    assert record is not None
    vault.save(record.model_copy(update={"tronclass_lineage_id": "tc-B"}))
    lib_done = asyncio.run(
        srv.call_tool(
            "renew_library_loans",
            {"renew_all": True, "confirmation_token": fresh_token},
        )
    )
    assert lib_done.is_error is False

    minimal = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        profile="minimal",
        allow_local_download_server=False,
    )
    names = {tool.name for tool in asyncio.run(minimal.list_tools())}
    assert "get_course_attendance" not in names


def test_room_booking_consume_timing_snapshot_filtering_and_lock(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_macau_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    vault = _seed_vault(
        [StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST)],
        tronclass_lineage_id="tc-room",
    )
    mock = RoomMockServer()
    client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(mock.handler),
    )
    srv = server_mod.build_server(
        paths=config.resolve_paths(),
        vault=vault,
        urp_services=client,
        allow_local_download_server=False,
    )
    args = {
        "campus": "taipa",
        "date": "2026-12-19",
        "start_time": "10:00",
        "end_time": "11:00",
        "room_id": "HLG101",
        "purpose": "自習",
    }
    preview = asyncio.run(srv.call_tool("preview_seminar_room_booking", args))
    assert preview.is_error is False
    token = _tool_payload(preview)["confirmation_token"]

    # A read-only precheck failure must not consume the valid confirmation token.
    mock.available_room_ids = ["HLG102"]
    failed = asyncio.run(
        srv.call_tool("book_seminar_room", {**args, "confirmation_token": token})
    )
    assert failed.is_error is True
    assert _tool_payload(failed)["error"]["code"] == "room_unavailable"
    mock.available_room_ids = None
    done = asyncio.run(
        srv.call_tool("book_seminar_room", {**args, "confirmation_token": token})
    )
    assert done.is_error is False
    replay = asyncio.run(
        srv.call_tool("book_seminar_room", {**args, "confirmation_token": token})
    )
    assert replay.is_error is True
    assert _tool_payload(replay)["error"]["code"] == "confirmation_invalid"

    # Unrelated historical rows without numeric prefixes must not poison the snapshot.
    mock2 = RoomMockServer()
    mock2.my_applications = [("WF8000", "在學證明申請")]
    mock2.workflow_post_json = {}
    client2 = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(mock2.handler),
    )
    assert client2.book_seminar_room(**args)["status"] == "submitted"

    # An unrelated new application after POST is not evidence of a successful booking.
    mock3 = RoomMockServer()
    mock3.record_successful_booking = False
    mock3.workflow_post_json = {}
    original_handler = mock3.handler

    def unrelated_after_post(request: httpx.Request) -> httpx.Response:
        resp = original_handler(request)
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            mock3.my_applications.append(("WF9000", "在學證明申請"))
        return resp

    client3 = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(unrelated_after_post),
    )
    with pytest.raises(AppError) as unrelated:
        client3.book_seminar_room(**args)
    assert unrelated.value.code == "booking_result_unknown"

    # A new row whose numeric number is not greater than the prior maximum is not new.
    mock4 = RoomMockServer()
    mock4.record_successful_booking = False
    mock4.my_applications = [("8000", "圖書館（氹仔校區）研討室借用申請")]
    mock4.workflow_post_json = {}
    original_handler4 = mock4.handler

    def lower_number_after_post(request: httpx.Request) -> httpx.Response:
        resp = original_handler4(request)
        if request.url.path == "/urp/ican/workflow/new" and request.method == "POST":
            mock4.my_applications.append(
                ("7999", "圖書館（氹仔校區）研討室借用申請")
            )
        return resp

    client4 = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lower_number_after_post),
    )
    with pytest.raises(AppError) as lower:
        client4.book_seminar_room(**args)
    assert lower.value.code == "booking_result_unknown"

    # Snapshot filtering keeps target-campus discussion rooms and ignores unrelated rows.
    snapshot = room_booking_mod.UrpRoomBookingMixin._application_snapshot(
        [
            {
                "application_no": "",
                "form_name": "在學證明申請",
                "detail_path": "/urp/ican/workflow/WF1/history-task",
            },
            {
                "application_no": "8000",
                "form_name": "圖書館（氹仔校區）研討室借用申請",
                "detail_path": "/urp/ican/workflow/8000/history-task",
            },
            {
                "application_no": "8001",
                "form_name": "研究生圖書資訊服務中心（金龍校區）研討室借用申請",
                "detail_path": "/urp/ican/workflow/8001/history-task",
            },
        ],
        campus_key="taipa",
    )
    assert snapshot == {"/urp/ican/workflow/8000/history-task": "8000"}
    after = {
        **(snapshot or {}),
        "/urp/ican/workflow/9002/history-task": "9002",
    }
    assert room_booking_mod._has_new_confirmed_application(snapshot, after) is True
    lower_after = {
        **(snapshot or {}),
        "/urp/ican/workflow/7999/history-task": "7999",
    }
    assert room_booking_mod._has_new_confirmed_application(snapshot, lower_after) is False
    nonnumeric_after = {
        **(snapshot or {}),
        "/urp/ican/workflow/WF9999/history-task": "",
    }
    assert (
        room_booking_mod._has_new_confirmed_application(snapshot, nonnumeric_after)
        is False
    )

    # Concurrent submissions are serialized across client instances.
    mock5 = RoomMockServer()
    original_handler5 = mock5.handler
    tracker_lock = threading.Lock()
    active_posts = 0
    max_active_posts = 0

    def slow_post_handler(request: httpx.Request) -> httpx.Response:
        nonlocal active_posts, max_active_posts
        is_post = request.url.path == "/urp/ican/workflow/new" and request.method == "POST"
        if is_post:
            with tracker_lock:
                active_posts += 1
                max_active_posts = max(max_active_posts, active_posts)
            time.sleep(0.05)
        try:
            return original_handler5(request)
        finally:
            if is_post:
                with tracker_lock:
                    active_posts -= 1

    transport = httpx.MockTransport(slow_post_handler)
    client_a = UrpServicesClient(vault, rpm=6000, transport=transport)
    client_b = UrpServicesClient(vault, rpm=6000, transport=transport)

    def submit_room(client_obj: UrpServicesClient, room_id: str) -> dict[str, Any]:
        return client_obj.book_seminar_room(
            "taipa",
            "2026-12-19",
            "10:00",
            "11:00",
            room_id,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(submit_room, client_a, "HLG101"),
            pool.submit(submit_room, client_b, "HLG103"),
        ]
        results = [future.result() for future in futures]
    assert all(result["status"] == "submitted" for result in results)
    assert max_active_posts == 1


def test_room_availability_step_past_date_and_errors(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze_macau_clock(monkeypatch)
    RoomMockServer = _room_mock_cls()
    vault = _seed_vault(
        [StoredCookie(name="ASP.NET_SessionId", value="urp", domain=config.URP_HOST)]
    )
    mock = RoomMockServer()
    client = UrpServicesClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(mock.handler),
    )

    invalid_step = client.get_seminar_room_availability(
        "taipa",
        "2026-12-19",
        "10:15",
        "11:15",
    )
    assert invalid_step["requested_slot"]["bookable_within_rules"] is False
    assert "10 分鐘" in invalid_step["message"]

    past = client.get_seminar_room_availability("taipa", "2026-12-17")
    assert past["in_booking_window"] is False
    assert past["rooms"] == []
    assert "已過去" in past["message"]

    with pytest.raises(AppError) as past_booking:
        client.book_seminar_room("taipa", "2026-12-17", "10:00", "11:00", "HLG101")
    assert past_booking.value.code == "date_not_bookable"


def test_debug_scrubber_ics_toctou_and_tool_schema(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    scrubbed = server_mod._scrub_debug_text(
        "Authorization: Bearer secret.token.value "
        "{'Cookie': 'session=abc; csrf=xyz'} "
        "https://127.0.0.1:8765/downloads/SECRET-TICKET"
    )
    for secret in (
        "secret.token.value",
        "session=abc",
        "csrf=xyz",
        "SECRET-TICKET",
    ):
        assert secret not in scrubbed

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.ics"
    outside.write_text("original", encoding="utf-8")
    symlink_target = allowed / "link.ics"
    symlink_target.symlink_to(outside)
    with pytest.raises(AppError) as symlink_error:
        write_ics_file(
            "replacement",
            symlink_target,
            overwrite=True,
            allowed_roots=[allowed],
        )
    assert symlink_error.value.code == "invalid_output_path"
    assert outside.read_text(encoding="utf-8") == "original"

    symlink_parent = allowed / "escaped"
    symlink_parent.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(AppError) as parent_error:
        write_ics_file(
            "replacement",
            symlink_parent / "new.ics",
            overwrite=True,
            allowed_roots=[allowed],
        )
    assert parent_error.value.code == "invalid_output_path"

    server = server_mod.build_server(
        paths=config.resolve_paths(),
        profile="full",
        allow_local_download_server=False,
    )
    tool = next(
        item
        for item in asyncio.run(server.list_tools())
        if item.name == "export_timetable_to_ics"
    )
    props = tool.input_schema["properties"]
    assert props["meetings"]["minItems"] == 1
    assert props["meetings"]["maxItems"] == 100
    exclude_array = props["exclude_dates"]["anyOf"][0]
    assert exclude_array["maxItems"] == 366


def test_build_release_checksum_verifier_requires_exact_nonempty_coverage(
    tmp_path: Path,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "issue13_build_release",
        Path(__file__).resolve().parents[1] / "scripts" / "build_release.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    dist = tmp_path / "dist"
    dist.mkdir()
    sums = dist / "SHA256SUMS.txt"
    sums.write_text("", encoding="utf-8")
    with pytest.raises(AssertionError):
        module.verify_checksums(dist)

    artifact = dist / "demo.whl"
    artifact.write_bytes(b"wheel")
    digest = hashlib.sha256(b"wheel").hexdigest()
    sums.write_text(f"{digest}  demo.whl\n", encoding="utf-8")
    module.verify_checksums(dist)

    (dist / "extra.tar.gz").write_bytes(b"extra")
    with pytest.raises(AssertionError):
        module.verify_checksums(dist)


def test_download_broker_duplicate_requests_do_not_exhaust_pool(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = _seed_vault(
        [StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
        login_lineage_id="lineage-download",
        account_key="account-download",
    )
    http_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    broker = DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        max_pending=3,
    )
    try:
        latest = ""
        for _ in range(10):
            latest = str(
                broker.issue(upload_id=1, course_id=2, filename="a.txt")["download_url"]
            ).rsplit("/", 1)[-1]
        assert broker.consume(latest).upload_id == 1

        # Filling the pool with duplicate requests for one resource must not block another.
        for _ in range(3):
            broker.issue(upload_id=10, course_id=20, filename="b.txt")
        broker.issue(upload_id=11, course_id=20, filename="c.txt")
        with pytest.raises(AppError) as full:
            broker.issue(upload_id=12, course_id=20, filename="d.txt")
        assert full.value.code == "download_ticket_limit"
    finally:
        broker.close()


def test_login_records_populate_domain_lineage_and_corrupt_meta_blocks_env_fallback(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    record = KeycloakCasAuth().import_cookie_header("session=abc123", verify=False)
    assert record.login_lineage_id
    assert record.tronclass_lineage_id == record.login_lineage_id

    paths = config.AppPaths(
        data_dir=tmp_path / "corrupt-data",
        cache_dir=tmp_path / "corrupt-cache",
    )
    paths.data_dir.mkdir(parents=True)
    (paths.data_dir / "vault.meta.json").write_text("{broken", encoding="utf-8")
    monkeypatch.setenv("CITYU_TRONCLASS_MCP_VAULT_KEY", "strong-env-key-123456789")
    with pytest.raises(AppError) as corrupt:
        SessionVault(paths).save(
            SessionRecord(
                cookies=[StoredCookie(name="session", value="abc", domain=config.TRONCLASS_HOST)],
                auth_method="browser_sso",
            )
        )
    assert corrupt.value.code == "vault_corrupted"
    assert not paths.fallback_key_file.exists()


def test_release_workflows_use_locked_builds_and_isolate_pypi_distributions() -> None:
    root = Path(__file__).resolve().parents[1]
    release = (root / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    ci = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")

    assert "packages-dir: pypi-dist/" in release
    assert "sha256sum -c SHA256SUMS.txt" in release
    assert "uv sync --locked --extra dev" in release
    assert "pip-audit" in ci
    assert "uv export --locked --no-dev" in ci
    assert "uv sync --locked --no-dev --no-editable" in dockerfile


def test_library_login_clears_unverifiable_tronclass_session() -> None:
    existing = SessionRecord(
        cookies=[
            StoredCookie(name="session", value="tc-a", domain=config.TRONCLASS_HOST),
            StoredCookie(name="ASP.NET_SessionId", value="urp-a", domain=config.URP_HOST),
            StoredCookie(name="JSESSIONID", value="primo-old", domain=config.PRIMO_HOST),
        ],
        auth_method="browser_sso",
        account_key="",
        tronclass_lineage_id="tc-a",
        library_lineage_id="lib-a",
    )
    merged = merge_library_cookies(
        existing,
        [StoredCookie(name="JSESSIONID", value="primo-b", domain=config.PRIMO_HOST)],
        library_account_key="library-key-b",
    )
    assert {cookie.domain for cookie in merged.cookies} == {config.PRIMO_HOST}
    assert merged.account_key == ""
    assert merged.account_hint == ""
    assert merged.tronclass_lineage_id == ""
    assert merged.library_account_key == "library-key-b"

    # A verified matching TronClass/URP identity still preserves the cross-subsystem session.
    existing.account_key = "library-key-a"
    merged_same = merge_library_cookies(
        existing,
        [StoredCookie(name="JSESSIONID", value="primo-a2", domain=config.PRIMO_HOST)],
        library_account_key="library-key-a",
    )
    assert config.TRONCLASS_HOST in {cookie.domain for cookie in merged_same.cookies}
    assert config.URP_HOST in {cookie.domain for cookie in merged_same.cookies}
    assert config.PRIMO_HOST in {cookie.domain for cookie in merged_same.cookies}


def test_external_download_tickets_dedupe_signed_url_variants(
    isolated_env: Path,
    tmp_path: Path,
) -> None:
    vault = _seed_vault(
        [StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
        login_lineage_id="lineage-external",
        account_key="account-external",
    )
    http_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(404)),
    )
    broker = DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
        max_pending=3,
    )
    try:
        links = [
            broker.issue_external_url(
                external_url=f"https://urp.cityu.edu.mo/Edurp.Web/Download/DOC1?sig={i}",
                filename="DOC1.pdf",
                allowed_hosts={config.URP_HOST},
                use_auth_cookies=False,
                resource_key="graduation_document:DOC1",
            )["download_url"]
            for i in range(5)
        ]
        assert links[-1].startswith("https://mcp.example.com/downloads/")
        # Different signed URLs for one document must not block a different upload.
        broker.issue(upload_id=99, course_id=100, filename="other.txt")
    finally:
        broker.close()


def test_client_config_json_permission_error_and_exact_runner_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restricted = tmp_path / "restricted.json"
    original_exists = Path.exists

    def guarded_exists(self: Path) -> bool:
        if self.name == "restricted.json":
            raise PermissionError("denied")
        return original_exists(self)

    monkeypatch.setattr(clients_mod.Path, "exists", guarded_exists)
    with pytest.raises(AppError) as io_error:
        clients_mod.connect_client(
            "cursor",
            apply=True,
            config_path_override=restricted,
        )
    assert io_error.value.code == "client_config_io_failed"

    conflicting = tmp_path / "conflicting.json"
    conflicting.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "cityu-tronclass": {
                        "command": "uvx",
                        "args": ["cityu-other"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(AppError) as runner_conflict:
        clients_mod.connect_client(
            "cursor",
            apply=True,
            config_path_override=conflicting,
        )
    assert runner_conflict.value.code == "client_config_conflict"


def test_privacy_deep_path_decoding_and_additional_personal_keys() -> None:
    sanitized = privacy.sanitize_path_identifiers(
        "/portal%2525253Fticket%25253DST-TEST-001"
    )
    assert "ST-TEST-001" not in sanitized
    assert "ticket" not in sanitized

    for key in ("studentCode", "userCode", "mobileNumber", "mobile_number"):
        assert privacy.is_sensitive_key(key)
    scrubbed = privacy.scrub_sensitive_fields(
        {
            "user": {
                "studentCode": "B22091234",
                "mobileNumber": "+853 61234567",
                "nameEn": "CHAN Tai Man",
            },
            "student": "陳大文",
        }
    )
    dumped = json.dumps(scrubbed, ensure_ascii=False)
    for secret in ("B22091234", "61234567", "CHAN Tai Man", "陳大文"):
        assert secret not in dumped


def test_materials_direct_html_login_page_is_rejected(
    isolated_env: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vault = _seed_vault(
        [StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
        login_lineage_id="lineage-materials",
        account_key="account-materials",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/uploads/1/blob":
            return httpx.Response(
                200,
                content=(
                    b"<html><body><form><input type='password' name='password'>"
                    b"<input name='csrf' value='secret-csrf'></form></body></html>"
                ),
                headers={"Content-Type": "text/html; charset=utf-8"},
            )
        return httpx.Response(404)

    http_client = TronClassHttpClient(
        vault,
        rpm=6000,
        transport=httpx.MockTransport(handler),
    )
    broker = DownloadLinkBroker(
        vault,
        http_client=http_client,
        tronclass=TronClassClient(http_client),
        cache_dir=tmp_path,
        public_base_url="https://mcp.example.com",
        allow_local_server=False,
    )
    monkeypatch.setattr(
        "cityu_tronclass_mcp.download_links.require_downloadable_upload",
        lambda *_args, **_kwargs: {
            "upload_id": 1,
            "name": "homework.pdf",
            "allow_download": True,
        },
    )
    try:
        link = broker.issue(upload_id=1, course_id=2, filename="homework.pdf")
        token = str(link["download_url"]).rsplit("/", 1)[-1]
        with pytest.raises(AppError) as rejected:
            broker.consume_and_prepare(token)
        assert rejected.value.code == "not_authenticated"
        assert not list(broker.cache_dir.glob(".agent_*.part"))
    finally:
        broker.close()


def test_portable_import_rotates_subsystem_lineages(isolated_env: Path, tmp_path: Path) -> None:
    vault = SessionVault(
        config.AppPaths(data_dir=tmp_path / "src-data", cache_dir=tmp_path / "src-cache")
    )
    vault.save(
        SessionRecord(
            cookies=[
                StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST),
                StoredCookie(name="JSESSIONID", value="primo", domain=config.PRIMO_HOST),
            ],
            auth_method="browser_sso",
            login_lineage_id="old-global",
            tronclass_lineage_id="old-tc",
            library_lineage_id="old-lib",
        )
    )
    bundle = export_portable_session(vault, "strong-passphrase-123")
    imported = import_portable_session(bundle, "strong-passphrase-123")
    assert imported.login_lineage_id != "old-global"
    assert imported.tronclass_lineage_id not in {"", "old-tc"}
    assert imported.library_lineage_id not in {"", "old-lib"}
    assert imported.tronclass_lineage_id != imported.library_lineage_id


def test_multi_keyring_backends_use_decrypting_key_and_skip_invalid(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import cityu_tronclass_mcp.vault as vault_mod

    monkeypatch.delenv("CITYU_TRONCLASS_MCP_DISABLE_KEYRING", raising=False)
    monkeypatch.delenv("CITYU_TRONCLASS_MCP_VAULT_KEY", raising=False)

    class Backend:
        __module__ = "keyring.backends.secretservice"

        def __init__(self, value: str | None) -> None:
            self.value = value

        def get_password(self, _service: str, _account: str) -> str | None:
            return self.value

        def set_password(self, _service: str, _account: str, value: str) -> None:
            self.value = value

        def delete_password(self, _service: str, _account: str) -> None:
            self.value = None

    class Chainer:
        __module__ = "keyring.backends.chainer"

        def __init__(self, backends: list[Backend]) -> None:
            self.backends = backends

    valid_k1 = Fernet.generate_key().decode("utf-8")
    valid_k2 = Fernet.generate_key().decode("utf-8")
    first = Backend(valid_k1)
    second = Backend(valid_k2)
    monkeypatch.setattr(vault_mod.keyring, "get_keyring", lambda: Chainer([first, second]))

    paths = config.AppPaths(data_dir=tmp_path / "keyring-data", cache_dir=tmp_path / "keyring-cache")
    paths.data_dir.mkdir(mode=0o700, parents=True)
    meta = paths.data_dir / "vault.meta.json"
    meta.write_text('{"key_backend": "keyring"}', encoding="utf-8")
    meta.chmod(0o600)
    original = SessionRecord(
        cookies=[StoredCookie(name="session", value="tc", domain=config.TRONCLASS_HOST)],
        auth_method="browser_sso",
        account_hint="before",
    )
    session_file = paths.session_file
    session_file.write_bytes(
        Fernet(valid_k2.encode("utf-8")).encrypt(original.model_dump_json().encode("utf-8"))
    )
    session_file.chmod(0o600)

    vault = SessionVault(paths)
    loaded = vault.load()
    assert loaded is not None and loaded.account_hint == "before"
    assert vault.update_cookies(
        lambda current: current.model_copy(update={"account_hint": "after"})
    )
    first.value = None
    reloaded = SessionVault(paths).load()
    assert reloaded is not None and reloaded.account_hint == "after"

    # A corrupt key in an earlier backend must not mask a valid key in a later backend.
    paths2 = config.AppPaths(data_dir=tmp_path / "keyring-data2", cache_dir=tmp_path / "keyring-cache2")
    paths2.data_dir.mkdir(mode=0o700, parents=True)
    meta2 = paths2.data_dir / "vault.meta.json"
    meta2.write_text('{"key_backend": "keyring"}', encoding="utf-8")
    meta2.chmod(0o600)
    session2 = paths2.session_file
    session2.write_bytes(
        Fernet(valid_k2.encode("utf-8")).encrypt(original.model_dump_json().encode("utf-8"))
    )
    session2.chmod(0o600)
    bad_first = Backend("not-a-valid-fernet-key")
    good_second = Backend(valid_k2)
    monkeypatch.setattr(
        vault_mod.keyring,
        "get_keyring",
        lambda: Chainer([bad_first, good_second]),
    )
    assert SessionVault(paths2).load() is not None


def test_setup_web_cannot_resurrect_after_external_cli_logout(
    isolated_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()

    class SlowAuth:
        def login_with_password(self, _username: str, _password: str) -> SessionRecord:
            entered.set()
            assert release.wait(timeout=5.0)
            return SessionRecord(
                cookies=[StoredCookie(name="session", value="resurrect", domain=config.TRONCLASS_HOST)],
                auth_method="keycloak_cas",
            )

        def login_retry_after_seconds(self) -> int:
            return 0

    vault = SessionVault(config.resolve_paths())
    srv = setup_web._make_setup_server(vault=vault, auth=SlowAuth(), port=0)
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
        result: dict[str, Any] = {}

        def slow_login() -> None:
            req = urllib.request.Request(
                base + "/api/login",
                data=urllib.parse.urlencode(
                    {
                        "csrf_token": csrf,
                        "username": "B22000000",
                        "password": "secret",
                    }
                ).encode(),
                headers={
                    "Origin": base,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "X-Setup-Token": srv.setup_token,
                },
                method="POST",
            )
            try:
                with opener.open(req, timeout=5.0) as response:
                    result["status"] = response.status
                    result["payload"] = json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                result["status"] = exc.code
                result["payload"] = json.loads(exc.read().decode("utf-8"))

        worker = threading.Thread(target=slow_login, daemon=True)
        worker.start()
        assert entered.wait(timeout=5.0)
        # Simulate a separate CLI process performing logout between login start and commit.
        vault.clear()
        release.set()
        worker.join(timeout=5.0)
        assert result["status"] == 400
        assert result["payload"]["error"]["code"] == "login_superseded"
        assert vault.load() is None
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5.0)
