"""Real encrypted local state and deterministic, synthetic upstream observations."""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet

from cityu_tronclass_mcp.changes import RETENTION_DAYS, ChangeStore, PreviewStore
from cityu_tronclass_mcp.config import TRONCLASS_HOST, URP_HOST, VAULT_KEY_ENV
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.learning_tasks import get_learning_tasks
from cityu_tronclass_mcp.vault import (
    SessionRecord,
    SessionVault,
    StoredCookie,
    account_key_from_identifier,
)

Row = dict[str, Any]


def _user(account: str = "first", login: str = "login-a") -> SessionRecord:
    return SessionRecord(
        auth_method="test",
        account_key=account_key_from_identifier(account),
        login_lineage_id=login,
        account_hint="same-hint",
        cookies=[
            StoredCookie(name="session", domain=host, value="private-session")
            for host in (TRONCLASS_HOST, URP_HOST)
        ],
    )


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> SessionVault:
    monkeypatch.delenv(VAULT_KEY_ENV, raising=False)
    vault = SessionVault()
    vault.save(_user())
    return vault


def _state(vault: SessionVault) -> str:
    with vault.change_session() as session:
        return session.cipher.decrypt(vault.changes_file.read_bytes()).decode()


def _tasks(*rows: Row, **kwargs: Any) -> Row:
    return {
        "ok": True,
        "coverage": {"complete": True, "checked_course_ids": [7]},
        "tasks": list(rows),
        **kwargs,
    }


def _task(key: str = "assignment:7:1", **kwargs: Any) -> Row:
    return {"key": key, "course_id": 7, "title": "Exercise", "status": "unknown", **kwargs}


def _class(**kwargs: Any) -> Row:
    return {
        "date": "2027-01-04",
        "course_name": "Fine arts",
        "instructor": "Private teacher",
        "start_time": "09:00",
        "end_time": "10:00",
        "is_cancelled": False,
        "location": "Room A",
        "session_tag": "",
        **kwargs,
    }


def _week(*rows: Row, **kwargs: Any) -> Row:
    return {
        "ok": True,
        "has_more_sessions": False,
        "sessions_offset": 0,
        "session_count": len(rows),
        "sessions": list(rows),
        "weeks_scanned": 1,
        "selected_week_number": 1,
        "academic_year": "2026",
        "semester_code": "10:20",
        "covered_dates": ["2027-01-04", "2027-01-05"],
        **kwargs,
    }


def _observe(store: ChangeStore, source: str, result: Row, **scope: Any) -> Row:
    return store.observe(source, scope=scope, fetch=lambda: result)


def test_learning_tasks_flow_keeps_only_selected_metadata(vault: SessionVault) -> None:
    class Course:
        due = "2027-01-07"
        body = "Private homework instructions"
        make_up = False

        def list_todos(self) -> Row:
            return {"todos": []}

        def list_course_assignments(self, **_: Any) -> Row:
            return {
                "homework_activities": [
                    {
                        "id": 5,
                        "submitted": False,
                        "title": "Exercise",
                        "end_time": self.due,
                        "data": {"description": self.body},
                        "need_make_up": self.make_up,
                        "can_make_up_homework": True,
                        "make_up_closed_time": "2027-01-10",
                    }
                ],
                "meta": {"total": 1},
            }

    course = Course()
    store = ChangeStore(vault)
    query = {
        "start_date": "2027-01-01",
        "end_date": "2027-01-31",
        "task_type": "assignment",
        "course_ids": [7],
    }

    def fetch() -> Row:
        return get_learning_tasks(course, **query)

    assert not vault.changes_file.exists()
    create = store.observe("tasks", scope=query, fetch=fetch)
    assert create["state"] == "baseline_created" and create["changes"] == []
    assert create["previous_observed_at"] is None and create["observed_count"] == 1
    assert b"Exercise" not in vault.changes_file.read_bytes()
    if os.name == "posix":
        assert vault.changes_file.stat().st_mode & 0o077 == 0
    assert course.body not in _state(vault)
    course.due, course.body, course.make_up = "2027-01-08", "New private homework", True
    compared = ChangeStore(SessionVault()).observe("tasks", scope=query, fetch=fetch)
    assert compared["state"] == "compared"
    assert compared["previous_observed_at"] == create["observed_at"]
    (change,) = compared["changes"]
    assert change["kind"] == "modified"
    assert {"requirements", "follow_up", "due_at", "need_make_up"} <= set(change["fields"])
    assert change["old"]["due_at"].startswith("2027-01-07")
    assert change["new"]["due_at"].startswith("2027-01-08")
    assert change["new"]["follow_up"][0]["due_at"].startswith("2027-01-10")
    assert course.body not in str(compared)
    assert store.observe("tasks", scope=query, fetch=fetch)["change_count"] == 0


