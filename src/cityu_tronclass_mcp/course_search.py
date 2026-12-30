"""Bounded, read-only search of visible TronClass files and bulletins."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .config import BASE_URL, DEFAULT_TIMEZONE, TRONCLASS_HOST
from .errors import AppError
from .materials import MAX_MATERIAL_BYTES, _safe_filename, filter_course_files, list_course_files
from .privacy import scrub_private_text
from .search_text import search_key
from .tronclass import TronClassClient
from .vault import SessionVault, session_identity_digest

Kind = Literal["files", "announcements"]
Row = dict[str, Any]
_MAX_SOURCES = 8
_BULLETIN_PAGES = 2
_PAGE_SIZE = 50
_MACAU = ZoneInfo(DEFAULT_TIMEZONE)


def _text(value: Any, limit: int = 512) -> str:
    # Keep untrusted titles/content searchable, but don't relay signed URLs.
    return scrub_private_text(value[:max(4096, limit)])[:limit] if isinstance(value, str) else ""


def _number(value: Any) -> int | None:
    return int(value) if re.fullmatch(r"[0-9]{1,19}", str(value)) else None


def _timestamp(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.astimezone(_MACAU).isoformat()
    except (ValueError, OverflowError):
        pass
    return None


def _date(value: str) -> str:
    if value:
        try:
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
        except ValueError:
            raise AppError("invalid_date", "日期格式必須為 YYYY-MM-DD。") from None
    return value


def _metadata(row: Row) -> Row:
    return {
        "name": _text(row.get("name")),
        "size": _number(row.get("size")),
        "type": _text(row.get("type")),
        "created_at": _timestamp(row.get("created_at")),
        "updated_at": _timestamp(row.get("updated_at")),
    }


def _files(
    tc: TronClassClient,
    course_id: int,
    source: Row,
    refresh: bool,
    disabled: frozenset[str],
) -> list[Row]:
    listing = filter_course_files(list_course_files(tc, course_id, refresh=refresh), disabled)
    source.update(
        tool="list_course_files",
        source_url=f"{BASE_URL}/api/courses/{course_id}/activities?sub_course_id=0",
        fetched_at=listing["fetched_at"],
        from_cache=listing["from_cache"],
    )
    source["complete"] = listing["complete"]
    for key in ("module_error", "malformed_rows", "activities_incomplete", "policy_filtered"):
        if key in listing:
            source[key] = listing[key]
    result = []
    for row in listing["files"]:
        if not _number(row["activity_id"]):
            source.update(complete=False, malformed_rows=True)
        result.append(
            {
                **_metadata(row),
                "course_id": course_id,
                "course_url": listing["course_url"],
                "upload_id": row["upload_id"],
                "module_id": _number(row["module_id"]),
                "module_title": _text(row["module_title"]),
                "activity_id": _number(row["activity_id"]),
                "activity_title": _text(row["activity_title"]),
                "activity_type": _text(row["activity_type"]),
                "allow_download": row["allow_download"] if row["allow_download"] in (True, False) else None,
                "downloadable": None
                if row["allow_download"] is None and row["downloadable"]
                else row["downloadable"],
            }
        )
    return result


def _bulletins(tc: TronClassClient, course_id: int, source: Row) -> list[Row]:
    endpoint = f"courses/{course_id}" if course_id else "org-bulletin"

    def page_url(page: int) -> str:
        url = f"{BASE_URL}/api/{endpoint}/bulletins"
        if course_id:
            return url
        # The organisation reader rejects even an empty query without conditions.
        return url + "?" + urlencode({"page": page, "page_size": _PAGE_SIZE, "conditions": "{}"})

    source.update(tool="list_announcements", pages=0, source_url=page_url(1))

    def gap(reason: str) -> None:
        source["complete"] = False
        if reason not in source.setdefault("gaps", []):
            source["gaps"].append(reason)

    result: list[Row] = []
    seen: set[int] = set()
    for page in range(1, _BULLETIN_PAGES + 1):
        try:
            data = tc.list_announcements(course_id=course_id, page=page, page_size=_PAGE_SIZE)
        except AppError as exc:
            if page == 1 or exc.code == "not_authenticated":
                raise
            source.update(error_code=exc.code, next_page=page)
            gap("page_read_failed")
            break
        source.update(pages=page, fetched_at=data.get("fetched_at"))
        # A paginated response can be a valid page without covering the entire
        # collection. Check both the per-page gaps and the combined row count.
        if data.get("page_complete", data.get("complete", True)) is False or data.get("gaps"):
            for reason in data.get("gaps") or ["incomplete_page"]:
                gap(reason)
        for key in ("source_total", "declared_pages"):
            declared = data.get(key)
            if declared is not None and declared != source.setdefault(key, declared):
                gap("pagination_changed")
        if not data["bulletins"] and (page > 1 or data.get("has_more")):
            source["error_code"] = "empty_page"
            gap("empty_page")
            break
        for raw in data["bulletins"]:
            bid = _number(raw.get("id")) if isinstance(raw, dict) else None
            if not bid or (
                course_id and raw.get("course_id") is not None and _number(raw["course_id"]) != course_id
            ):
                gap("malformed_bulletin")
                continue
            if bid in seen:
                gap("duplicate_ids")
                continue
            seen.add(bid)
            if raw.get("deleted"):
                continue
            attachments = raw.get("uploads")
            if not isinstance(attachments, list):
                gap("missing_attachment_list")
                attachments = []
            uploads = []
            for upload in attachments:
                uid = _number(upload.get("id")) if isinstance(upload, dict) else None
                if not uid:
                    gap("malformed_attachment")
                elif not upload.get("deleted"):
                    uploads.append({"id": uid, **_metadata(upload)})
            body = raw.get("content")
            if not isinstance(body, str):
                gap("missing_content")
            elif len(body) > 8000 or (len(body) >= 7997 and body.endswith("...")):
                source["text_truncated"] = True
                gap("text_truncated")
            result.append(
                {
                    "course_id": course_id,
                    "id": bid,
                    "title": _text(raw.get("title")),
                    "created_at": _timestamp(raw.get("created_at")),
                    "updated_at": _timestamp(raw.get("updated_at")),
                    "content": _text(body, limit=8000),
                    "uploads": uploads,
                    "page": page,
                    "page_size": _PAGE_SIZE,
                    "source_url": page_url(page),
                }
            )
        if data.get("has_more") is False:
            if len(seen) != source.get("source_total", len(seen)):
                gap("total_mismatch")
            if not course_id and (source.get("declared_pages") or 1) != page:
                gap("page_count_mismatch")
            break
        if data.get("has_more") is not True or page == _BULLETIN_PAGES:
            source["next_page"] = page + 1
            gap("page_budget" if data.get("has_more") else "unknown_pagination")
            break
    return result


def collect_course_content(
    tc: TronClassClient,
    course_ids: list[int],
    *,
    kind: Kind,
    disabled: frozenset[str],
    refresh: bool = False,
) -> Row:
    """Collect bounded rows for in-memory search and change comparison only."""
    if kind not in ("files", "announcements"):
        raise AppError("invalid_kind", "只支援 files 或 announcements。")
    if not 1 <= len(course_ids) <= _MAX_SOURCES or any(
        type(cid) is not int or cid < (1 if kind == "files" else 0) for cid in course_ids
    ):
        raise AppError("invalid_course_id", "請提供 1–8 個正整數課程 ID；僅全校公告可用 0。")
    required = (
        {"list_course_files", "list_course_materials", "get_course_modules"}
        if kind == "files"
        else {"list_announcements"}
    )
    blocked = sorted(required & disabled)
    if blocked:
        raise AppError("tool_disabled", "所需的資料來源已停用。", details={"disabled_sources": blocked})

    # A refreshed cookie can legitimately change between calls. The login
    # lineage, unlike the course cache key, remains stable across that refresh.
    vault = getattr(getattr(tc, "http", None), "vault", None)
    identity = (
        session_identity_digest(vault.load(), TRONCLASS_HOST) if isinstance(vault, SessionVault) else ""
    )
    sources: list[Row] = []
    items: list[Row] = []
    first_error: AppError | None = None
    for course_id in dict.fromkeys(course_ids):
        source: Row = {"course_id": course_id, "complete": True}
        sources.append(source)
        try:
            rows = (
                _files(tc, course_id, source, refresh, disabled)
                if kind == "files"
                else _bulletins(tc, course_id, source)
            )
            source["scanned"] = len(rows)
            items.extend(rows)
        except AppError as exc:
            if exc.code == "not_authenticated":
                raise
            source.update(complete=False, error_code=exc.code)
            first_error = first_error or exc
        if identity and session_identity_digest(vault.load(), TRONCLASS_HOST) != identity:
            raise AppError("session_changed", "登入會話已變更，請重新查詢。")
    if first_error and not any("scanned" in s for s in sources):
        raise AppError(first_error.code, "所有指定來源均讀取失敗。", details={"sources": sources})
    return {
        "ok": True,
        "trust": "external",
        "items": items,
        "coverage": {
            "complete": all(s["complete"] for s in sources),
            "scope": "activities_sub_course_0" if kind == "files" else "visible_bulletins",
            "sources": sources,
        },
    }


def _file_matches(rows: list[Row], keyword: str, module: str, file_type: str) -> list[Row]:
    # One upload may appear repeatedly. Collapse locations only after filtering,
    # so a match in any module remains discoverable.
    groups: dict[tuple[int, int], Row] = {}
    by_name: dict[str, set[int]] = defaultdict(set)
    for row in rows:
        name = search_key(row["name"])
        if name:
            by_name[name].add(row["upload_id"])
        if file_type and file_type != search_key(row["type"]) and not name.endswith("." + file_type):
            continue
        if (
            module
            and module not in search_key(row["module_title"])
            and (row["module_id"] is None or str(row["module_id"]) != module)
        ):
            continue
        if keyword and not any(
            keyword in search_key(row[k]) for k in ("name", "module_title", "activity_title")
        ):
            continue
        key = row["course_id"], row["upload_id"]
        location = {
            k: row[k] for k in ("module_id", "module_title", "activity_id", "activity_title", "activity_type")
        }
        if key not in groups:
            groups[key] = {k: v for k, v in row.items() if k not in location}
            groups[key]["locations"] = []
        if location not in groups[key]["locations"]:
            if len(groups[key]["locations"]) >= 20:
                groups[key]["locations_truncated"] = True
            else:
                groups[key]["locations"].append(location)
    for row in groups.values():
        row["same_name_other_uploads"] = len(by_name[search_key(row["name"])] - {row["upload_id"]})
    return list(groups.values())


def _plan(page: list[Row], all_rows: list[Row], disabled: frozenset[str]) -> Row:
    denied = {row["upload_id"] for row in all_rows if row["downloadable"] is False}
    unknown = {row["upload_id"] for row in all_rows if row["allow_download"] is None}
    plan: list[Row] = []
    seen: set[int] = set()
    skipped: Counter[str] = Counter()
    for row in page:
        uid = row["upload_id"]
        if "get_course_file_download_link" in disabled:
            reason = "tool_disabled"
        elif uid in denied:
            reason = "restricted"
        elif uid in unknown:
            reason = "permission_unknown"
        elif row["size"] is not None and row["size"] > MAX_MATERIAL_BYTES:
            reason = "file_too_large"
        elif uid in seen:
            reason = "duplicate_upload"
        else:
            seen.add(uid)
            filename = _safe_filename(row["name"], "file")[:120]
            module = row["locations"][0]["module_id"]
            folder = f"course_{row['course_id']}/" + (f"module_{module}/" if module else "")
            plan.append(
                {
                    "course_id": row["course_id"],
                    "upload_id": uid,
                    "size": row["size"],
                    "suggested_path": f"{folder}{uid}_{filename}",
                }
            )
            continue
        row["plan_exclusion"] = reason
        skipped[reason] += 1
    return {
        "scope": "returned_page_only",
        "items": plan,
        "count": len(plan),
        "known_size_bytes": sum(row["size"] or 0 for row in plan),
        "unknown_size_count": sum(row["size"] is None for row in plan),
        "excluded": dict(skipped),
        "note": "僅供挑選，未下載。每份附件仍須核對課程歸屬與最新權限。",
    }


def _announcement_matches(rows: list[Row], keyword: str) -> list[Row]:
    result = []
    for row in rows:
        content = row["content"]
        uploads = row["uploads"]
        matched_fields = []
        start = 0
        if keyword:
            if keyword in search_key(row["title"]):
                matched_fields.append("title")
            position = search_key(content).find(keyword)
            if position >= 0:
                matched_fields.append("content")
                start = max(0, min(position - 80, len(content) - 400))
            hits = [up for up in uploads if keyword in search_key(up["name"])]
            if hits:
                matched_fields.append("attachment_name")
                hit_ids = {up["id"] for up in hits}
                uploads = sorted(uploads, key=lambda up: up["id"] not in hit_ids)
            if not matched_fields:
                continue
        result.append(
            {
                **{k: v for k, v in row.items() if k not in ("content", "uploads")},
                "matched_fields": matched_fields,
                "excerpt": content[start : start + 400],
                "excerpt_truncated": len(content) > 400,
                "attachment_count": len(uploads),
                "attachments": uploads[:20],
                "attachments_truncated": len(uploads) > 20,
                "update_time_reported": row["updated_at"] is not None,
            }
        )
    return result


def search_course_content(
    tc: TronClassClient,
    course_ids: list[int],
    *,
    kind: Kind = "files",
    keyword: str = "",
    module: str = "",
    file_type: str = "",
    start_date: str = "",
    end_date: str = "",
    date_field: Literal["created_at", "updated_at"] = "created_at",
    offset: int = 0,
    limit: int = 50,
    disabled: frozenset[str] = frozenset(),
) -> Row:
    """Search explicit courses. No downloads, read receipts or persistent index."""
    if date_field not in ("created_at", "updated_at"):
        raise AppError("invalid_date_field", "日期欄位只支援 created_at 或 updated_at。")
    start, end = _date(start_date), _date(end_date)
    if start and end and start > end:
        raise AppError("invalid_date_range", "end_date 不可早於 start_date。")
    if offset < 0 or not 1 <= limit <= 100:
        raise AppError("invalid_pagination", "offset 必須非負，limit 須為 1–100。")
    if kind == "announcements" and (module or file_type):
        raise AppError("invalid_filter", "章節和檔案類型篩選僅適用於課件。")
    collected = collect_course_content(tc, course_ids, kind=kind, disabled=disabled)
    all_rows = collected["items"]
    rows = []
    missing_date = 0
    for row in all_rows:
        if start or end:
            if not row[date_field]:
                missing_date += 1
                continue
            day = row[date_field][:10]
            if (start and day < start) or (end and day > end):
                continue
        rows.append(row)
    term = search_key(keyword)
    matches = (
        _file_matches(rows, term, search_key(module), search_key(file_type).lstrip("."))
        if kind == "files"
        else _announcement_matches(rows, term)
    )
    page = matches[offset : offset + limit]
    more = offset + len(page) < len(matches)
    result = {
        **collected,
        "kind": kind,
        "items": page,
        "count": len(page),
        "total_matches": len(matches),
        "has_more": more,
        "next_offset": offset + len(page) if more else None,
        "date_filter": {
            "timezone": DEFAULT_TIMEZONE,
            "field": date_field,
            "start_date": start,
            "end_date": end,
            "excluded_undated_rows": missing_date,
        },
    }
    if kind == "files":
        result["download_plan"] = _plan(page, all_rows, disabled)
        result["note"] = "按附件記錄時間篩選。同名不同 ID 僅供比對，無法證實版本替換或原始上傳時間。"
    else:
        result["note"] = "更新時間不代表正文一定有修改。附件僅列出位置及資訊，請在原公告核對。"
    return result
