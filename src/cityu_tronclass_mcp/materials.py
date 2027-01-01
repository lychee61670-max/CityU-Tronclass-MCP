"""Courseware file listing, safe streaming download, TTL cache, and document text extraction."""

from __future__ import annotations

import codecs
import contextlib
import copy
import json
import math
import os
import re
import shutil
import tempfile
import threading
import time
import weakref
import zipfile
import zlib
from collections.abc import Iterator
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
    _filename_from_content_disposition,
    _looks_like_login_html,
    _should_check_login_html,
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
TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".text",
        ".md",
        ".markdown",
        ".mdown",
        ".mkd",
        ".csv",
        ".tsv",
        ".json",
        ".xml",
        ".html",
        ".htm",
        ".py",
        ".sql",
        ".js",
        ".ts",
        ".rst",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".properties",
        ".log",
    }
)
CONTENT_TYPE_EXTENSIONS: dict[str, str] = {
    "application/pdf": ".pdf",
    "application/x-pdf": ".pdf",
    "application/acrobat": ".pdf",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.ms-powerpoint": ".ppt",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/msword": ".doc",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.ms-excel": ".xls",
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.presentation": ".odp",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/rtf": ".rtf",
    "text/rtf": ".rtf",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/x-markdown": ".md",
    "text/csv": ".csv",
    "application/csv": ".csv",
    "application/json": ".json",
    "text/json": ".json",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "text/css": ".css",
    "text/javascript": ".js",
    "application/javascript": ".js",
    "application/x-javascript": ".js",
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "application/x-rar-compressed": ".rar",
    "application/vnd.rar": ".rar",
    "application/x-7z-compressed": ".7z",
    "application/gzip": ".gz",
    "application/x-tar": ".tar",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
    "image/bmp": ".bmp",
    "image/tiff": ".tiff",
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "video/mp4": ".mp4",
    "video/mpeg": ".mpeg",
    "video/quicktime": ".mov",
}
KNOWN_EXTENSIONS: frozenset[str] = frozenset(
    {
        *TEXT_EXTENSIONS,
        *CONTENT_TYPE_EXTENSIONS.values(),
        ".pdf",
        ".doc",
        ".docx",
        ".docm",
        ".dot",
        ".dotx",
        ".dotm",
        ".ppt",
        ".pptx",
        ".pptm",
        ".pps",
        ".ppsx",
        ".ppsm",
        ".potx",
        ".potm",
        ".ppam",
        ".xls",
        ".xlsx",
        ".xlsm",
        ".xlsb",
        ".xlt",
        ".xltx",
        ".xltm",
        ".xla",
        ".xlam",
        ".odt",
        ".ods",
        ".odp",
        ".odg",
        ".odf",
        ".rtf",
        ".wps",
        ".et",
        ".dps",
        ".pages",
        ".numbers",
        ".key",
        ".zip",
        ".rar",
        ".7z",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".zst",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".bmp",
        ".tif",
        ".tiff",
        ".ico",
        ".heic",
        ".heif",
        ".avif",
        ".mp3",
        ".wav",
        ".m4a",
        ".aac",
        ".ogg",
        ".flac",
        ".wma",
        ".mp4",
        ".m4v",
        ".mov",
        ".avi",
        ".wmv",
        ".mkv",
        ".webm",
        ".mpeg",
        ".mpg",
        ".flv",
        ".md",
        ".markdown",
        ".mdown",
        ".mkd",
        ".text",
        ".rst",
        ".tsv",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".properties",
        ".log",
        ".xhtml",
        ".shtml",
        ".mhtml",
        ".mht",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".mjs",
        ".cjs",
        ".jsx",
        ".tsx",
        ".vue",
        ".svelte",
        ".pyw",
        ".ipynb",
        ".java",
        ".kt",
        ".kts",
        ".scala",
        ".groovy",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".cxx",
        ".hpp",
        ".hh",
        ".cs",
        ".vb",
        ".go",
        ".rs",
        ".swift",
        ".m",
        ".mm",
        ".rb",
        ".php",
        ".pl",
        ".pm",
        ".lua",
        ".r",
        ".jl",
        ".sh",
        ".bash",
        ".zsh",
        ".fish",
        ".ps1",
        ".bat",
        ".cmd",
        ".tex",
        ".bib",
        ".asm",
        ".epub",
        ".mobi",
        ".azw",
        ".azw3",
        ".ics",
        ".vcf",
        ".eml",
        ".msg",
        ".bin",
        ".dat",
        ".exe",
        ".dll",
        ".so",
        ".dmg",
        ".iso",
        ".apk",
        ".jar",
        ".war",
        ".class",
        ".psd",
        ".ai",
        ".eps",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
    }
)
_FILENAME_EXTENSION_RE = re.compile(r"^[a-z0-9]{1,10}$")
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


