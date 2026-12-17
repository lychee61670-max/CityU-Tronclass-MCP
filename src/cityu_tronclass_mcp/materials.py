"""Courseware file listing, safe streaming download, TTL cache, and document text extraction."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import docx
import httpx
from pptx import Presentation
from pypdf import PdfReader

from .config import ALLOWED_MEDIA_HOSTS, BASE_URL, AppPaths, resolve_paths
from .errors import AppError
from .http_client import (
    TronClassHttpClient,
    ensure_allowed_url,
    is_login_redirect_url,
    stream_download_verified,
)
from .tronclass import TronClassClient
from .vault import SessionVault, _cross_process_lock

MAX_MATERIAL_BYTES = 25 * 1024 * 1024
DEFAULT_MATERIAL_CACHE_TTL_SECONDS = 7 * 86400
ORPHAN_DOWNLOAD_MAX_AGE_SECONDS = 600
TEXT_EXTENSIONS = frozenset({".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm", ".py", ".sql", ".js", ".ts"})
CD_FILENAME_RE = re.compile(r"""filename\*?=(?:UTF-8''|"?)([^";]+)""", re.IGNORECASE)

_UPLOAD_LOCKS_GUARD = threading.Lock()
_UPLOAD_LOCKS: dict[tuple[Path, int], threading.Lock] = {}
_POLICY_LOCK = threading.Lock()
_UPLOAD_DOWNLOAD_POLICY: dict[int, bool | None] = {}


def _get_upload_lock(target_dir: Path, upload_id: int) -> threading.Lock:
    key = (target_dir.resolve(), upload_id)
    with _UPLOAD_LOCKS_GUARD:
        lock = _UPLOAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _UPLOAD_LOCKS[key] = lock
        return lock


def reset_upload_policy_cache() -> None:
    """Clear cached `upload_id -> allow_download` policy map (for tests)."""
    with _POLICY_LOCK:
        _UPLOAD_DOWNLOAD_POLICY.clear()


def _atomic_write_text(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, target)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def _safe_filename(name: str, fallback: str) -> str:
    cleaned = Path(name.strip()).name if name.strip() else fallback
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", cleaned).strip(" .")
    return cleaned or fallback


def extract_document_text(file_path: Path, filename: str = "") -> tuple[str, dict[str, Any]]:
    """Extract readable text from PDF, PPTX, DOCX, or plain-text files."""
    ext = Path(filename or file_path.name).suffix.lower()

    if ext == ".pdf":
        reader = PdfReader(str(file_path))
        total_pages = len(reader.pages)
        chunks: list[str] = []
        non_ws = 0
        for idx, page in enumerate(reader.pages, start=1):
            text = (page.extract_text() or "").strip()
            non_ws += len("".join(text.split()))
            if text:
                chunks.append(f"--- Page {idx} ---\n{text}")
        full_text = "\n\n".join(chunks)
        needs_visual = non_ws < 40
        meta: dict[str, Any] = {
            "supported_text": True,
            "format": "pdf",
            "total_pages": total_pages,
            "needs_visual_review": needs_visual,
        }
        if needs_visual:
            meta["note"] = "此 PDF 提取出的純文字極少，可能為掃描圖片或向量簡報。"
        return full_text, meta

    if ext == ".pptx":
        prs = Presentation(str(file_path))
        slides_text: list[str] = []
        for idx, slide in enumerate(prs.slides, start=1):
            lines: list[str] = []
            for shape in slide.shapes:
                if getattr(shape, "has_text_frame", False):
                    for para in shape.text_frame.paragraphs:
                        txt = " ".join(para.text.split())
                        if txt:
                            lines.append(txt)
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        cells = [" ".join(cell.text.split()) for cell in row.cells]
                        if any(cells):
                            lines.append(" | ".join(cells))
            if getattr(slide, "has_notes_slide", False):
                notes_frame = getattr(slide.notes_slide, "notes_text_frame", None)
                if notes_frame and notes_frame.text.strip():
                    lines.append(f"[講者備忘] {' '.join(notes_frame.text.split())}")
            if lines:
                slides_text.append(f"--- Slide {idx} ---\n" + "\n".join(lines))
        return "\n\n".join(slides_text), {
            "supported_text": True,
            "format": "pptx",
            "total_slides": len(prs.slides),
        }

    if ext == ".docx":
        document = docx.Document(str(file_path))
        parts: list[str] = []
        for para in document.paragraphs:
            txt = " ".join(para.text.split())
            if txt:
                parts.append(txt)
        for table in document.tables:
            for row in table.rows:
                cells = [" ".join(cell.text.split()) for cell in row.cells]
                if any(cells):
                    parts.append(" | ".join(cells))
        return "\n".join(parts), {
            "supported_text": True,
            "format": "docx",
            "paragraph_count": len(document.paragraphs),
            "table_count": len(document.tables),
        }

    if ext in TEXT_EXTENSIONS:
        raw = file_path.read_bytes()
        decoded = ""
        for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
            try:
                decoded = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        return decoded, {"supported_text": True, "format": ext.lstrip(".")}

    return "", {
        "supported_text": False,
        "format": ext.lstrip(".") or "binary",
        "note": "此檔案為非純文字/文件格式，已下載至本機快取路徑。",
    }


def list_course_files(tc: TronClassClient, course_id: int) -> dict[str, Any]:
    """Flatten downloadable upload entries across a course's TronClass activities."""
    data = tc.list_course_materials(course_id)
    files: list[dict[str, Any]] = []
    for act in data.get("activities", []):
        if not isinstance(act, dict):
            continue
        act_id = act.get("id")
        act_title = act.get("title") or ""
        act_type = act.get("type") or ""
        for up in act.get("uploads") or []:
            if not isinstance(up, dict) or not up.get("id"):
                continue
            uid = up.get("id")
            allow_dl = up.get("allow_download")
            if isinstance(uid, int):
                with _POLICY_LOCK:
                    _UPLOAD_DOWNLOAD_POLICY[uid] = allow_dl if isinstance(allow_dl, bool) else None
            files.append(
                {
                    "upload_id": uid,
                    "name": up.get("name") or "",
                    "size": up.get("size"),
                    "type": up.get("type") or "",
                    "allow_download": allow_dl,
                    "activity_id": act_id,
                    "activity_title": act_title,
                    "activity_type": act_type,
                }
            )
    return {
        "ok": True,
        "source_url": data.get("source_url", ""),
        "fetched_at": data.get("fetched_at", datetime.now(UTC).isoformat()),
        "course_id": course_id,
        "file_count": len(files),
        "files": files,
    }