@pytest.mark.parametrize(
    "result",
    [
        _tasks(_task(), coverage={"complete": False}),
        _tasks(_task(), coverage={"complete": True, "gaps": [{"reason": "rate_limit"}]}),
        _tasks(_task(), coverage={"complete": True, "unchecked_course_ids": [7]}),
        _tasks(_task(), count=2),
        _tasks(_task(), has_more=True),
        _tasks(_task(), ok=False),
        _tasks(_task(key="")),
        _tasks(_task(), _task(status="completed")),
        {"ok": True, "tasks": []},
    ],
)
def test_incomplete_or_ambiguous_task_reads_do_not_advance(vault: SessionVault, result: Row) -> None:
    store = ChangeStore(vault)
    first = _observe(store, "tasks", _tasks(_task()))
    original = vault.changes_file.read_bytes()
    response = _observe(store, "tasks", result)
    assert response["state"] == "incomplete"
    assert response["change_count"] is None and not response["baseline_updated"]
    assert vault.changes_file.read_bytes() == original
    resumed = _observe(store, "tasks", _tasks(_task("assignment:7:2")))
    assert resumed["previous_observed_at"] == first["observed_at"]
    assert [item["kind"] for item in resumed["changes"]] == ["first_seen", "not_seen"]


def test_scope_isolation_and_nonrepeat(vault: SessionVault) -> None:
    active, limited = ChangeStore(vault), ChangeStore(vault, disabled={"list_course_exams"})
    window = {"start_date": "2027-02-01", "end_date": "2027-02-14"}
    coverage = {"complete": True, "checked_course_ids": [8, 7]}
    a = _tasks(_task(), scope=window, coverage=coverage)
    b = _tasks(scope={**window, "end_date": "2027-02-15"}, coverage=coverage)
    assert _observe(active, "tasks", a, course_ids=[7, 8])["state"] == "baseline_created"
    assert _observe(active, "tasks", a, course_ids=[8, 7])["state"] == "compared"
    assert _observe(limited, "tasks", a, course_ids=[8, 7])["state"] == "baseline_created"
    assert _observe(active, "tasks", b, course_ids=[8, 7])["state"] == "baseline_created"
    assert _observe(active, "tasks", a, course_ids=[7])["state"] == "incomplete"
    assert (
        _observe(active, "tasks", _tasks(_task(), scope=window), course_ids=[7])["state"]
        == "baseline_created"
    )
    assert _observe(active, "tasks", a, course_ids=[7, 8])["changes"] == []


def test_timetable_tracks_rooms_status_and_only_candidate_moves(vault: SessionVault) -> None:
    store = ChangeStore(vault)
    _observe(store, "timetable", _week(_class()))
    room = _observe(store, "timetable", _week(_class(location="Room B")))
    assert room["changes"][0]["fields"] == ["location"]
    assert room["changes"][0]["old"]["location"] == "Room A"
    assert "Private teacher" not in _state(vault)
    moved = _class(date="2027-01-05", location="Room B")
    (change,) = _observe(store, "timetable", _week(moved))["changes"]
    assert change["kind"] == "possible_reschedule" and change["confirmed"] is False
    cancelled = {**moved, "session_tag": "停課", "is_cancelled": True}
    (change,) = _observe(store, "timetable", _week(cancelled))["changes"]
    assert change["fields"] == ["is_cancelled", "session_tag"]
    assert change["old"]["is_cancelled"] is False and change["new"]["is_cancelled"] is True
    assert _observe(store, "timetable", _week(cancelled))["change_count"] == 0
    makeup = _observe(store, "timetable", _week(cancelled, _class(session_tag="補課")))
    assert makeup["changes"][0]["kind"] == "first_seen"
    assert _observe(store, "timetable", _week(selected_week_number=2))["state"] == "baseline_created"
    assert _observe(store, "timetable", _week(academic_year="2025"))["state"] == "baseline_created"