def _upload_lock_file(target_dir: Path, upload_id: int) -> Path:
    return target_dir / f".upload_{upload_id}.lock"


@contextlib.contextmanager
def upload_lock(target_dir: Path, upload_id: int):
    """Serialize cache/download work for one upload across threads and processes."""
    lock_file = _upload_lock_file(target_dir, upload_id)
    with _get_upload_lock(target_dir, upload_id), _cross_process_lock(lock_file):
        yield


@contextlib.contextmanager
def _try_upload_lock(target_dir: Path, upload_id: int) -> Iterator[bool]:
    """Best-effort cleanup must never wait for a download in this or another process."""
    lock = _get_upload_lock(target_dir, upload_id)
    with contextlib.ExitStack() as stack:
        if not lock.acquire(blocking=False):
            yield False
            return
        stack.callback(lock.release)
        try:
            stack.enter_context(_cross_process_lock(_upload_lock_file(target_dir, upload_id), timeout=0))
        except (AppError, OSError) as exc:
            if isinstance(exc, AppError) and exc.code != "vault_locked":
                raise
            yield False
            return
        yield True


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


def _filename_extension(name: str) -> str:
    """Return a lowercase extension only when the trailing segment is a known one."""
    cleaned = name.strip()
    if not cleaned:
        return ""
    base = Path(cleaned).name
    if "." not in base or (base.startswith(".") and base.count(".") == 1):
        return ""
    candidate = base.rsplit(".", 1)[1].lower()
    if not _FILENAME_EXTENSION_RE.fullmatch(candidate) or candidate.isdigit():
        return ""
    extension = f".{candidate}"
    if extension not in KNOWN_EXTENSIONS:
        return ""
    return extension


def _has_pdf_magic(head: bytes) -> bool:
    return head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-")


def _expect_pdf_for_filename(name: str) -> bool | None:
    """Tri-state PDF expectation: True for .pdf, False only for explicit other suffixes."""
    extension = _filename_extension(name)
    if not extension:
        return None
    return extension == ".pdf"


def _extension_from_content_type(value: str) -> str:
    media_type = value.split(";", 1)[0].strip().lower()
    if not media_type:
        return ""
    mapped = CONTENT_TYPE_EXTENSIONS.get(media_type)
    if mapped:
        return mapped
    if media_type.endswith("+json"):
        return ".json"
    if media_type.endswith("+xml"):
        return ".xml"
    return ""


def _complete_filename_extension(
    name: str,
    headers_lower: dict[str, str],
    final_url: str,
    *,
    head_bytes: bytes = b"",
) -> str:
    """Fill a missing suffix from Content-Disposition, final URL, Content-Type, or magic bytes."""
    if not name or _filename_extension(name):
        return name
    cd_name = _filename_from_content_disposition(headers_lower.get("content-disposition", ""))
    extension = _filename_extension(cd_name)
    if not extension:
        url_name = Path(urlparse(final_url).path).name
        extension = _filename_extension(unquote(url_name))
    if not extension:
        extension = _extension_from_content_type(headers_lower.get("content-type", ""))
    if not extension and _has_pdf_magic(head_bytes):
        extension = ".pdf"
    return f"{name}{extension}" if extension else name


def _validate_pdf_payload(head_bytes: bytes) -> None:
    if _has_pdf_magic(head_bytes):
        return
    if head_bytes.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<") or _looks_like_login_html(head_bytes):
        raise AppError(
            "not_authenticated",
            "課件下載會話已失效：伺服器回傳 HTML 頁面而非 PDF。",
            hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
        )
    raise AppError(
        "download_failed",
        "下載內容不是有效的 PDF 檔案（缺少 %PDF- 標頭）。",
    )


def _requested_filename_matches(requested: str, stored: str) -> bool:
    if requested == stored:
        return True
    requested_ext = _filename_extension(requested)
    stored_ext = _filename_extension(stored)
    if not requested_ext and stored_ext:
        return stored[: -len(stored_ext)] == requested
    return False