def _meta_file_path(target_dir: Path, upload_id: int) -> Path:
    return target_dir / f"upload_{upload_id}.meta.json"


def _extracted_text_path(target_dir: Path, upload_id: int) -> Path:
    return target_dir / f"upload_{upload_id}.extracted.txt"


def purge_expired_material_cache(
    target_dir: Path,
    cache_ttl_seconds: int,
    *,
    orphan_max_age_seconds: int = ORPHAN_DOWNLOAD_MAX_AGE_SECONDS,
) -> int:
    """Remove stale `.download` temp files (>10 min old) and expired material cache entries."""
    if not target_dir.exists():
        return 0
    removed = 0
    now = time.time()

    for orphan in target_dir.glob("*.download"):
        try:
            if (now - orphan.stat().st_mtime) >= max(0, orphan_max_age_seconds):
                orphan.unlink()
                removed += 1
        except OSError:
            pass

    if cache_ttl_seconds <= 0:
        return removed

    for meta_path in target_dir.glob("upload_*.meta.json"):
        expired = False
        cached_name = ""
        extracted_name = ""
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            cached_name = str(meta.get("cached_file") or "")
            extracted_name = str(meta.get("extracted_file") or "")
            cached_at = float(meta.get("cached_at") or 0)
            if (now - cached_at) >= cache_ttl_seconds:
                expired = True
        except Exception:
            expired = True

        if not expired:
            continue

        for name in (cached_name, extracted_name):
            if name:
                rel = target_dir / Path(name).name
                if rel.exists():
                    with contextlib.suppress(OSError):
                        rel.unlink()
                        removed += 1
        with contextlib.suppress(OSError):
            meta_path.unlink()
            removed += 1

    return removed


def clear_all_caches(paths: AppPaths | None = None) -> dict[str, int]:
    """Clear all locally cached course materials and public calendar PDFs."""
    resolved = paths or resolve_paths()
    removed_materials = 0
    removed_calendars = 0

    if resolved.materials_cache_dir.exists():
        removed_materials = sum(1 for p in resolved.materials_cache_dir.rglob("*") if p.is_file())
        shutil.rmtree(resolved.materials_cache_dir, ignore_errors=True)
    if resolved.calendar_cache_dir.exists():
        removed_calendars = sum(1 for p in resolved.calendar_cache_dir.rglob("*") if p.is_file())
        shutil.rmtree(resolved.calendar_cache_dir, ignore_errors=True)

    return {
        "materials_removed": removed_materials,
        "calendars_removed": removed_calendars,
    }


