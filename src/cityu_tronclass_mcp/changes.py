"""Opt-in, account-bound comparison of two observations and short-lived task previews."""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .config import TRONCLASS_HOST, URP_HOST
from .errors import AppError
from .privacy import scrub_private_text
from .vault import SessionVault

Row = dict[str, Any]
Rows = dict[str, Row]
RETENTION_DAYS = 30
_MAX_SCOPES = 32
_MAX_BYTES = 4 * 1024 * 1024
_SOURCES = {
    "tasks": ("get_learning_tasks", TRONCLASS_HOST),
    "timetable": ("get_my_timetable", URP_HOST),
    "materials": ("list_course_files", TRONCLASS_HOST),
    "announcements": ("list_announcements", TRONCLASS_HOST),
    "applications": ("list_my_service_applications", URP_HOST),
    "selection": ("get_course_selection_announcement", URP_HOST),
    "selection_list": ("get_course_selection_list", URP_HOST),
    "grades": ("get_academic_records", URP_HOST),
    "attendance": ("get_course_attendance", TRONCLASS_HOST),
    "evaluations": ("get_teaching_evaluations", URP_HOST),
}
_NOTES = {
    "applications": "只比對可見清單中曾觀測到的同一申請編號。完成不等於獲批。",
    "selection": "只比較當期階段和可見對象安排，不能由此認定個人選課資格或中選結果。",
    "selection_list": "僅比較同學期小表。首次看見或本次未見均不能證明正選、落選或退選。",
    "attendance": "僅比較 TronClass 本人點名紀錄。未見不代表撤銷，不能推算 Roomis 同步或考試資格。",
    "grades": "僅比較歷年成績頁的欄位變化。未見不代表撤回，grade_text 變動請另查原文核對。",
    "evaluations": "只比較可填問卷數目。同數目可能包含不同問卷，減少或為零不能證明已完成。",
}