def _course_session_key(tc: TronClassClient) -> Any:
    key_fn = getattr(tc, "_session_cache_key", None)
    return key_fn() if callable(key_fn) else "unscoped"


def _cache_lookup(
    store: weakref.WeakKeyDictionary[Any, dict[int, tuple[float, Any, Any]]],
    tc: TronClassClient,
    course_id: int,
    ttl_seconds: int,
) -> Any | None:
    now = time.monotonic()
    session_key = _course_session_key(tc)
    if session_key is None:
        return None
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
    session_key: Any,
) -> None:
    if session_key is None or session_key != _course_session_key(tc):
        return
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
    except (zlib.error, EOFError, RuntimeError, NotImplementedError, OSError) as exc:
        raise AppError("document_parse_failed", "Office 文件壓縮內容無法安全解壓。") from exc


def _load_pptx_presentation() -> Any:
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise AppError(
            "missing_optional_dependency",
            "解析 .pptx 簡報需要安裝 `cli-docs` 可選依賴（python-pptx）。",
            hint='請執行 `pip install python-docx python-pptx`，或在源碼目錄執行 `pip install -e ".[cli-docs]"`。',
        ) from exc
    return Presentation


def _load_docx_module() -> Any:
    try:
        import docx
    except ImportError as exc:
        raise AppError(
            "missing_optional_dependency",
            "解析 .docx 文件需要安裝 `cli-docs` 可選依賴（python-docx）。",
            hint='請執行 `pip install python-docx python-pptx`，或在源碼目錄執行 `pip install -e ".[cli-docs]"`。',
        ) from exc
    return docx


def _iter_pptx_shapes(shapes: Any) -> Iterator[Any]:
    """Yield slide shapes depth-first, including shapes nested in GroupShape objects."""
    for shape in shapes:
        yield shape
        child_shapes = getattr(shape, "shapes", None)
        if child_shapes is not None:
            yield from _iter_pptx_shapes(child_shapes)


def _decode_text_bytes(raw: bytes) -> str:
    """Decode text preferring an explicit UTF-16/32 BOM before legacy fallbacks."""
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        encodings = ("utf-32", "utf-8-sig", "utf-8", "gb18030", "latin-1")
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings = ("utf-16", "utf-8-sig", "utf-8", "gb18030", "latin-1")
    else:
        encodings = ("utf-8-sig", "utf-8", "gb18030", "latin-1")
    for encoding in encodings:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def extract_document_text(file_path: Path, filename: str = "") -> tuple[str, dict[str, Any]]:
    """Extract readable text from PDF, PPTX, DOCX, or plain-text files."""
    ext = _filename_extension(filename or file_path.name)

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
                for shape in _iter_pptx_shapes(slide.shapes):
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
        decoded = _decode_text_bytes(raw)
        decoded = decoded.replace("\r\n", "\n").replace("\r", "\n")
        decoded, truncated = _truncate_text(decoded)
        return decoded, {"supported_text": True, "format": ext.lstrip("."), "truncated": truncated}

    return "", {
        "supported_text": False,
        "format": ext.lstrip(".") or "binary",
        "note": "此檔案為非純文字/文件格式，已下載至本機快取路徑。",
    }


def _activity_kind(row: dict[str, Any]) -> str:
    """Preserve a survey restriction even when the feed also labels the row as a generic resource."""
    primary = str(row.get("type") or "").strip()
    secondary = str(row.get("activity_type") or "").strip()
    if "survey" in secondary.casefold():
        return secondary
    return primary or secondary


def activity_source(row: dict[str, Any]) -> str:
    """Map an activity repeated in feeds, modules or files to its owning reader."""
    kind = _activity_kind(row).casefold().replace("-", "_")
    if "survey" in kind:
        return "get_teaching_evaluations"
    if kind in {"exam", "quiz", "exam_activity", "quiz_activity"}:
        return "list_course_exams"
    if kind in {"homework", "assignment", "homework_activity", "assignment_activity"}:
        return "list_course_assignments"
    if kind in {"discussion", "forum", "discussion_activity", "forum_activity"}:
        return "list_course_discussions"
    if kind in {"bulletin", "announcement", "bulletin_activity", "announcement_activity"}:
        return "list_announcements"
    return ""


def activity_visible(row: Any, disabled: frozenset[str]) -> bool:
    """Honor explicit visibility and source restrictions across alternate views."""
    return (
        isinstance(row, dict)
        and row.get("published", True) in (True, 1)
        and not row.get("is_hidden")
        and not row.get("deleted")
        and activity_source(row) not in disabled
    )


