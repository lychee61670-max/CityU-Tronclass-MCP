"""Courseware file listing, safe streaming download, TTL cache, and document text extraction."""

from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import docx
import httpx
from pptx import Presentation
from pypdf import PdfReader

from .config import ALLOWED_MEDIA_HOSTS, BASE_URL, resolve_paths
from .errors import AppError
from .http_client import TronClassHttpClient, ensure_allowed_url, stream_download_verified
from .tronclass import TronClassClient
from .vault import SessionVault

MAX_MATERIAL_BYTES = 25 * 1024 * 1024
DEFAULT_MATERIAL_CACHE_TTL_SECONDS = 7 * 86400
TEXT_EXTENSIONS = frozenset({".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm", ".py", ".sql", ".js", ".ts"})
CD_FILENAME_RE = re.compile(r"""filename\*?=(?:UTF-8''|"?)([^";]+)""", re.IGNORECASE)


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
            files.append(
                {
                    "upload_id": up.get("id"),
                    "name": up.get("name") or "",
                    "size": up.get("size"),
                    "type": up.get("type") or "",
                    "allow_download": up.get("allow_download"),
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


def _load_fresh_cached_upload(
    target_dir: Path,
    upload_id: int,
    *,
    requested_filename: str = "",
    cache_ttl_seconds: int = DEFAULT_MATERIAL_CACHE_TTL_SECONDS,
) -> tuple[Path, str] | None:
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
    candidate = target_dir / cached_name
    if not candidate.is_file() or candidate.stat().st_size == 0:
        return None
    return candidate, stored_filename or candidate.name


def download_and_read_upload(
    vault: SessionVault,
    upload_id: int,
    *,
    filename: str = "",
    offset: int = 0,
    max_chars: int = 12000,
    refresh: bool = False,
    cache_ttl_seconds: int = DEFAULT_MATERIAL_CACHE_TTL_SECONDS,
    cache_dir: Path | None = None,
    http_client: TronClassHttpClient | None = None,
    media_transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Download (with TTL cache and streaming host verification) and extract text from an upload."""
    if upload_id <= 0:
        raise AppError("invalid_upload_id", "upload_id 必須為正整數。")

    target_dir = cache_dir or resolve_paths().materials_cache_dir
    target_dir.mkdir(parents=True, exist_ok=True)

    blob_path = f"/api/uploads/{upload_id}/blob"
    source_url = f"{BASE_URL}{blob_path}"
    requested_name = _safe_filename(filename, "") if filename.strip() else ""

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

    if cached is not None:
        cached_path, resolved_name = cached
    else:
        client = http_client or TronClassHttpClient(vault)
        resp = client.get_raw(blob_path, accept="*/*", allow_identity_redirect=False, follow_redirects=False)

        resolved_name = requested_name
        staged_path = target_dir / f"upload_{upload_id}.download"

        if 300 <= resp.status_code < 400:
            location = resp.headers.get("location", "")
            if not location:
                raise AppError("download_failed", "課件下載未返回有效的重導向位址。")
            signed_url = urljoin(source_url, location)
            ensure_allowed_url(
                signed_url,
                allowed_hosts=ALLOWED_MEDIA_HOSTS,
                error_code="disallowed_media_host",
            )
            _, headers_lower, final_url = stream_download_verified(
                signed_url,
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
        elif resp.status_code >= 400:
            raise AppError("download_failed", f"下載課件失敗（HTTP {resp.status_code}）。")
        else:
            if len(resp.content) > MAX_MATERIAL_BYTES:
                raise AppError("file_too_large", "課件檔案超過 25 MB 下載上限。")
            staged_path.write_bytes(resp.content)
            headers_lower = {str(k).lower(): str(v) for k, v in resp.headers.items()}
            final_url = str(resp.url)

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
        staged_path.replace(cached_path)
        _meta_file_path(target_dir, upload_id).write_text(
            json.dumps(
                {
                    "upload_id": upload_id,
                    "filename": resolved_name,
                    "cached_file": cached_path.name,
                    "size_bytes": cached_path.stat().st_size,
                    "cached_at": time.time(),
                },
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

    text, meta = extract_document_text(cached_path, filename=resolved_name)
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
        "size_bytes": cached_path.stat().st_size,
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