def _encode(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _digest(value: Any) -> str:
    return hashlib.sha256(_encode(value)).hexdigest()


def _when(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, UTC).isoformat()


def _session_changed() -> AppError:
    return AppError("session_changed", "查詢期間登入已變更，請重新查詢。")


class PreviewStore:
    """Keep exact filtered snapshots in this server only, bound to the current login."""

    def __init__(
        self,
        vault: SessionVault,
        *,
        disabled: Iterable[str] = (),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._vault = vault
        self._policy = sorted(disabled)
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[str, float, bytes]] = {}

    def owner(self) -> str:
        with self._vault.change_session(TRONCLASS_HOST) as session:
            return _digest([session.owner, self._policy])

    def _prune(self, owner: str, now: float) -> None:
        for key, (bound, expires, _) in list(self._entries.items()):
            if bound != owner or expires <= now:
                del self._entries[key]

    def issue(self, owner: str, snapshot: Row) -> Row:
        raw = _encode(snapshot)
        if len(raw) > _MAX_BYTES:
            raise AppError("preview_too_large", "所選任務過多，請縮小日期或課程範圍。")
        with self._vault.change_session(TRONCLASS_HOST) as session, self._lock:
            if owner != _digest([session.owner, self._policy]):
                raise _session_changed()
            now = self._clock()
            self._prune(owner, now)
            if len(self._entries) >= 8:
                del self._entries[next(iter(self._entries))]
            key = secrets.token_urlsafe(24)
            self._entries[key] = owner, now + 300, session.cipher.encrypt(raw)
            return {"preview_id": key, "preview_expires_in_seconds": 300}

    def get(self, preview_id: str) -> Row:
        with self._vault.change_session(TRONCLASS_HOST) as session, self._lock:
            self._prune(_digest([session.owner, self._policy]), self._clock())
            item = self._entries.get(preview_id)
            if item is None:
                raise AppError("preview_invalid", "預覽已過期、已被替換或不屬於此會話，請重新查詢。")
            return json.loads(session.cipher.decrypt(item[2]))


def _value(value: Any) -> Any:
    """Project a bounded scalar, never a nested object or capability URL."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("invalid_scalar")
    if value is None or isinstance(value, int | float):
        return value
    if not isinstance(value, str):
        raise ValueError("invalid_scalar")
    return scrub_private_text(" ".join(value[:1024].split()), "<redacted>")[:256]


def _pick(row: Row, *fields: str) -> Row:
    return {name: _value(row.get(name)) for name in fields}


def _identifier(value: Any) -> str:
    if not isinstance(value, str | int) or isinstance(value, bool):
        raise ValueError("missing_id")
    raw = str(value).strip()
    if not raw or len(raw) > 512 or raw in {"<redacted>", "<truncated>"}:
        raise ValueError("missing_id")
    return raw


def _project(source: str, row: Row, fingerprint: Callable[[bytes], str]) -> tuple[str, Row]:
    """Use only the normalised, permission-checked source. Never save a full response."""
    if source == "tasks":
        key = _digest([row.get("course_id"), _identifier(row.get("key"))])
        item = _pick(
            row,
            "key",
            "course_id",
            "type",
            "title",
            "start_at",
            "start_date",
            "start_precision",
            "due_at",
            "due_precision",
            "status",
            "submitted",
            "completed",
            "need_make_up",
            "can_make_up_homework",
            "limit_time_raw",
        )
        item["follow_up"] = [
            _pick(action, "action", "due_at", "due_precision")
            for action in row.get("actions", [])
            if action["action"] != "deadline"
        ]
        item["_requirements"] = _digest(row.get("requirement_digest"))
    elif source == "timetable":
        day = date.fromisoformat(row["date"])
        course = _identifier(row["course_name"])
        teacher = str(row.get("instructor") or "").strip()
        start, end = _identifier(row["start_time"]), _identifier(row["end_time"])
        key = fingerprint(_encode([day.isoformat(), start, end, course, teacher]))
        item = _pick(
            row, "course_name", "date", "start_time", "end_time", "location", "session_tag", "is_cancelled"
        )
        # A matching name alone cannot identify a rescheduled session.
        if teacher and not item["is_cancelled"] and not item["session_tag"]:
            item["_family"] = fingerprint(_encode([course, teacher, day.isocalendar()[:2]]))
    elif source == "materials":
        location = [_identifier(row["course_id"]), row.get("module_id"), row.get("activity_id")]
        key = _digest([*location, _identifier(row["upload_id"])])
        item = _pick(
            row,
            "course_id",
            "upload_id",
            "module_id",
            "activity_id",
            "name",
            "size",
            "type",
            "created_at",
            "updated_at",
            "allow_download",
            "downloadable",
        )
        if item["name"]:
            item["_family"] = _digest([*location, row["name"]])
    elif source == "announcements":
        key = _digest([_identifier(row["course_id"]), _identifier(row["id"])])
        item = _pick(row, "course_id", "id", "title", "created_at", "updated_at")
        item["_content"] = _digest(row.get("content"))
        uploads = [
            _digest(_pick(upload, "id", "name", "size", "type", "created_at", "updated_at"))
            for upload in row.get("uploads") or []
        ]
        item["_attachments"] = _digest(sorted(uploads))
    elif source == "applications":
        key = fingerprint(_encode(["application", _identifier(row["application_no"])]))
        item = _pick(row, "form_name", "status", "submitted_at")
    elif source == "selection":
        key = "phase"
        _identifier(row["selection_id"])
        _identifier(row["step_no"])
        item = _pick(
            row,
            "academic_year",
            "semester_code",
            "selection_id",
            "step_no",
            "step_title",
            "step_status",
            "start_time",
            "end_time",
            "enter_type",
        )
        if not isinstance(row["targets"], list) or len(row["targets"]) >= 100:
            raise ValueError("incomplete_coverage")
        item["_targets"] = _digest(sorted(_digest(target) for target in row["targets"]))
    elif source == "selection_list":
        key = _digest(_identifier(row["course_code"]))
        item = _pick(row, "course_code", "course_name", "classroom")
        item["_schedule"] = _digest(row.get("schedule_text"))
    elif source == "grades":
        semester = _identifier(row["semester"])
        if semester == "未分學期":
            raise ValueError("ambiguous_id")
        key = _digest([semester, _identifier(row["course_code"])])
        item = _pick(row, "semester", "course_code")
        status = row["grade_status"]
        if status in {"passed", "failed"}:
            item["visibility"] = "grade_visible"
        elif status == "pending":
            item["visibility"] = "pending"
        else:
            item["visibility"] = "other_or_unknown"
        # Grade values have a very small domain. Keep a per-account, per-row
        # keyed fingerprint, never the mark, a bare hash, pass/fail or GPA.
        item["_grade_text"] = fingerprint(_encode(["grade", key, row["grade"]]))
    elif source == "attendance":
        key = _digest(_identifier(row["rollcall_id"]))
        item = _pick(row, "course_id", "rollcall_time", "counted")
        status = row.get("status")
        if status in {
            "absent",
            "on_call_fine",
            "on_call_arrive_late",
            "on_call_leave_early",
            "on_call_arrive_late_leave_early",
        }:
            item["status"] = status
        else:
            # Do not persist medical or other reasons for leave.
            group = row.get("student_status")
            item["status"] = group if group in {"absent", "on_leave", "on_call"} else "unknown"
    elif source == "evaluations":
        key, item = "visible_count", _pick(row, "pending_count")
    else:
        raise ValueError("unknown_source")
    return key, item


def _query_scope(scope: Row) -> Row:
    query = dict(scope)
    if query.get("course_ids"):
        query["course_ids"] = sorted(set(query["course_ids"]))
    return query


def _observation(
    source: str,
    result: Row,
    query: Row,
    fingerprint: Callable[[bytes], str],
) -> tuple[Any, Rows]:
    if result.get("ok") is not True or result.get("has_more") or result.get("truncated"):
        raise ValueError("upstream_incomplete")
    context: Any = None
    if source == "timetable":
        records = result["sessions"]
        if (
            result.get("has_more_sessions") is not False
            or result.get("sessions_offset") != 0
            or result.get("session_count") != len(records)
            or not result.get("weeks_scanned")
            or result.get("returned_sessions", len(records)) != len(records)
            or not result.get("covered_dates")
            or any(row["date"] not in result["covered_dates"] for row in records)
        ):
            raise ValueError("incomplete_sessions")
        context = [
            _identifier(result["academic_year"]),
            _identifier(result["semester_code"]),
            result.get("selected_week_number"),
            result.get("date_range"),
            sorted(result.get("covered_dates", [])),
        ]
    elif source == "applications":
        records = result["applications"]
        if result.get("count") != len(records) or result.get("coverage", {}).get("complete") is False:
            raise ValueError("incomplete_applications")
    elif source in {"selection", "selection_list"}:
        context = [_identifier(result["academic_year"]), _identifier(result["semester_code"])]
        records = [result] if source == "selection" else result["courses"]
        if source == "selection_list" and (
            result.get("complete") is not True
            or result.get("skipped_rows")
            or not records
            or result["course_count"] != len(records)
        ):
            raise ValueError("incomplete_coverage")
    elif source == "grades":
        terms = result["semesters"]
        coverage = result["coverage"]
        if (
            coverage.get("complete") is not True
            or coverage.get("skipped_rows")
            or coverage.get("empty_semesters")
            or not terms
            or result["semester_count"] != len(terms)
        ):
            raise ValueError("incomplete_coverage")
        records = []
        for term in terms:
            if not term["courses"] or term["course_count"] != len(term["courses"]):
                raise ValueError("incomplete_coverage")
            records.extend({**course, "semester": term["semester"]} for course in term["courses"])
        if result["course_count"] != len(records):
            raise ValueError("incomplete_coverage")
    elif source == "attendance":
        context = _identifier(result["course_id"])
        if (
            result["total_record_count"] != len(result["records"])
            or result["coverage"].get("complete") is not True
            or result["coverage"].get("gaps")
            or query.get("course_ids") != [result["course_id"]]
        ):
            raise ValueError("incomplete_coverage")
        records = [{**row, "course_id": result["course_id"]} for row in result["records"]]
    elif source == "evaluations":
        context = result.get("semester_type")
        if type(result["pending_count"]) is not int or result["pending_count"] != len(result["pending"]):
            raise ValueError("incomplete_coverage")
        records = [result]
    else:
        coverage = result["coverage"]
        if (
            coverage.get("complete") is not True
            or coverage.get("gaps")
            or coverage.get("unchecked_course_ids")
            or any(s.get("complete") is not True for s in coverage.get("sources", []))
        ):
            raise ValueError("incomplete_coverage")
        records = result["tasks" if source == "tasks" else "items"]
        if source == "tasks":
            if result.get("count", len(records)) != len(records):
                raise ValueError("incomplete_coverage")
            checked = sorted(coverage.get("checked_course_ids", []))
            context = [_query_scope(result.get("scope", {})), checked]
        else:
            checked = sorted(s["course_id"] for s in coverage.get("sources", []))
            context = [coverage.get("scope"), checked]
        if query.get("course_ids") and query["course_ids"] != checked:
            raise ValueError("incomplete_coverage")
    if not isinstance(records, list):
        raise ValueError("invalid_rows")
    projected: Rows = {}
    for record in records:
        key, item = _project(source, record, fingerprint)
        if key in projected and (source != "materials" or item != projected[key]):
            raise ValueError("ambiguous_id")
        projected[key] = item
    return context, projected


def _visible_scope(source: str, query: Row, result: Row) -> Row:
    """Show effective bounds and units, excluding source bodies and personal IDs."""
    if source == "timetable":
        return {
            **_pick(result, "academic_year", "semester_code", "selected_week_number", "weeks_scanned"),
            **_pick(result.get("date_range") or {}, "start_date", "end_date"),
            "covered_day_count": len(result["covered_dates"]),
        }
    if source in {"selection", "selection_list"}:
        return _pick(result, "academic_year", "semester_code")
    if source == "grades":
        return {"semester_count": result["semester_count"]}
    if source == "evaluations":
        return {"comparison": "pending_count_only"}
    if source == "applications":
        return {"comparison": "matching_visible_applications"}
    return {k: query[k] for k in ("course_ids", "task_type", "start_date", "end_date") if k in query}


def _public(item: Row | None) -> Row | None:
    return {k: v for k, v in item.items() if not k.startswith("_")} if item else None


def _changes(source: str, old: Rows, new: Rows) -> list[Row]:
    changes: list[Row] = []
    for key in sorted(old.keys() & new.keys()):
        before, after = old[key], new[key]
        fields = sorted(
            k.removeprefix("_")
            for k in (before.keys() | after.keys()) - {"_family", "_seen"}
            if before.get(k) != after.get(k)
        )
        if fields:
            change = {"kind": "modified", "fields": fields, "old": _public(before), "new": _public(after)}
            if source == "applications":
                change["previous_observed_at"] = _when(before["_seen"])
            changes.append(change)

    # An application page is not a ledger. Compare status only for matching numbers.
    if source == "applications":
        return changes
    missing = old.keys() - new.keys()
    added = new.keys() - old.keys()
    if source in {"timetable", "materials"}:

        def families(rows: Rows, keys: set[str]) -> dict[str, list[str]]:
            grouped: dict[str, list[str]] = defaultdict(list)
            for key in keys:
                if group := rows[key].get("_family"):
                    grouped[group].append(key)
            return grouped

        previous, current = families(old, missing), families(new, added)
        for family in sorted(previous.keys() & current.keys()):
            if len(previous[family]) == len(current[family]) == 1:
                a, b = previous[family][0], current[family][0]
                changes.append(
                    {
                        "kind": "possible_reschedule" if source == "timetable" else "possible_replacement",
                        "old": _public(old[a]),
                        "new": _public(new[b]),
                        "confirmed": False,
                    }
                )
                missing.remove(a)
                added.remove(b)
    changes.extend({"kind": "first_seen", "old": None, "new": _public(new[key])} for key in sorted(added))
    changes.extend({"kind": "not_seen", "old": _public(old[key]), "new": None} for key in sorted(missing))
    return changes


class ChangeStore:
    """Store only the last complete observation for each permitted query."""

    def __init__(
        self,
        vault: SessionVault,
        *,
        disabled: Iterable[str] = (),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._vault = vault
        self._disabled = frozenset(disabled)
        self._clock = clock

    def _read(self, cipher: Fernet) -> Row:
        path = self._vault.changes_file
        self._vault._validate_regular_file(path)
        try:
            with path.open("rb") as stream:
                raw = stream.read(_MAX_BYTES + 1)
            if len(raw) > _MAX_BYTES:
                raise ValueError
            state = json.loads(cipher.decrypt(raw))
            if (
                state["version"] != 1
                or not isinstance(state["scopes"], dict)
                or not isinstance(state["clears"], dict)
            ):
                raise ValueError
            return state
        except FileNotFoundError:
            return {"version": 1, "scopes": {}, "clears": {}}
        except (InvalidToken, KeyError, TypeError, ValueError, OSError) as exc:
            raise AppError(
                "changes_unavailable",
                "無法安全讀取變化基準，已保留原檔。",
                hint="請檢查本地權限和金鑰。若檔案損壞，可在本機登出清除。",
            ) from exc

    def _save(self, state: Row, cipher: Fernet) -> None:
        encrypted = cipher.encrypt(_encode(state))
        if len(encrypted) > _MAX_BYTES:
            raise AppError("changes_too_large", "變化基準過大，請縮小範圍或清除不再需要的來源。")
        try:
            self._vault._atomic_write_bytes(self._vault.changes_file, encrypted)
        except OSError as exc:
            raise AppError("changes_unavailable", "無法寫入本地變化基準。") from exc

    @staticmethod
    def _expire(scopes: Rows, now: float) -> None:
        cutoff = now - RETENTION_DAYS * 86400
        for key, saved in list(scopes.items()):
            if saved["observed"] <= cutoff:
                del scopes[key]
            elif saved["source"] == "applications":
                saved["items"] = {k: row for k, row in saved["items"].items() if row["_seen"] > cutoff}

    def clear(self, source: str) -> Row:
        if source not in _SOURCES:
            raise AppError("invalid_source", "此來源不支援變化對照。")
        with self._vault.change_session() as session:
            state = self._read(session.cipher)
            scopes = state["scopes"]
            keys = [key for key, entry in scopes.items() if entry["source"] == source]
            for key in keys:
                del scopes[key]
            self._expire(scopes, self._clock())
            # Even a first observation already in flight must not undo a clear.
            state["clears"][source] = secrets.token_hex(16)
            self._save(state, session.cipher)
        return {"ok": True, "source": source, "state": "cleared", "cleared_scopes": len(keys)}

    def observe(self, source: str, *, scope: Row, fetch: Callable[[], Row]) -> Row:
        if source not in _SOURCES:
            raise AppError("invalid_source", "此來源不支援變化對照。")
        tool, host = _SOURCES[source]
        if tool in self._disabled:
            raise AppError("tool_disabled", "此來源已停用，未查詢或更新基準。")
        with self._vault.change_session() as before:
            previous = self._read(before.cipher)

        query = _query_scope(scope)
        # Never hold a vault lock during network I/O. Any exception leaves the
        # previous baseline intact, even if the request refreshed a cookie.
        result = fetch()
        try:
            context, current = _observation(source, result, query, before.fingerprint)
            visible_scope = _visible_scope(source, query, result)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            reason = (
                str(exc)
                if type(exc) is ValueError
                and str(exc)
                in {
                    "upstream_incomplete",
                    "incomplete_sessions",
                    "incomplete_applications",
                    "incomplete_coverage",
                    "ambiguous_id",
                    "missing_id",
                }
                else "invalid_schema"
            )
            return {
                "ok": True,
                "source": source,
                "source_tool": tool,
                "state": "incomplete",
                "reason": reason,
                "baseline_updated": False,
                "change_count": None,
                "changes": [],
                "note": "來源不完整或識別資料不足，無法判定有無變化。已保留上次成功基準。",
            }
        scope_id = _digest([source, sorted(self._disabled), query, context])
        with self._vault.change_session(host) as session:
            if before.owner != session.owner:
                raise _session_changed()
            state = self._read(session.cipher)
            scopes = state["scopes"]
            if previous["clears"].get(source) != state["clears"].get(source) or previous["scopes"].get(
                scope_id
            ) != scopes.get(scope_id):
                raise AppError("changes_superseded", "同一基準已被其他查詢更新或清除，請重新查詢。")
            now = self._clock()
            self._expire(scopes, now)
            last = scopes.get(scope_id)
            if last and last["observed"] > now:
                raise AppError("changes_clock_error", "本機時間早於上次觀測，請核對時間後再試。")
            count = result["pending_count"] if source == "evaluations" else len(current)
            old = last["items"] if last else {}
            if source == "applications":
                for row in current.values():
                    row["_seen"] = now
            changes = _changes(source, old, current) if last else []
            if source == "applications":
                current = old | current
            scopes[scope_id] = {
                "source": source,
                "observed": now,
                "items": current,
                "revision": secrets.token_hex(16),
            }
            evicted = len(scopes) > _MAX_SCOPES
            if evicted:
                oldest = min((k for k in scopes if k != scope_id), key=lambda k: scopes[k]["observed"])
                del scopes[oldest]
            self._save(state, session.cipher)
        return {
            "ok": True,
            "trust": "external",
            "source": source,
            "source_tool": tool,
            "scope": visible_scope,
            "evicted_oldest_scope": evicted,
            "state": "compared" if last else "baseline_created",
            "baseline_updated": True,
            "previous_observed_at": _when(last["observed"]) if last else None,
            "observed_at": _when(now),
            "observed_count": count,
            "retention_days": RETENTION_DAYS,
            "change_count": len(changes),
            "changes": changes,
            "note": _NOTES.get(
                source, "首次看見或本次未見均只描述觀測範圍，不代表正式新增或刪除。候選調課及替換須核實。"
            ),
        }