def filter_course_files(listing: dict[str, Any], disabled: frozenset[str]) -> dict[str, Any]:
    """Filter each reference independently, leaving the shared listing cache untouched."""
    if not disabled:
        return listing
    files = [
        row for row in listing["files"]
        if activity_source({"type": row.get("activity_type")}) not in disabled
    ]
    if len(files) == len(listing["files"]):
        return listing
    return {**listing, "files": files, "file_count": len(files), "policy_filtered": True, "complete": False}


def _index_course_modules(
    tc: TronClassClient,
    course_id: int,
    *,
    refresh: bool = False,
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, str]:
    if not refresh:
        cached = _cache_lookup(_COURSE_MODULES_CACHE, tc, course_id, COURSE_MODULES_CACHE_TTL_SECONDS)
        if cached is not None:
            return cached
    session_key = _course_session_key(tc)
    try:
        data = tc.get_course_modules(course_id)
    except AppError as exc:
        if exc.code == "not_authenticated":
            raise
        if diagnostics is not None:
            diagnostics["module_error"] = exc.code
        return {}
    index: dict[str, str] = {}

    def walk(items: Any, parents: list[str]) -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if not activity_visible(item, frozenset()):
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
    if not isinstance(modules, list) or data.get("complete") is False or data.get("has_more"):
        if diagnostics is not None:
            diagnostics["module_error"] = "incomplete_modules"
    else:
        _cache_store(_COURSE_MODULES_CACHE, tc, course_id, index, session_key)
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


def _download_permitted(value: Any) -> bool:
    """Preserve the historical null default, reject malformed permission flags."""
    return value is None or value is True or (isinstance(value, int) and value == 1)


