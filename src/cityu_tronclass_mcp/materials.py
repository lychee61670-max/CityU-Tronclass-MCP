"""Courseware file listing, safe streaming download, TTL cache, and document text extraction."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import shutil
import tempfile
import threading
import time
import weakref
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx
from pypdf import PdfReader

from .config import ALLOWED_MEDIA_HOSTS, BASE_URL, AppPaths, resolve_paths
from .errors import AppError
from .http_client import (
    TronClassHttpClient,
    _looks_like_login_html,
    ensure_allowed_url,
    is_login_redirect_url,
    stream_download_verified,
)
from .tronclass import TronClassClient
from .vault import SessionVault, _cross_process_lock

MAX_MATERIAL_BYTES = 25 * 1024 * 1024
DEFAULT_MATERIAL_CACHE_TTL_SECONDS = 7 * 86400
ORPHAN_DOWNLOAD_MAX_AGE_SECONDS = 600
COURSE_LISTING_CACHE_TTL_SECONDS = 30
COURSE_MODULES_CACHE_TTL_SECONDS = 600
MAX_PDF_PAGES = 300
MAX_PPTX_SLIDES = 300
MAX_EXTRACTED_CHARS = 600_000
MAX_ARCHIVE_ENTRIES = 2000
MAX_ARCHIVE_ENTRY_BYTES = 40 * 1024 * 1024
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 80 * 1024 * 1024
TEXT_EXTENSIONS = frozenset({".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm", ".py", ".sql", ".js", ".ts"})
CD_FILENAME_RE = re.compile(r"""filename\*?=(?:UTF-8''|"?)([^";]+)""", re.IGNORECASE)
UPLOAD_ORPHAN_RE = re.compile(r"^\.?upload_(\d+)(?:_.*)?\.download$")
UPLOAD_CACHE_META_RE = re.compile(r"^upload_(\d+)\.meta\.json$")
UPLOAD_CACHE_FILE_RE = re.compile(r"^upload_(\d+)\..+$")

_UPLOAD_LOCKS_GUARD = threading.Lock()
_UPLOAD_LOCKS: dict[tuple[Path, int], threading.Lock] = {}
_COURSE_CACHE_LOCK = threading.Lock()
_COURSE_LISTING_CACHE: weakref.WeakKeyDictionary[Any, dict[int, tuple[float, Any, dict[str, Any]]]] = (
    weakref.WeakKeyDictionary()
)
_COURSE_MODULES_CACHE: weakref.WeakKeyDictionary[Any, dict[int, tuple[float, Any, dict[str, str]]]] = (
    weakref.WeakKeyDictionary()
)


def _get_upload_lock(target_dir: Path, upload_id: int) -> threading.Lock:
    key = (target_dir.resolve(), upload_id)
    with _UPLOAD_LOCKS_GUARD:
        lock = _UPLOAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _UPLOAD_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def upload_lock(target_dir: Path, upload_id: int):
    """Serialize cache/download work for one upload across threads and processes."""
    lock_file = target_dir / f".upload_{upload_id}.lock"
    with _get_upload_lock(target_dir, upload_id), _cross_process_lock(lock_file):
        yield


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


def _cache_lookup(
    store: weakref.WeakKeyDictionary[Any, dict[int, tuple[float, Any, Any]]],
    tc: TronClassClient,
    course_id: int,
    ttl_seconds: int,
) -> Any | None:
    now = time.monotonic()
    session_key_fn = getattr(tc, "_session_cache_key", None)
    session_key = session_key_fn() if callable(session_key_fn) else None
    try:
        with _COURSE_CACHE_LOCK:
            by_course = store.get(tc)
            entry = by_course.get(course_id) if by_course else None
    except TypeError:
        return None
    if entry is None or (now - entry[0]) >= ttl_seconds or entry[1] != session_key:
        return None
    return copy.deepcopy(entry[2])


def _cache_store(
    store: weakref.WeakKeyDictionary[Any, dict[int, tuple[float, Any, Any]]],
    tc: TronClassClient,
    course_id: int,
    value: Any,
) -> None:
    session_key_fn = getattr(tc, "_session_cache_key", None)
    session_key = session_key_fn() if callable(session_key_fn) else None
    try:
        with _COURSE_CACHE_LOCK:
            by_course = store.get(tc)
            if by_course is None:
                by_course = {}
                store[tc] = by_course
            by_course[course_id] = (time.monotonic(), session_key, copy.deepcopy(value))
    except TypeError:
        return


def _truncate_text(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_EXTRACTED_CHARS:
        return text, False
    return text[:MAX_EXTRACTED_CHARS], True


def _validate_office_archive(file_path: Path) -> None:
    """Reject ZIP-based Office files that would expand to unsafe memory sizes."""
    try:
        with zipfile.ZipFile(file_path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                raise AppError(
                    "document_too_complex",
                    f"文件包含過多內部檔案（超過 {MAX_ARCHIVE_ENTRIES} 個），已拒絕解析。",
                )
            total_uncompressed = 0
            for info in infos:
                if info.is_dir():
                    continue
                if max(0, int(info.file_size)) > MAX_ARCHIVE_ENTRY_BYTES:
                    raise AppError(
                        "document_too_complex",
                        "文件內單一部件解壓後過大，已拒絕解析。",
                    )
                with archive.open(info) as member:
                    entry_bytes = 0
                    while True:
                        chunk = member.read(65536)
                        if not chunk:
                            break
                        entry_bytes += len(chunk)
                        total_uncompressed += len(chunk)
                        if entry_bytes > MAX_ARCHIVE_ENTRY_BYTES:
                            raise AppError(
                                "document_too_complex",
                                "文件內單一部件解壓後過大，已拒絕解析。",
                            )
                        if total_uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                            raise AppError(
                                "document_too_complex",
                                "文件解壓後總大小超過安全上限，已拒絕解析。",
                            )
    except zipfile.BadZipFile as exc:
        raise AppError("document_parse_failed", "Office 文件壓縮結構損壞。") from exc
    except (RuntimeError, NotImplementedError, OSError) as exc:
        raise AppError("document_parse_failed", "Office 文件壓縮內容無法安全解壓。") from exc


def _load_pptx_presentation() -> Any:
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise AppError(
            "missing_optional_dependency",
            "解析 .pptx 簡報需要安裝 `cli-docs` 可選依賴（python-pptx）。",
            hint='請執行 `pip install "cityu-tronclass-mcp[cli-docs]"` 或 `uv tool install "cityu-tronclass-mcp[cli-docs]"`。',
        ) from exc
    return Presentation


def _load_docx_module() -> Any:
    try:
        import docx
    except ImportError as exc:
        raise AppError(
            "missing_optional_dependency",
            "解析 .docx 文件需要安裝 `cli-docs` 可選依賴（python-docx）。",
            hint='請執行 `pip install "cityu-tronclass-mcp[cli-docs]"` 或 `uv tool install "cityu-tronclass-mcp[cli-docs]"`。',
        ) from exc
    return docx


def extract_document_text(file_path: Path, filename: str = "") -> tuple[str, dict[str, Any]]:
    """Extract readable text from PDF, PPTX, DOCX, or plain-text files."""
    ext = Path(filename or file_path.name).suffix.lower()

    if ext == ".pdf":
        try:
            reader = PdfReader(str(file_path))
            total_pages = len(reader.pages)
            if total_pages > MAX_PDF_PAGES:
                raise AppError(
                    "document_too_complex",
                    f"PDF 頁數超過 {MAX_PDF_PAGES} 頁安全上限，已拒絕解析。",
                )
            chunks: list[str] = []
            non_ws = 0
            total_chars = 0
            truncated = False
            for idx, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or "").strip()
                non_ws += len("".join(text.split()))
                if text:
                    block = f"--- Page {idx} ---\n{text}"
                    if total_chars + len(block) > MAX_EXTRACTED_CHARS:
                        remaining = MAX_EXTRACTED_CHARS - total_chars
                        if remaining > 0:
                            chunks.append(block[:remaining])
                            total_chars += remaining
                        truncated = True
                        break
                    chunks.append(block)
                    total_chars += len(block)
            full_text = "\n\n".join(chunks)
            needs_visual = non_ws < 40
            meta: dict[str, Any] = {
                "supported_text": True,
                "format": "pdf",
                "total_pages": total_pages,
                "needs_visual_review": needs_visual,
                "truncated": truncated,
            }
            if needs_visual:
                meta["note"] = "此 PDF 提取出的純文字極少，可能為掃描圖片或向量簡報。"
            return full_text, meta
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "document_parse_failed",
                f"PDF 文件解析失敗（可能已損壞或加密）：{type(exc).__name__}。",
            ) from exc

    if ext == ".pptx":
        _validate_office_archive(file_path)
        presentation_cls = _load_pptx_presentation()
        try:
            prs = presentation_cls(str(file_path))
            total_slides = len(prs.slides)
            if total_slides > MAX_PPTX_SLIDES:
                raise AppError(
                    "document_too_complex",
                    f"簡報頁數超過 {MAX_PPTX_SLIDES} 頁安全上限，已拒絕解析。",
                )
            slides_text: list[str] = []
            total_chars = 0
            truncated = False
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
                    block = f"--- Slide {idx} ---\n" + "\n".join(lines)
                    if total_chars + len(block) > MAX_EXTRACTED_CHARS:
                        remaining = MAX_EXTRACTED_CHARS - total_chars
                        if remaining > 0:
                            slides_text.append(block[:remaining])
                        truncated = True
                        break
                    slides_text.append(block)
                    total_chars += len(block)
            return "\n\n".join(slides_text), {
                "supported_text": True,
                "format": "pptx",
                "total_slides": total_slides,
                "truncated": truncated,
            }
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "document_parse_failed",
                f"簡報文件解析失敗（可能已損壞或加密）：{type(exc).__name__}。",
            ) from exc

    if ext == ".docx":
        _validate_office_archive(file_path)
        docx_mod = _load_docx_module()
        try:
            document = docx_mod.Document(str(file_path))
            parts: list[str] = []
            total_chars = 0
            truncated = False
            for para in document.paragraphs:
                txt = " ".join(para.text.split())
                if txt:
                    parts.append(txt)
                    total_chars += len(txt) + 1
                    if total_chars >= MAX_EXTRACTED_CHARS:
                        truncated = True
                        break
            if not truncated:
                for table in document.tables:
                    for row in table.rows:
                        cells = [" ".join(cell.text.split()) for cell in row.cells]
                        if any(cells):
                            line = " | ".join(cells)
                            parts.append(line)
                            total_chars += len(line) + 1
                            if total_chars >= MAX_EXTRACTED_CHARS:
                                truncated = True
                                break
                        if truncated:
                            break
                    if truncated:
                        break
            text, cut_again = _truncate_text("\n".join(parts))
            return text, {
                "supported_text": True,
                "format": "docx",
                "paragraph_count": len(document.paragraphs),
                "table_count": len(document.tables),
                "truncated": truncated or cut_again,
            }
        except AppError:
            raise
        except Exception as exc:
            raise AppError(
                "document_parse_failed",
                f"Word 文件解析失敗（可能已損壞或加密）：{type(exc).__name__}。",
            ) from exc

    if ext in TEXT_EXTENSIONS:
        raw = file_path.read_bytes()
        decoded = ""
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                decoded = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        decoded, truncated = _truncate_text(decoded)
        return decoded, {"supported_text": True, "format": ext.lstrip("."), "truncated": truncated}

    return "", {
        "supported_text": False,
        "format": ext.lstrip(".") or "binary",
        "note": "此檔案為非純文字/文件格式，已下載至本機快取路徑。",
    }


def _index_course_modules(
    tc: TronClassClient,
    course_id: int,
    *,
    refresh: bool = False,
) -> dict[str, str]:
    if not refresh:
        cached = _cache_lookup(_COURSE_MODULES_CACHE, tc, course_id, COURSE_MODULES_CACHE_TTL_SECONDS)
        if cached is not None:
            return cached
    try:
        data = tc.get_course_modules(course_id)
    except AppError as exc:
        if exc.code == "not_authenticated":
            raise
        return {}
    index: dict[str, str] = {}

    def walk(items: Any, parents: list[str]) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            title = str(
                item.get("title")
                or item.get("traditional_name")
                or item.get("name")
                or item.get("english_name")
                or ""
            ).strip()
            path = [*parents, title] if title else list(parents)
            module_id = item.get("module_id") or item.get("moduleId") or item.get("id")
            if module_id is not None and path:
                index[str(module_id)] = " / ".join(path)
            for child_key in ("modules", "children", "items"):
                walk(item.get(child_key), path)

    modules = data.get("modules") if isinstance(data, dict) else None
    walk(modules, [])
    _cache_store(_COURSE_MODULES_CACHE, tc, course_id, index)
    return index


def _activity_module_id(act: dict[str, Any]) -> str:
    for key in ("module_id", "moduleId", "chapter_id", "chapterId"):
        value = act.get(key)
        if value not in (None, ""):
            return str(value)
    module = act.get("module")
    if isinstance(module, dict):
        value = module.get("module_id") or module.get("moduleId") or module.get("id")
        return str(value) if value not in (None, "") else ""
    if isinstance(module, (str, int)):
        return str(module)
    return ""


def _fetch_course_file_listing(
    tc: TronClassClient,
    course_id: int,
    *,
    include_modules: bool,
) -> dict[str, Any]:
    if course_id <= 0:
        raise AppError("invalid_course_id", "course_id 必須為正整數。")
    data = tc.list_course_materials(course_id)
    if include_modules:
        module_index = _index_course_modules(tc, course_id)
    else:
        module_index = (
            _cache_lookup(_COURSE_MODULES_CACHE, tc, course_id, COURSE_MODULES_CACHE_TTL_SECONDS) or {}
        )
    course_url = f"{BASE_URL}/course/{course_id}/content#/"
    files: list[dict[str, Any]] = []
    for act in data.get("activities", []):
        if not isinstance(act, dict):
            continue
        act_id = act.get("id")
        act_title = act.get("title") or ""
        act_type = act.get("type") or ""
        module_id = _activity_module_id(act)
        module_title = module_index.get(module_id, "")
        for up in act.get("uploads") or []:
            if not isinstance(up, dict) or not up.get("id"):
                continue
            uid = up.get("id")
            allow_dl = up.get("allow_download")
            path_parts = [part for part in (module_title, str(act_title).strip(), str(up.get("name") or "").strip()) if part]
            files.append(
                {
                    "upload_id": uid,
                    "name": up.get("name") or "",
                    "size": up.get("size"),
                    "type": up.get("type") or "",
                    "allow_download": allow_dl,
                    "downloadable": allow_dl is not False,
                    "course_id": course_id,
                    "course_url": course_url,
                    "module_id": module_id or None,
                    "module_title": module_title,
                    "activity_id": act_id,
                    "activity_title": act_title,
                    "activity_type": act_type,
                    "location_text": " → ".join(path_parts),
                }
            )
    return {
        "ok": True,
        "source_url": data.get("source_url", ""),
        "fetched_at": data.get("fetched_at", datetime.now(UTC).isoformat()),
        "course_id": course_id,
        "course_url": course_url,
        "file_count": len(files),
        "files": files,
    }


def list_course_files(tc: TronClassClient, course_id: int, *, refresh: bool = False) -> dict[str, Any]:
    """Return cached course upload locations while keeping short-lived policy checks bounded."""
    if not refresh:
        cached = _cache_lookup(_COURSE_LISTING_CACHE, tc, course_id, COURSE_LISTING_CACHE_TTL_SECONDS)
        if cached is not None:
            cached["from_cache"] = True
            return cached
    listing = _fetch_course_file_listing(tc, course_id, include_modules=True)
    listing["from_cache"] = False
    _cache_store(_COURSE_LISTING_CACHE, tc, course_id, listing)
    return listing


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

    def _unlink_orphan_if_stale(path: Path) -> int:
        try:
            if (time.time() - path.stat().st_mtime) >= max(0, orphan_max_age_seconds):
                path.unlink()
                return 1
        except OSError:
            pass
        return 0

    for orphan in list(target_dir.glob("*.download")):
        match = UPLOAD_ORPHAN_RE.match(orphan.name)
        if match:
            with upload_lock(target_dir, int(match.group(1))):
                removed += _unlink_orphan_if_stale(orphan)
        else:
            removed += _unlink_orphan_if_stale(orphan)

    if cache_ttl_seconds > 0:
        for meta_path in list(target_dir.glob("upload_*.meta.json")):
            match = UPLOAD_CACHE_META_RE.match(meta_path.name)
            if match is None:
                continue
            with upload_lock(target_dir, int(match.group(1))):
                expired = False
                cached_name = ""
                extracted_name = ""
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    cached_name = str(meta.get("cached_file") or "")
                    extracted_name = str(meta.get("extracted_file") or "")
                    cached_at = float(meta.get("cached_at") or 0)
                    if (time.time() - cached_at) >= cache_ttl_seconds:
                        expired = True
                except Exception:
                    expired = True

                if not expired:
                    continue

                for name in (cached_name, extracted_name):
                    if name:
                        rel = target_dir / Path(name).name
                        with contextlib.suppress(OSError):
                            if rel.exists():
                                rel.unlink()
                                removed += 1
                with contextlib.suppress(OSError):
                    if meta_path.exists():
                        meta_path.unlink()
                        removed += 1

    for cache_file in list(target_dir.glob("upload_*")):
        match = UPLOAD_CACHE_FILE_RE.match(cache_file.name)
        if match is None or cache_file.name.endswith(".meta.json") or not cache_file.is_file():
            continue
        upload_id = int(match.group(1))
        with upload_lock(target_dir, upload_id):
            if _meta_file_path(target_dir, upload_id).exists():
                continue
            try:
                if cache_file.is_file():
                    cache_file.unlink()
                    removed += 1
            except OSError:
                pass

    return removed


def clear_all_caches(paths: AppPaths | None = None) -> dict[str, int]:
    """Clear all locally cached course materials and public calendar PDFs."""
    resolved = paths or resolve_paths()
    removed_materials = 0
    removed_calendars = 0
    removed_agent_downloads = 0

    if resolved.materials_cache_dir.exists():
        removed_materials = sum(1 for p in resolved.materials_cache_dir.rglob("*") if p.is_file())
        shutil.rmtree(resolved.materials_cache_dir, ignore_errors=True)
    if resolved.calendar_cache_dir.exists():
        removed_calendars = sum(1 for p in resolved.calendar_cache_dir.rglob("*") if p.is_file())
        shutil.rmtree(resolved.calendar_cache_dir, ignore_errors=True)
    agent_downloads = resolved.cache_dir / "agent_downloads"
    if agent_downloads.exists():
        removed_agent_downloads = sum(1 for p in agent_downloads.rglob("*") if p.is_file())
        shutil.rmtree(agent_downloads, ignore_errors=True)

    return {
        "materials_removed": removed_materials,
        "calendars_removed": removed_calendars,
        "agent_downloads_removed": removed_agent_downloads,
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


def find_upload_in_listing(listing: dict[str, Any], upload_id: int) -> dict[str, Any] | None:
    for item in listing.get("files", []):
        if isinstance(item, dict) and item.get("upload_id") == upload_id:
            return item
    return None


def require_downloadable_upload(
    tc: TronClassClient,
    course_id: int,
    upload_id: int,
    *,
    listing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve upload ownership and enforce allow_download before any blob request."""
    if course_id <= 0:
        raise AppError(
            "course_id_required",
            "下載或解讀課件前必須提供所屬課程的 course_id。",
            hint="請先呼叫 list_course_files(course_id) 確認附件位置，再帶入該 course_id。",
        )
    if upload_id <= 0:
        raise AppError("invalid_upload_id", "upload_id 必須為正整數。")
    effective_listing = (
        listing
        if listing is not None
        else _fetch_course_file_listing(tc, course_id, include_modules=False)
    )
    upload = find_upload_in_listing(effective_listing, upload_id)
    if upload is None:
        raise AppError(
            "upload_not_found_in_course",
            f"upload_id={upload_id} 不在課程 {course_id} 的可見附件清單中，已拒絕下載。",
            hint="請重新呼叫 list_course_files，確認 upload_id 與 course_id 是否配對。",
        )
    if upload.get("allow_download") is False:
        raise AppError(
            "download_not_allowed",
            f"該課件（upload_id={upload_id}）已被授課教師設為禁止下載（allow_download=false），已拒絕下載與快取。",
            hint="若需閱讀內容，請直接在 TronClass 網頁線上預覽。",
        )
    return upload