def _load_fresh_cached_upload(
    target_dir: Path,
    upload_id: int,
    *,
    requested_filename: str = "",
    cache_ttl_seconds: int = DEFAULT_MATERIAL_CACHE_TTL_SECONDS,
) -> tuple[Path, str, Path | None, dict[str, Any] | None] | None:
    meta_path = _meta_file_path(target_dir, upload_id)
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    cached_name = str(meta.get("cached_file") or "")
    stored_filename = str(meta.get("filename") or "")
    cached_at = float(meta.get("cached_at") or 0)
    if not cached_name or (time.time() - cached_at) >= max(0, cache_ttl_seconds):
        return None
    if requested_filename and stored_filename and requested_filename != stored_filename:
        return None
    candidate = target_dir / Path(cached_name).name
    if not candidate.is_file() or candidate.stat().st_size == 0:
        return None

    extracted_name = str(meta.get("extracted_file") or "")
    extract_meta = meta.get("extract_meta") if isinstance(meta.get("extract_meta"), dict) else None
    extracted_path: Path | None = None
    if extracted_name:
        ext_candidate = target_dir / Path(extracted_name).name
        if ext_candidate.is_file():
            extracted_path = ext_candidate
    return candidate, stored_filename or candidate.name, extracted_path, extract_meta


def _check_upload_download_policy(
    upload_id: int,
    *,
    course_id: int = 0,
    tronclass: TronClassClient | None = None,
) -> None:
    with _POLICY_LOCK:
        policy = _UPLOAD_DOWNLOAD_POLICY.get(upload_id)
    if policy is None and course_id > 0 and tronclass is not None:
        list_course_files(tronclass, course_id)
        with _POLICY_LOCK:
            policy = _UPLOAD_DOWNLOAD_POLICY.get(upload_id)
    if policy is False:
        raise AppError(
            "download_not_allowed",
            f"該課件（upload_id={upload_id}）已被授課教師設為禁止下載（allow_download=false），已拒絕下載與快取。",
            hint="若需閱讀內容，請直接在 TronClass 網頁線上預覽。",
        )