def test_timetable_does_not_pair_ambiguous_rows_or_names_alone(vault: SessionVault) -> None:
    store = ChangeStore(vault)
    _observe(store, "timetable", _week(_class(instructor="")))
    changed = _observe(store, "timetable", _week(_class(instructor="", date="2027-01-05")))
    assert {row["kind"] for row in changed["changes"]} == {"first_seen", "not_seen"}
    _observe(store, "timetable", _week(_class(), _class(start_time="10:00", end_time="11:00")))
    changed = _observe(store, "timetable", _week(_class(date="2027-01-05")))
    assert [r["kind"] for r in changed["changes"]] == ["first_seen", "not_seen", "not_seen"]


@pytest.mark.parametrize(
    "partial",
    [
        {"has_more_sessions": True},
        {"sessions_offset": 1},
        {"session_count": 3},
        {"returned_sessions": 4},
        {"weeks_scanned": 0},
        {"covered_dates": []},
        {"covered_dates": ["2027-01-05"]},
    ],
)
def test_partial_timetable_never_replaces_complete_baseline(vault: SessionVault, partial: Row) -> None:
    store = ChangeStore(vault)
    _observe(store, "timetable", _week(_class()))
    encrypted = vault.changes_file.read_bytes()
    assert _observe(store, "timetable", _week(_class(location="B"), **partial))["state"] == "incomplete"
    assert encrypted == vault.changes_file.read_bytes()


def _content(*rows: Row) -> Row:
    return {
        "ok": True,
        "coverage": {"complete": True, "sources": [{"course_id": 7, "complete": True}]},
        "items": list(rows),
    }


def test_materials_distinguish_permissions_locations_and_possible_replacement(vault: SessionVault) -> None:
    store = ChangeStore(vault)
    row = {
        "course_id": 7,
        "upload_id": 5,
        "activity_id": 4,
        "name": "Lab notes",
        "allow_download": True,
        "download_url": "https://example.org/private",
        "token": "never-store",
    }
    other = {**row, "activity_id": 6}
    baseline = _observe(store, "materials", _content(row, row, other))
    assert baseline["observed_count"] == 2
    revised = {**row, "allow_download": False}
    (change,) = _observe(store, "materials", _content(revised, other))["changes"]
    assert change["fields"] == ["allow_download"]
    replaced = {**row, "upload_id": 9}
    (change,) = _observe(store, "materials", _content(replaced, other))["changes"]
    assert change["kind"] == "possible_replacement" and change["confirmed"] is False
    assert change["old"]["upload_id"] == 5 and change["new"]["upload_id"] == 9
    assert "never-store" not in _state(vault) and "example.org" not in _state(vault)


def test_announcement_changes_store_digests_and_no_bodies(vault: SessionVault) -> None:
    store = ChangeStore(vault)
    a = {"id": 3, "name": "draft pdf"}
    b = {"id": 5, "name": "second pdf"}
    row = {
        "course_id": 0,
        "id": 3,
        "title": "Quiz https://example.org/private",
        "content": "explanation",
        "uploads": [a, b],
    }
    _observe(store, "announcements", _content(row))
    row["uploads"] = [b, a]
    assert _observe(store, "announcements", _content(row))["changes"] == []
    revised = {**row, "content": "replacement text", "uploads": [b]}
    (change,) = _observe(store, "announcements", _content(revised))["changes"]
    assert change["fields"] == ["attachments", "content"]
    for private in ("explanation", "replacement text", "example.org", "draft pdf", "second pdf"):
        assert private not in _state(vault) and private not in str(change)