def _download_upload_to_staged_path(
    vault: SessionVault,
    upload_id: int,
    staged_path: Path,
    *,
    filename_hint: str = "",
    http_client: TronClassHttpClient | None = None,
    media_transport: httpx.BaseTransport | None = None,
) -> tuple[str, dict[str, str], str]:
    blob_path = f"/api/uploads/{upload_id}/blob"
    source_url = f"{BASE_URL}{blob_path}"
    resolved_name = _safe_filename(filename_hint, "") if filename_hint.strip() else ""
    client = http_client or TronClassHttpClient(vault)
    signed_redirect_url: str | None = None
    downloaded_head = b""

    with client.stream_first_hop(blob_path, accept="*/*", timeout=30.0) as (
        status_code,
        first_headers,
        first_final_url,
        iter_bytes_fn,
    ):
        headers_lower = first_headers
        final_url = first_final_url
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
            head = bytearray()
            with staged_path.open("wb") as fh:
                for chunk in iter_bytes_fn(chunk_size=65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_MATERIAL_BYTES:
                        raise AppError("file_too_large", "課件檔案超過 25 MB 下載上限。")
                    if len(head) < 8192:
                        head.extend(chunk[: 8192 - len(head)])
                    fh.write(chunk)
            downloaded_head = bytes(head)
            content_type = headers_lower.get("content-type", "").lower()
            if is_login_redirect_url(final_url) or _looks_like_login_html(downloaded_head):
                raise AppError(
                    "not_authenticated",
                    "課件下載會話已失效：伺服器回傳登入頁面而非檔案。",
                    hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                )
            if (
                resolved_name.lower().endswith(".pdf") or "application/pdf" in content_type
            ) and not downloaded_head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-"):
                if downloaded_head.lstrip().startswith(b"<"):
                    raise AppError(
                        "not_authenticated",
                        "課件下載會話已失效：伺服器回傳 HTML 頁面而非 PDF。",
                        hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
                    )
                raise AppError(
                    "download_failed",
                    "下載內容不是有效的 PDF 檔案（缺少 %PDF- 標頭）。",
                )

    if signed_redirect_url is not None:
        _, headers_lower, final_url = stream_download_verified(
            signed_redirect_url,
            staged_path,
            allowed_hosts=ALLOWED_MEDIA_HOSTS,
            max_bytes=MAX_MATERIAL_BYTES,
            cookies=None,
            timeout=30.0,
            transport=media_transport,
            host_error_code="disallowed_media_host",
            size_error_code="file_too_large",
            fetch_error_code="download_failed",
            expect_pdf=(resolved_name.lower().endswith(".pdf") if resolved_name else None),
        )

    if not resolved_name:
        cd = headers_lower.get("content-disposition", "")
        cd_match = CD_FILENAME_RE.search(cd)
        if cd_match:
            resolved_name = _safe_filename(unquote(cd_match.group(1).strip('"')), "")
    if not resolved_name:
        url_name = Path(urlparse(final_url).path).name
        resolved_name = _safe_filename(unquote(url_name), f"upload_{upload_id}")
    if (
        signed_redirect_url is None
        and resolved_name.lower().endswith(".pdf")
        and not downloaded_head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-")
    ):
        if downloaded_head.lstrip().startswith(b"<"):
            raise AppError(
                "not_authenticated",
                "課件下載會話已失效：伺服器回傳 HTML 頁面而非 PDF。",
                hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
            )
        raise AppError(
            "download_failed",
            "下載內容不是有效的 PDF 檔案（缺少 %PDF- 標頭）。",
        )
    return resolved_name, headers_lower, final_url


def download_upload_to_temp(
    vault: SessionVault,
    upload_id: int,
    target_dir: Path,
    *,
    filename_hint: str = "",
    http_client: TronClassHttpClient | None = None,
    media_transport: httpx.BaseTransport | None = None,
) -> tuple[Path, str]:
    """Download one upload to a private temporary file for a one-time agent link."""
    if upload_id <= 0:
        raise AppError("invalid_upload_id", "upload_id 必須為正整數。")
    target_dir.mkdir(parents=True, exist_ok=True)
    with upload_lock(target_dir, upload_id):
        fd, tmp_name = tempfile.mkstemp(prefix=f".agent_{upload_id}_", suffix=".part", dir=str(target_dir))
        os.close(fd)
        staged_path = Path(tmp_name)
        try:
            resolved_name, _, _ = _download_upload_to_staged_path(
                vault,
                upload_id,
                staged_path,
                filename_hint=filename_hint,
                http_client=http_client,
                media_transport=media_transport,
            )
            return staged_path, resolved_name
        except Exception:
            with contextlib.suppress(OSError):
                staged_path.unlink(missing_ok=True)
            raise


def download_and_read_upload(
    vault: SessionVault,
    upload_id: int,
    *,
    course_id: int,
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

    client = http_client or TronClassHttpClient(vault)
    resolved_tc = tronclass or TronClassClient(client)
    upload_meta = require_downloadable_upload(resolved_tc, course_id, upload_id)

    target_dir = cache_dir or resolve_paths().materials_cache_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    if cache_ttl_seconds > 0:
        purge_expired_material_cache(target_dir, cache_ttl_seconds)

    blob_path = f"/api/uploads/{upload_id}/blob"
    source_url = f"{BASE_URL}{blob_path}"
    requested_name = _safe_filename(
        filename if filename.strip() else str(upload_meta.get("name") or ""),
        "",
    )

    with upload_lock(target_dir, upload_id):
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
        meta_path = _meta_file_path(target_dir, upload_id)
        extracted_path = _extracted_text_path(target_dir, upload_id)

        if cached is not None:
            cached_path, resolved_name, extracted_path_hit, extract_meta_hit = cached
            if extracted_path_hit is not None and extract_meta_hit is not None:
                text = extracted_path_hit.read_text(encoding="utf-8")
                meta = dict(extract_meta_hit)
            else:
                text, meta = extract_document_text(cached_path, filename=resolved_name)
                _atomic_write_text(extracted_path, text)
                _atomic_write_text(
                    meta_path,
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
        else:
            fd, tmp_dl = tempfile.mkstemp(prefix=f".upload_{upload_id}_", suffix=".download", dir=str(target_dir))
            os.close(fd)
            staged_path = Path(tmp_dl)

            try:
                resolved_name, _, _ = _download_upload_to_staged_path(
                    vault,
                    upload_id,
                    staged_path,
                    filename_hint=requested_name,
                    http_client=client,
                    media_transport=media_transport,
                )
                ext = Path(resolved_name).suffix.lower() or ".bin"
                cached_path = target_dir / f"upload_{upload_id}{ext}"

                # Extract from the staged temp file first so a failed refresh never
                # overwrites a previously coherent cache entry.
                text, meta = extract_document_text(staged_path, filename=resolved_name)

                old_cached_name = ""
                try:
                    old_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    old_cached_name = str(old_meta.get("cached_file") or "")
                except Exception:
                    old_cached_name = ""

                _atomic_write_text(extracted_path, text)
                os.replace(staged_path, cached_path)
                _atomic_write_text(
                    meta_path,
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
                if old_cached_name and old_cached_name != cached_path.name:
                    old_cached_path = target_dir / Path(old_cached_name).name
                    with contextlib.suppress(OSError):
                        if old_cached_path.is_file():
                            old_cached_path.unlink()
            finally:
                if staged_path.exists():
                    with contextlib.suppress(OSError):
                        staged_path.unlink()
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