def download_and_read_upload(
    vault: SessionVault,
    upload_id: int,
    *,
    course_id: int = 0,
    filename: str = "",
    offset: int = 0,
    max_chars: int = 12000,
    refresh: bool = False,
    cache_ttl_seconds: int = DEFAULT_MATERIAL_CACHE_TTL_SECONDS,
    cache_dir: Path | None = None,
    http_client: TronClassHttpClient | None = None,
    tronclass: TronClassClient | None = None,
    media_transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Download (with per-upload lock, TTL cache, and streaming host verification) and extract text."""
    if upload_id <= 0:
        raise AppError("invalid_upload_id", "upload_id 必須為正整數。")

    _check_upload_download_policy(upload_id, course_id=course_id, tronclass=tronclass)

    target_dir = cache_dir or resolve_paths().materials_cache_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    if cache_ttl_seconds > 0:
        purge_expired_material_cache(target_dir, cache_ttl_seconds)

    blob_path = f"/api/uploads/{upload_id}/blob"
    source_url = f"{BASE_URL}{blob_path}"
    requested_name = _safe_filename(filename, "") if filename.strip() else ""

    lock_file = target_dir / f".upload_{upload_id}.lock"
    with _get_upload_lock(target_dir, upload_id), _cross_process_lock(lock_file):
        cached = (
            None
            if refresh
            else _load_fresh_cached_upload(
                target_dir,
                upload_id,
                requested_filename=requested_name,
                cache_ttl_seconds=cache_ttl_seconds,
            )
        )
        from_cache = cached is not None

        extracted_path_hit: Path | None = None
        extract_meta_hit: dict[str, Any] | None = None

        if cached is not None:
            cached_path, resolved_name, extracted_path_hit, extract_meta_hit = cached
        else:
            client = http_client or TronClassHttpClient(vault)
            resolved_name = requested_name
            fd, tmp_dl = tempfile.mkstemp(prefix=f".upload_{upload_id}_", suffix=".download", dir=str(target_dir))
            os.close(fd)
            staged_path = Path(tmp_dl)
            signed_redirect_url: str | None = None

            try:
                with client.stream_first_hop(blob_path, accept="*/*", timeout=30.0) as (
                    status_code,
                    headers_lower,
                    final_url,
                    iter_bytes_fn,
                ):
                    if 300 <= status_code < 400:
                        location = headers_lower.get("location", "")
                        if not location:
                            raise AppError("download_failed", "課件下載未返回有效的重導向位址。")
                        candidate_url = urljoin(source_url, location)
                        if is_login_redirect_url(candidate_url):
                            raise AppError(
                                "not_authenticated",
                                "課件下載會話已失效並被重導向至登入頁。",
                                hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                            )
                        ensure_allowed_url(
                            candidate_url,
                            allowed_hosts=ALLOWED_MEDIA_HOSTS,
                            error_code="disallowed_media_host",
                        )
                        signed_redirect_url = candidate_url
                    elif status_code >= 400:
                        raise AppError("download_failed", f"下載課件失敗（HTTP {status_code}）。")
                    else:
                        content_len = headers_lower.get("content-length", "")
                        if content_len.isdigit() and int(content_len) > MAX_MATERIAL_BYTES:
                            raise AppError("file_too_large", "課件檔案超過 25 MB 下載上限。")
                        total = 0
                        with staged_path.open("wb") as fh:
                            for chunk in iter_bytes_fn(chunk_size=65536):
                                if not chunk:
                                    continue
                                total += len(chunk)
                                if total > MAX_MATERIAL_BYTES:
                                    raise AppError("file_too_large", "課件檔案超過 25 MB 下載上限。")
                                fh.write(chunk)

                if signed_redirect_url is not None:
                    _, headers_lower, final_url = stream_download_verified(
                        signed_redirect_url,
                        staged_path,
                        allowed_hosts=ALLOWED_MEDIA_HOSTS,
                        max_bytes=MAX_MATERIAL_BYTES,
                        cookies=None,  # Cookieless download for signed media URL
                        timeout=30.0,
                        transport=media_transport,
                        host_error_code="disallowed_media_host",
                        size_error_code="file_too_large",
                        fetch_error_code="download_failed",
                    )

                if not resolved_name:
                    cd = headers_lower.get("content-disposition", "")
                    cd_match = CD_FILENAME_RE.search(cd)
                    if cd_match:
                        resolved_name = _safe_filename(unquote(cd_match.group(1).strip('"')), "")
                if not resolved_name:
                    url_name = Path(urlparse(final_url).path).name
                    resolved_name = _safe_filename(unquote(url_name), f"upload_{upload_id}")

                ext = Path(resolved_name).suffix.lower() or ".bin"
                cached_path = target_dir / f"upload_{upload_id}{ext}"
                os.replace(staged_path, cached_path)
            finally:
                if staged_path.exists():
                    with contextlib.suppress(OSError):
                        staged_path.unlink()

        if extracted_path_hit is not None and extract_meta_hit is not None:
            text = extracted_path_hit.read_text(encoding="utf-8")
            meta = dict(extract_meta_hit)
        else:
            text, meta = extract_document_text(cached_path, filename=resolved_name)
            extracted_path = _extracted_text_path(target_dir, upload_id)
            _atomic_write_text(extracted_path, text)
            _atomic_write_text(
                _meta_file_path(target_dir, upload_id),
                json.dumps(
                    {
                        "upload_id": upload_id,
                        "filename": resolved_name,
                        "cached_file": cached_path.name,
                        "extracted_file": extracted_path.name,
                        "extract_meta": meta,
                        "size_bytes": cached_path.stat().st_size,
                        "cached_at": time.time(),
                    },
                    ensure_ascii=False,
                )
                + "\n",
            )
        cached_size = cached_path.stat().st_size
    safe_offset = max(0, offset)
    safe_max = max(1, min(max_chars, 30000))
    total_chars = len(text)
    sliced = text[safe_offset : safe_offset + safe_max]
    next_offset = safe_offset + len(sliced)
    has_more = next_offset < total_chars

    return {
        "ok": True,
        "upload_id": upload_id,
        "filename": resolved_name,
        "format": meta.get("format", ""),
        "size_bytes": cached_size,
        "from_cache": from_cache,
        "total_chars": total_chars,
        "offset": safe_offset,
        "returned_chars": len(sliced),
        "has_more": has_more,
        "next_offset": next_offset if has_more else None,
        "text": sliced,
        "meta": meta,
        "source_url": source_url,
        "fetched_at": datetime.now(UTC).isoformat(),
    }