def test_applications_compare_matching_numbers_even_after_a_gap(vault: SessionVault) -> None:
    now = [100.0]
    store = ChangeStore(vault, clock=lambda: now[0])
    row = {
        "application_no": "TEST-UNIQUE-NUMBER",
        "department": "Private dept",
        "status": "待審核",
        "form_name": "Room booking",
        "submitted_at": "2026-01-04",
        "detail_path": "/private/path",
    }
    first = _observe(store, "applications", {"ok": True, "count": 1, "applications": [row]})
    now[0] += 1
    gap = _observe(store, "applications", {"ok": True, "count": 0, "applications": []})
    assert not gap["changes"]
    now[0] += 1
    done = _observe(
        store, "applications", {"ok": True, "count": 1, "applications": [{**row, "status": "完成"}]}
    )
    (change,) = done["changes"]
    assert change["fields"] == ["status"] and change["previous_observed_at"] == first["observed_at"]
    for private in ("TEST-UNIQUE-NUMBER", "Private dept", "/private/path"):
        assert private not in _state(vault) and private not in str(change)
    assert "不等於獲批" in done["note"]


def test_failed_or_invalid_sources_never_move_baseline(vault: SessionVault) -> None:
    def throttled() -> Row:
        raise AppError("rate_limited", "throttled")

    store = ChangeStore(vault)
    _observe(store, "tasks", _tasks(_task()))
    raw = vault.changes_file.read_bytes()
    with pytest.raises(AppError, match="throttled"):
        store.observe("tasks", scope={}, fetch=throttled)
    with pytest.raises(AppError) as caught:
        store.observe("unknown", scope={}, fetch=lambda: pytest.fail("must not fetch"))
    assert caught.value.code == "invalid_source"
    blocked = ChangeStore(vault, disabled=["get_learning_tasks"])
    with pytest.raises(AppError) as caught:
        blocked.observe("tasks", scope={}, fetch=lambda: pytest.fail("must not fetch"))
    assert caught.value.code == "tool_disabled"
    assert vault.changes_file.read_bytes() == raw
    assert blocked.clear("tasks")["cleared_scopes"] == 1
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "baseline_created"


def test_racing_clear_even_before_first_write(vault: SessionVault) -> None:
    store = ChangeStore(vault)

    def clear_before_return() -> Row:
        with ThreadPoolExecutor() as pool:
            pool.submit(ChangeStore(SessionVault()).clear, "tasks").result(timeout=10)
        return _tasks(_task())

    with pytest.raises(AppError) as caught:
        store.observe("tasks", scope={}, fetch=clear_before_return)
    assert caught.value.code == "changes_superseded"
    assert store.clear("tasks")["cleared_scopes"] == 0


def test_other_process_can_clear_without_waiting_for_network(vault: SessionVault) -> None:
    store = ChangeStore(vault)
    _observe(store, "tasks", _tasks(_task()))
    _observe(store, "timetable", _week(_class()))

    def clear_while_fetching() -> Row:
        code = (
            "from cityu_tronclass_mcp.vault import SessionVault;"
            "from cityu_tronclass_mcp.changes import ChangeStore;"
            "assert ChangeStore(SessionVault()).clear('tasks')['cleared_scopes'] == 1"
        )
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        subprocess.run([sys.executable, "-c", code], check=True, env=env, timeout=30)
        return _tasks(_task())

    with pytest.raises(AppError) as caught:
        store.observe("tasks", scope={}, fetch=clear_while_fetching)
    assert caught.value.code == "changes_superseded"
    assert _observe(store, "timetable", _week(_class()))["state"] == "compared"


def test_stale_fetch_never_overwrites_more_recent_result(vault: SessionVault) -> None:
    now = [100.0]
    store = ChangeStore(vault, clock=lambda: now[0])
    _observe(store, "tasks", _tasks(_task()))

    def advance() -> Row:
        _observe(store, "tasks", _tasks(_task(status="submitted")))
        return _tasks(_task())

    with pytest.raises(AppError) as caught:
        store.observe("tasks", scope={}, fetch=advance)
    assert caught.value.code == "changes_superseded"
    assert not _observe(store, "tasks", _tasks(_task(status="submitted")))["changes"]
    now[0] -= 1
    with pytest.raises(AppError) as caught:
        _observe(store, "tasks", _tasks(_task()))
    assert caught.value.code == "changes_clock_error"
    now[0] = 100 + RETENTION_DAYS * 86400
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "baseline_created"