def _fetch_course_file_listing(
    tc: TronClassClient,
    course_id: int,
    *,
    include_modules: bool,
    refresh: bool = False,
) -> dict[str, Any]:
    if course_id <= 0:
        raise AppError("invalid_course_id", "course_id 必須為正整數。")
    data = tc.list_course_materials(course_id)
    diagnostics: dict[str, Any] = {}
    if data.get("complete") is False or data.get("has_more"):
        diagnostics["activities_incomplete"] = True
    if include_modules:
        module_index = _index_course_modules(tc, course_id, refresh=refresh, diagnostics=diagnostics)
    else:
        module_index = (
            _cache_lookup(_COURSE_MODULES_CACHE, tc, course_id, COURSE_MODULES_CACHE_TTL_SECONDS) or {}
        )
    course_url = f"{BASE_URL}/course/{course_id}/content#/"
    files: list[dict[str, Any]] = []
    for act in data.get("activities", []):
        if not isinstance(act, dict):
            diagnostics["malformed_rows"] = True
            continue
        if not activity_visible(act, frozenset()):
            continue
        if act.get("course_id") not in (None, "") and str(act["course_id"]) != str(course_id):
            raise AppError("course_mismatch", "TronClass 回傳的活動與指定課程不一致。")
        act_id = act.get("id")
        act_title = act.get("title") or ""
        act_type = _activity_kind(act)
        module_id = _activity_module_id(act)
        module_title = module_index.get(module_id, "")
        uploads = act.get("uploads")
        if not isinstance(uploads, list):
            diagnostics["malformed_rows"] = True
            continue
        for up in uploads:
            raw_id = up.get("id") if isinstance(up, dict) else None
            if not re.fullmatch(r"[1-9][0-9]{0,18}", str(raw_id)):
                diagnostics["malformed_rows"] = True
                continue
            if up.get("is_hidden") or up.get("published", True) not in (True, 1):
                continue
            uid = int(raw_id)
            allow_dl = up.get("allow_download")
            path_parts = [part for part in (module_title, str(act_title).strip(), str(up.get("name") or "").strip()) if part]
            files.append(
                {
                    "upload_id": uid,
                    "name": up.get("name") or "",
                    "size": up.get("size"),
                    "type": up.get("type") or "",
                    "created_at": up.get("created_at") if isinstance(up.get("created_at"), str) else None,
                    "updated_at": up.get("updated_at") if isinstance(up.get("updated_at"), str) else None,
                    "allow_download": allow_dl,
                    "downloadable": _download_permitted(allow_dl) and not up.get("deleted"),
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
    # An upload can be referenced by several activities. Never let ordering
    # turn a conflicting denial into permission to issue a ticket.
    denied = {row["upload_id"] for row in files if not row["downloadable"]}
    for row in files:
        if row["upload_id"] in denied:
            row["downloadable"] = False
    return {
        "ok": True,
        **diagnostics,
        "complete": not diagnostics,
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
    session_key = _course_session_key(tc)
    listing = _fetch_course_file_listing(tc, course_id, include_modules=True, refresh=refresh)
    listing["from_cache"] = False
    if listing["complete"]:
        _cache_store(_COURSE_LISTING_CACHE, tc, course_id, listing, session_key)
    return listing


def _meta_file_path(target_dir: Path, upload_id: int) -> Path:
    return target_dir / f"upload_{upload_id}.meta.json"


def _extracted_text_path(target_dir: Path, upload_id: int) -> Path:
    return target_dir / f"upload_{upload_id}.extracted.txt"


def _read_upload_cache_meta(meta_path: Path) -> tuple[dict[str, Any], float] | None:
    """Read and validate a cache sidecar, rejecting non-dict, non-finite, or damaged data."""
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError):
        return None
    if not isinstance(meta, dict):
        return None
    raw_cached_at = meta.get("cached_at")
    if raw_cached_at is None or raw_cached_at == "":
        cached_at = 0.0
    else:
        try:
            cached_at = float(raw_cached_at)
        except (TypeError, ValueError, OverflowError):
            return None
    if not math.isfinite(cached_at):
        return None
    return meta, cached_at


def _purge_stale_download(
    path: Path,
    max_age_seconds: int = ORPHAN_DOWNLOAD_MAX_AGE_SECONDS,
    *,
    upload_id: int | None = None,
) -> int:
    """Skip fresh or busy staging files and recheck age under the writer's lock."""
    cutoff = time.time() - max(0, max_age_seconds)
    try:
        if path.lstat().st_mtime > cutoff:
            return 0
        if upload_id is None:
            path.unlink()
        else:
            with _try_upload_lock(path.parent, upload_id) as acquired:
                if not acquired or path.lstat().st_mtime > cutoff:
                    return 0
                path.unlink()
        return 1
    except OSError:
        return 0


def purge_expired_material_cache(
    target_dir: Path,
    cache_ttl_seconds: int,
    *,
    orphan_max_age_seconds: int = ORPHAN_DOWNLOAD_MAX_AGE_SECONDS,
) -> int:
    """Remove stale staging files and expired material cache entries without waiting on writers."""
    if not target_dir.exists():
        return 0
    removed = 0

    for orphan in target_dir.glob(".dl_*.part"):
        removed += _purge_stale_download(orphan, orphan_max_age_seconds)
    for orphan in list(target_dir.glob("*.download")):
        match = UPLOAD_ORPHAN_RE.match(orphan.name)
        removed += _purge_stale_download(
            orphan, orphan_max_age_seconds, upload_id=int(match.group(1)) if match else None
        )

    def _expired_meta(path: Path) -> dict[str, Any] | None:
        parsed = _read_upload_cache_meta(path)
        if parsed is None:
            return {}  # Damaged metadata is also eligible for removal.
        meta, cached_at = parsed
        return meta if time.time() - cached_at >= cache_ttl_seconds else None

    if cache_ttl_seconds > 0:
        for meta_path in list(target_dir.glob("upload_*.meta.json")):
            match = UPLOAD_CACHE_META_RE.match(meta_path.name)
            if match is None or _expired_meta(meta_path) is None:
                continue
            with _try_upload_lock(target_dir, int(match.group(1))) as acquired:
                if not acquired:
                    continue
                meta = _expired_meta(meta_path)
                if meta is None:
                    continue

                for field in ("cached_file", "extracted_file"):
                    name = str(meta.get(field) or "")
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
        if match is None or cache_file.name.endswith((".meta.json", ".download")) or not cache_file.is_file():
            continue
        upload_id = int(match.group(1))
        meta_path = _meta_file_path(target_dir, upload_id)
        if meta_path.exists():
            continue
        with _try_upload_lock(target_dir, upload_id) as acquired:
            if not acquired or meta_path.exists():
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

    def _clear(directory: Path) -> int:
        if directory.is_symlink():
            with contextlib.suppress(OSError):
                directory.unlink(missing_ok=True)
            return 0
        if not directory.exists():
            return 0
        files = [p for p in directory.rglob("*") if not p.is_symlink() and p.is_file()]
        shutil.rmtree(directory, ignore_errors=True)
        return sum(not path.exists() for path in files)

    return {
        "materials_removed": _clear(resolved.materials_cache_dir),
        "calendars_removed": _clear(resolved.calendar_cache_dir),
        "agent_downloads_removed": _clear(resolved.cache_dir / "agent_downloads"),
    }


def _load_fresh_cached_upload(
    target_dir: Path,
    upload_id: int,
    *,
    requested_filename: str = "",
    cache_ttl_seconds: int = DEFAULT_MATERIAL_CACHE_TTL_SECONDS,
) -> tuple[Path, str, Path | None, dict[str, Any] | None] | None:
    if cache_ttl_seconds <= 0:
        return None
    meta_path = _meta_file_path(target_dir, upload_id)
    if not meta_path.exists():
        return None
    parsed_meta = _read_upload_cache_meta(meta_path)
    if parsed_meta is None:
        return None
    meta, cached_at = parsed_meta
    cached_name = str(meta.get("cached_file") or "")
    stored_filename = str(meta.get("filename") or "")
    if not cached_name or (time.time() - cached_at) >= cache_ttl_seconds:
        return None
    if (
        requested_filename
        and stored_filename
        and not _requested_filename_matches(requested_filename, stored_filename)
    ):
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
    disabled: frozenset[str] = frozenset(),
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
    if disabled & {
        "list_course_materials", "get_course_modules", "list_course_files", "get_course_file_download_link",
    }:
        raise AppError("tool_disabled", "課件下載所需的資料來源已停用。")
    effective_listing = (
        listing
        if listing is not None
        else _fetch_course_file_listing(tc, course_id, include_modules=False)
    )
    effective_listing = filter_course_files(effective_listing, disabled)
    if effective_listing.get("course_id", course_id) != course_id:
        raise AppError("course_mismatch", "課件清單與指定課程不一致。")
    upload = find_upload_in_listing(effective_listing, upload_id)
    if upload is None:
        raise AppError(
            "upload_not_found_in_course",
            f"upload_id={upload_id} 不在課程 {course_id} 的可見附件清單中，已拒絕下載。",
            hint="請重新呼叫 list_course_files，確認 upload_id 與 course_id 是否配對。",
        )
    if upload.get("downloadable") is False or not _download_permitted(upload.get("allow_download")):
        raise AppError(
            "download_not_allowed",
            f"該課件（upload_id={upload_id}）有禁止下載、已刪除或不一致的權限記錄，已拒絕下載與快取。",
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
            if (
                content_len.isascii()
                and content_len.isdigit()
                and int(content_len) > MAX_MATERIAL_BYTES
            ):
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
            if is_login_redirect_url(final_url) or (
                _should_check_login_html(
                    headers_lower,
                    final_url=final_url,
                    current_url=source_url,
                    filename_hint=resolved_name,
                    has_cookies=True,
                )
                and _looks_like_login_html(downloaded_head)
            ):
                raise AppError(
                    "not_authenticated",
                    "課件下載會話已失效：伺服器回傳登入頁面而非檔案。",
                    hint="請在本機執行 `cityu-tronclass-mcp login-browser` 重新登入。",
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
            expect_pdf=_expect_pdf_for_filename(resolved_name),
            filename_hint=resolved_name,
        )

    if not resolved_name:
        cd_name = _filename_from_content_disposition(headers_lower.get("content-disposition", ""))
        if cd_name:
            resolved_name = _safe_filename(cd_name, "")
    if not resolved_name:
        parsed_final = urlparse(final_url)
        url_name = Path(parsed_final.path).name
        if url_name.lower() == "blob" and parsed_final.path.lower().startswith("/api/uploads/"):
            url_name = ""
        resolved_name = _safe_filename(unquote(url_name), f"upload_{upload_id}")
    if not downloaded_head and staged_path.exists():
        with contextlib.suppress(OSError), staged_path.open("rb") as fh:
            downloaded_head = fh.read(8192)
    resolved_name = _complete_filename_extension(
        resolved_name,
        headers_lower,
        final_url,
        head_bytes=downloaded_head,
    )
    if _filename_extension(resolved_name) == ".pdf":
        _validate_pdf_payload(downloaded_head)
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

    target_dir = cache_dir or (getattr(vault, "paths", None) or resolve_paths()).materials_cache_dir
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
                ext = _filename_extension(resolved_name) or ".bin"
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