def test_new_login_binding_key_rotation_logout_and_no_hint_collision(
    vault: SessionVault,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, previews = ChangeStore(vault), PreviewStore(vault)
    _observe(store, "tasks", _tasks(_task()))
    pid = previews.issue(previews.owner(), {"tasks": []})["preview_id"]
    vault.save(_user(login="new-login"))
    with pytest.raises(AppError) as caught:
        previews.get(pid)
    assert caught.value.code == "preview_invalid"
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "compared"
    vault.save(_user("second", "new-login"))
    assert not vault.changes_file.exists()
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "baseline_created"
    monkeypatch.setenv(VAULT_KEY_ENV, Fernet.generate_key().decode())
    vault.save(_user("second", "new-login"))
    assert not vault.changes_file.exists()
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "baseline_created"
    assert vault.clear(clear_cache=False)
    assert not vault.changes_file.exists()


def test_failed_key_rotation_restores_original_login_binding(
    vault: SessionVault,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ChangeStore(vault)
    _observe(store, "tasks", _tasks(_task()))
    monkeypatch.setenv(VAULT_KEY_ENV, Fernet.generate_key().decode())
    with pytest.raises(AppError) as caught:
        _observe(store, "tasks", _tasks(_task()))
    assert caught.value.code == "vault_corrupted"
    monkeypatch.delenv(VAULT_KEY_ENV)
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "compared"


def test_no_linking_legacy_sessions_by_hint_alone(vault: SessionVault) -> None:
    legacy = _user().model_copy(update={"account_key": "", "login_lineage_id": ""})
    vault.save(legacy)
    _observe(ChangeStore(vault), "tasks", _tasks(_task()))
    different = legacy.model_copy(deep=True)
    different.cookies[0].value = "different"
    vault.save(different)
    assert not vault.changes_file.exists()


def test_switch_mid_request_and_invalid_login(vault: SessionVault) -> None:
    store = ChangeStore(vault)

    def change_login() -> Row:
        SessionVault().save(_user("other", "other-login"))
        return _tasks(_task())

    with pytest.raises(AppError) as caught:
        store.observe("tasks", scope={}, fetch=change_login)
    assert caught.value.code == "session_changed"
    assert not vault.changes_file.exists()
    _observe(store, "timetable", _week(_class()))
    record = vault.load()
    assert record
    vault.record_session_check(record, URP_HOST, valid=False)
    raw = vault.changes_file.read_bytes()
    with pytest.raises(AppError) as caught:
        _observe(store, "timetable", _week())
    assert caught.value.code == "not_authenticated"
    assert vault.changes_file.read_bytes() == raw
    assert store.clear("timetable")["state"] == "cleared"


def test_corrupted_or_symlinked_baseline_is_never_followed(vault: SessionVault, tmp_path: Path) -> None:
    vault.changes_file.write_bytes(b"not a valid baseline")
    with pytest.raises(AppError) as caught:
        _observe(ChangeStore(vault), "tasks", _tasks(_task()))
    assert caught.value.code == "changes_unavailable"
    assert vault.changes_file.read_bytes() == b"not a valid baseline"
    if os.name != "posix":
        return
    outsider = tmp_path / "elsewhere"
    outsider.write_text("keep me")
    vault.changes_file.unlink()
    vault.changes_file.symlink_to(outsider)
    with pytest.raises(AppError) as caught:
        ChangeStore(vault).clear("tasks")
    assert caught.value.code == "vault_permissions_failed"
    assert outsider.read_text() == "keep me"


def test_preview_is_private_exact_bounded_and_expires(vault: SessionVault) -> None:
    now = [0.0]
    store = PreviewStore(vault, clock=lambda: now[0])
    data = _tasks(_task())
    owner = store.owner()
    preview = store.issue(owner, data)
    pid = preview["preview_id"]
    data["tasks"][0]["title"] = "changed"
    copy = store.get(pid)
    assert copy["tasks"][0]["title"] == "Exercise"
    copy["tasks"].clear()
    assert len(store.get(pid)["tasks"]) == 1
    assert not vault.changes_file.exists()
    now[0] += preview["preview_expires_in_seconds"]
    with pytest.raises(AppError) as caught:
        store.get(pid)
    assert caught.value.code == "preview_invalid"
    pid = store.issue(owner, data)["preview_id"]
    for _ in range(8):
        store.issue(owner, data)
    with pytest.raises(AppError):
        store.get(pid)
    vault.save(_user(login="renewed"))
    with pytest.raises(AppError) as caught:
        store.issue(owner, data)
    assert caught.value.code == "session_changed"
    vault.clear()
    with pytest.raises(AppError) as caught:
        store.owner()
    assert caught.value.code == "not_authenticated"


def test_retention_applies_to_individual_application_rows_and_inactive_scopes(vault: SessionVault) -> None:
    now = [100.0]
    store = ChangeStore(vault, clock=lambda: now[0])
    row = {"application_no": 42, "form_name": "Retained form", "status": "waiting"}
    _observe(store, "applications", {"ok": True, "count": 1, "applications": [row]})
    _observe(store, "timetable", _week(_class()))
    now[0] += (RETENTION_DAYS - 1) * 86400
    _observe(store, "applications", {"ok": True, "count": 0, "applications": []})
    assert "Retained form" in _state(vault)
    now[0] += 86400
    _observe(store, "tasks", _tasks(_task()))
    assert "Retained form" not in _state(vault) and "Fine arts" not in _state(vault)
    assert _observe(store, "timetable", _week(_class()))["state"] == "baseline_created"


def test_size_limit_keeps_previous_good_observation(
    vault: SessionVault, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cityu_tronclass_mcp import changes

    store = ChangeStore(vault)
    _observe(store, "tasks", _tasks(_task()))
    raw = vault.changes_file.read_bytes()
    monkeypatch.setattr(changes, "_MAX_BYTES", len(raw) + 10)
    rows = _tasks(*[_task(str(i)) for i in range(100)])
    with pytest.raises(AppError) as too_big:
        _observe(store, "tasks", rows)
    assert too_big.value.code == "changes_too_large"
    assert vault.changes_file.read_bytes() == raw
    previews = PreviewStore(vault)
    with pytest.raises(AppError) as huge_preview:
        previews.issue(previews.owner(), rows)
    assert huge_preview.value.code == "preview_too_large"


def test_eviction_is_visible_and_disjoint_observations_do_not_clobber_one_another(
    vault: SessionVault,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from threading import Barrier

    from cityu_tronclass_mcp import changes

    barrier = Barrier(2)
    now = [100.0]

    def refresh(source, data):
        def fetch():
            barrier.wait(timeout=10)
            return data

        return ChangeStore(SessionVault(), clock=lambda: now[0]).observe(source, scope={}, fetch=fetch)

    with ThreadPoolExecutor() as threads:
        one = threads.submit(refresh, "tasks", _tasks(_task()))
        two = threads.submit(refresh, "timetable", _week(_class()))
        for future in [one, two]:
            assert future.result(timeout=15)["state"] == "baseline_created"
    store = ChangeStore(vault, clock=lambda: now[0])
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "compared"
    now[0] += 1
    assert _observe(store, "timetable", _week(_class()))["state"] == "compared"
    monkeypatch.setattr(changes, "_MAX_SCOPES", 2)
    result = _observe(store, "applications", {"ok": True, "count": 0, "applications": []})
    assert result["evicted_oldest_scope"]
    assert _observe(store, "tasks", _tasks(_task()))["state"] == "baseline_created"


def test_external_titles_cannot_persist_authorization_headers_or_capabilities(vault: SessionVault) -> None:
    title = "BASIC 2-DIMENSIONAL DESIGN Authorization: Bearer hide-me /downloads/capability"
    _observe(ChangeStore(vault), "tasks", _tasks(_task(title=title)))
    saved = _state(vault)
    assert "BASIC 2-DIMENSIONAL DESIGN" in saved
    assert "hide-me" not in saved and "capability" not in saved
