"""Public CityU Macau academic calendar discovery and PDF text extraction."""

from __future__ import annotations

import contextlib
import hashlib
import re
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pydantic import BaseModel
from pypdf import PdfReader

from .config import (
    ACADEMIC_CALENDAR_INDEX_URL,
    ALLOWED_CALENDAR_HOSTS,
    DEFAULT_USER_AGENT,
    build_ssl_context,
    resolve_paths,
)
from .errors import AppError
from .http_client import (
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    request_get_with_retry,
    stream_download_verified,
)
from .materials import _purge_stale_download
from .vault import _cross_process_lock

YEAR_PATTERN = re.compile(r"(20\d{2})\s*[-–—－/／]\s*((?:20)?\d{2})(?!\d)")
MAX_PDF_BYTES = 15 * 1024 * 1024
DEFAULT_CALENDAR_CACHE_TTL_SECONDS = 7 * 86400
_EVENING_TRACK_MARKERS = (
    "夜間",
    "夜间",
    "4段",
    "四段",
    "evening",
)
_EVENING_TRACK_PATTERN = re.compile(
    r"(?:"
    r"(?<![A-Za-z0-9])(?:4|four)\s*(?:[-‐‑‒–—―－_]\s*)?terms?(?![A-Za-z0-9])"
    r"|(?<![0-9])[4四]\s*[學学]期制"
    r")",
    re.IGNORECASE,
)
_CALENDAR_MARKERS = ("校曆", "校历", "calendar")
_CALENDAR_CACHE_LOCKS_GUARD = threading.Lock()
_CALENDAR_CACHE_LOCKS: dict[Path, threading.RLock] = {}
_CALENDAR_CACHE_LOCK_STATE = threading.local()


def _get_calendar_cache_lock(cache_dir: Path) -> threading.RLock:
    key = cache_dir.resolve()
    with _CALENDAR_CACHE_LOCKS_GUARD:
        lock = _CALENDAR_CACHE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _CALENDAR_CACHE_LOCKS[key] = lock
        return lock


def _calendar_cache_lock_path(cache_dir: Path) -> Path:
    return cache_dir / ".calendar-cache.lock"


@contextlib.contextmanager
def _calendar_cache_lock(cache_dir: Path):
    """Serialize calendar cache read/write/cleanup across threads and processes."""
    key = cache_dir.resolve()
    lock = _get_calendar_cache_lock(cache_dir)
    with lock:
        depths = getattr(_CALENDAR_CACHE_LOCK_STATE, "depths", None)
        if depths is None:
            depths = {}
            _CALENDAR_CACHE_LOCK_STATE.depths = depths
        depth = depths.get(key, 0)
        if depth == 0:
            try:
                with _cross_process_lock(
                    _calendar_cache_lock_path(cache_dir),
                    timeout=90.0,
                ):
                    depths[key] = 1
                    try:
                        yield
                    finally:
                        depths.pop(key, None)
            except AppError as exc:
                if exc.code == "vault_locked":
                    raise AppError(
                        "calendar_cache_busy",
                        "校曆快取正在被另一個程序更新，請稍後重試。",
                        hint="請等待目前的校曆下載完成後再重試。",
                    ) from exc
                raise
            return
        depths[key] = depth + 1
        try:
            yield
        finally:
            depths[key] = depth


class AcademicCalendarEntry(BaseModel):
    """Official CityU Macau academic calendar PDF entry."""

    title: str
    academic_year: str
    track: str
    pdf_url: str
    source_page_url: str


def _looks_like_calendar(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _CALENDAR_MARKERS)


def _is_evening_track_title(title: str) -> bool:
    lowered = title.lower()
    return any(marker in lowered for marker in _EVENING_TRACK_MARKERS) or bool(
        _EVENING_TRACK_PATTERN.search(title)
    )


def _classify_track(title: str) -> str:
    if _is_evening_track_title(title):
        return "evening_4_term"
    if _looks_like_calendar(title):
        return "regular"
    return "other"


def _extract_year(title: str) -> str:
    for match in YEAR_PATTERN.finditer(title):
        start_year = int(match.group(1))
        end_raw = match.group(2)
        end_year = int(end_raw) if len(end_raw) == 4 else 2000 + int(end_raw)
        if end_year == start_year + 1:
            return f"{start_year}-{end_year}"
    return ""


def _calendar_title_score(title: str) -> int:
    """Rank calendar link titles so generic labels cannot lock richer titles."""
    if not title.strip():
        return -1
    score = 0
    if _extract_year(title):
        score += 2
    if _looks_like_calendar(title):
        score += 1
    if _is_evening_track_title(title):
        score += 2
    return score


def parse_calendar_index_html(
    html: str,
    source_page_url: str = ACADEMIC_CALENDAR_INDEX_URL,
) -> list[AcademicCalendarEntry]:
    """Parse official calendar PDF links from CityU Macau's academic calendar page."""
    soup = BeautifulSoup(html, "html.parser")
    entries: list[AcademicCalendarEntry] = []
    entry_index_by_url: dict[str, int] = {}
    title_rank_by_url: dict[str, tuple[bool, int]] = {}

    for link in soup.find_all("a", href=True):
        href = str(link["href"]).strip()
        if ".pdf" not in href.lower():
            continue
        try:
            abs_url = urljoin(source_page_url, href)
            parsed = urlparse(abs_url)
            host = (parsed.hostname or "").lower()
            _ = parsed.port
        except ValueError:
            continue
        if parsed.scheme != "https" or host not in ALLOWED_CALENDAR_HOSTS:
            continue
        filename = unquote(Path(parsed.path).name).strip()
        link_title = " ".join(link.get_text(" ", strip=True).split())
        existing_index = entry_index_by_url.get(abs_url)
        if existing_index is not None:
            if not link_title:
                continue
            new_rank = (True, _calendar_title_score(link_title))
            if new_rank <= title_rank_by_url.get(abs_url, (False, -1)):
                continue
            title = link_title
            title_rank_by_url[abs_url] = new_rank
            metadata_text = f"{title} {filename}".strip()
            academic_year = _extract_year(title) or _extract_year(filename)
            track = _classify_track(metadata_text)
            if track == "other" and academic_year:
                track = "regular"
            entries[existing_index] = AcademicCalendarEntry(
                title=title,
                academic_year=academic_year,
                track=track,
                pdf_url=abs_url,
                source_page_url=source_page_url,
            )
            continue
        title = link_title or filename
        metadata_text = f"{title} {filename}".strip()
        academic_year = _extract_year(title) or _extract_year(filename)
        if not academic_year and not _looks_like_calendar(metadata_text):
            continue
        track = _classify_track(metadata_text)
        if track == "other" and academic_year:
            track = "regular"
        entry_index_by_url[abs_url] = len(entries)
        title_rank_by_url[abs_url] = (
            (True, _calendar_title_score(link_title))
            if link_title
            else (False, _calendar_title_score(filename))
        )
        entries.append(
            AcademicCalendarEntry(
                title=title,
                academic_year=academic_year,
                track=track,
                pdf_url=abs_url,
                source_page_url=source_page_url,
            )
        )

    entries.sort(key=lambda item: (item.academic_year, item.track == "regular"), reverse=True)
    return entries


def _resolve_calendar_redirect(current: str, location: str) -> str:
    try:
        next_url = urljoin(current, location)
        parsed = urlparse(next_url)
        _ = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise AppError("invalid_redirect", "校曆頁面重導向位址格式無效。") from exc
    return next_url


def _fetch_verified_html(url: str, *, transport: httpx.BaseTransport | None = None) -> tuple[str, str]:
    ensure_allowed_url(url, allowed_hosts=ALLOWED_CALENDAR_HOSTS, error_code="disallowed_calendar_host")
    kwargs: dict[str, Any] = {
        "headers": {"User-Agent": DEFAULT_USER_AGENT},
        "timeout": 20.0,
        "follow_redirects": False,
        "verify": build_ssl_context(),
        "trust_env": False,
    }
    if transport is not None:
        kwargs["transport"] = transport

    current = url
    with httpx.Client(**kwargs) as client:
        for _ in range(6):
            ensure_allowed_url(current, allowed_hosts=ALLOWED_CALENDAR_HOSTS, error_code="disallowed_calendar_host")
            try:
                host = (urlparse(current).hostname or "cityu.edu.mo").lower()
            except ValueError as exc:
                raise AppError("invalid_redirect", "校曆頁面重導向位址格式無效。") from exc
            limiter = get_shared_rate_limiter(host, rpm=30)
            breaker = get_shared_circuit_breaker(host)
            try:
                resp = request_get_with_retry(
                    client,
                    current,
                    rate_limiter=limiter,
                    circuit_breaker=breaker,
                )
            except httpx.HTTPError as exc:
                if (
                    isinstance(exc, httpx.RemoteProtocolError)
                    and "location header" in str(exc).lower()
                ):
                    raise AppError(
                        "invalid_redirect",
                        "校曆頁面重導向位址格式無效。",
                    ) from exc
                raise AppError(
                    "calendar_fetch_failed",
                    f"無法讀取澳門城市大學校曆頁面：{type(exc).__name__}",
                ) from exc
            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                loc = loc.strip() if isinstance(loc, str) else ""
                if not loc:
                    raise AppError(
                        "missing_location",
                        f"校曆頁面重導向回應缺少 Location（HTTP {resp.status_code}）。",
                    )
                current = _resolve_calendar_redirect(current, loc)
                continue
            if resp.status_code >= 400:
                raise AppError("calendar_fetch_failed", f"校曆頁面回傳 HTTP {resp.status_code}")
            return resp.text, str(resp.url)
    raise AppError("too_many_redirects", "校曆頁面重導向次數過多。")


def fetch_calendar_index(
    *,
    index_url: str = ACADEMIC_CALENDAR_INDEX_URL,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch and parse CityU Macau's public academic calendar index page."""
    html, final_url = _fetch_verified_html(index_url, transport=transport)
    calendars = parse_calendar_index_html(html, source_page_url=final_url)
    return {
        "ok": True,
        "source_url": final_url,
        "fetched_at": datetime.now(UTC).isoformat(),
        "count": len(calendars),
        "calendars": [entry.model_dump() for entry in calendars],
    }


def _select_calendar(
    calendars: list[AcademicCalendarEntry],
    academic_year: str = "",
    track: str = "regular",
) -> AcademicCalendarEntry:
    if not calendars:
        raise AppError("calendar_not_found", "未在官方頁面找到任何校曆 PDF 連結。")

    candidates = calendars
    if academic_year.strip():
        raw_year = academic_year.strip()
        normalized = _extract_year(raw_year) or raw_year
        if re.fullmatch(r"20\d{2}", normalized):
            year_matches = [
                c
                for c in candidates
                if c.academic_year == normalized
                or c.academic_year.startswith(f"{normalized}-")
            ]
        else:
            year_matches = [c for c in candidates if c.academic_year == normalized]
        if not year_matches:
            raise AppError(
                "calendar_not_found",
                f"找不到學年 `{academic_year}` 的校曆。",
                details={"available_years": sorted({c.academic_year for c in calendars if c.academic_year}, reverse=True)},
            )
        candidates = year_matches

    if track.strip():
        track_name = track.strip()
        track_matches = [c for c in candidates if c.track == track_name]
        if not track_matches:
            raise AppError(
                "calendar_not_found",
                f"找不到校曆類別 `{track_name}` 的校曆。",
                details={
                    "available_tracks": sorted({c.track for c in candidates if c.track})
                },
            )
        return track_matches[0]

    return candidates[0]


def _purge_expired_calendar_cache(cache_dir: Path, cache_ttl_seconds: int) -> None:
    if not cache_dir.exists() or cache_ttl_seconds < 0:
        return
    with _calendar_cache_lock(cache_dir):
        now = time.time()
        for part in cache_dir.glob(".dl_*.part"):
            _purge_stale_download(part)
        for path in cache_dir.glob("*.pdf"):
            try:
                if (now - path.stat().st_mtime) >= cache_ttl_seconds or not _is_pdf_file(path):
                    path.unlink(missing_ok=True)
            except OSError:
                pass


def _is_pdf_file(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            head = fh.read(16)
        return head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"%PDF-")
    except OSError:
        return False


def read_calendar_pdf(
    *,
    academic_year: str = "",
    track: str = "regular",
    max_pages: int = 6,
    refresh: bool = False,
    cache_ttl_seconds: int = DEFAULT_CALENDAR_CACHE_TTL_SECONDS,
    index_url: str = ACADEMIC_CALENDAR_INDEX_URL,
    cache_dir: Path | None = None,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Download (with local TTL cache and streaming host verification) and extract calendar PDF text."""
    index_result = fetch_calendar_index(index_url=index_url, transport=transport)
    entries = [AcademicCalendarEntry.model_validate(item) for item in index_result["calendars"]]
    selected = _select_calendar(entries, academic_year=academic_year, track=track)

    target_cache_dir = cache_dir or resolve_paths().calendar_cache_dir
    target_cache_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(selected.pdf_url.encode("utf-8")).hexdigest()[:16]
    pdf_path = target_cache_dir / f"{digest}.pdf"

    with _calendar_cache_lock(target_cache_dir):
        _purge_expired_calendar_cache(target_cache_dir, cache_ttl_seconds)
        cached_valid_pdf = (
            pdf_path.exists() and pdf_path.stat().st_size > 0 and _is_pdf_file(pdf_path)
        )
        if pdf_path.exists() and not cached_valid_pdf:
            pdf_path.unlink(missing_ok=True)
        is_fresh = (
            not refresh
            and cached_valid_pdf
            and (time.time() - pdf_path.stat().st_mtime) < max(0, cache_ttl_seconds)
        )
        from_cache = is_fresh
        if not is_fresh:
            try:
                stream_download_verified(
                    selected.pdf_url,
                    pdf_path,
                    allowed_hosts=ALLOWED_CALENDAR_HOSTS,
                    max_bytes=MAX_PDF_BYTES,
                    timeout=25.0,
                    transport=transport,
                    host_error_code="disallowed_calendar_host",
                    size_error_code="calendar_pdf_too_large",
                    fetch_error_code="calendar_pdf_fetch_failed",
                )
            except AppError as exc:
                if pdf_path.exists() and not _is_pdf_file(pdf_path):
                    pdf_path.unlink(missing_ok=True)
                if exc.code == "not_authenticated" or (
                    exc.code == "calendar_pdf_fetch_failed"
                    and any(
                        token in (exc.message or "")
                        for token in ("PDF", "HTML", "登入")
                    )
                ):
                    raise AppError(
                        "calendar_pdf_parse_failed",
                        "官方校曆回應不是有效 PDF（可能被校園網登入頁或 WAF 攔截）。",
                    ) from exc
                raise
            if not _is_pdf_file(pdf_path):
                pdf_path.unlink(missing_ok=True)
                raise AppError(
                    "calendar_pdf_parse_failed",
                    "官方校曆回應不是有效 PDF（可能被校園網登入頁或 WAF 攔截）。",
                )

        try:
            # The PDF may be served from cache for a week. Distinguish a new
            # index lookup from a new copy (including revisions at the same URL).
            with pdf_path.open("rb") as pdf:
                pdf_sha256 = hashlib.file_digest(pdf, "sha256").hexdigest()
            pdf_cached_at = datetime.fromtimestamp(pdf_path.stat().st_mtime, UTC).isoformat()
            reader = PdfReader(str(pdf_path))
            total_pages = len(reader.pages)
            if total_pages == 0:
                raise AppError("calendar_pdf_empty", "官方校曆 PDF 沒有任何頁面，無法擷取文字。")
            limit = max(1, min(max_pages, total_pages))
            pages: list[dict[str, Any]] = []
            non_ws_chars = 0
            for idx in range(limit):
                text = (reader.pages[idx].extract_text() or "").strip()
                non_ws_chars += len("".join(text.split()))
                pages.append({"page": idx + 1, "text": text})
        except AppError:
            pdf_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            pdf_path.unlink(missing_ok=True)
            raise AppError(
                "calendar_pdf_parse_failed",
                f"無法解析校曆 PDF：{type(exc).__name__}",
            ) from exc

    needs_visual_review = non_ws_chars < 40
    note = (
        "提取到的純文字極少，該官方校曆 PDF 可能為掃描圖片或向量圖表；請直接開啟 pdf_url 核對開學週與公眾假期。"
        if needs_visual_review
        else "已從官方校曆 PDF 提取文字；請核對開學首週與公眾假期後再生成課表 .ics。"
    )

    return {
        "ok": True,
        "calendar": selected.model_dump(),
        "total_pages": total_pages,
        "extracted_pages": limit,
        "from_cache": from_cache,
        "pdf_cached_at": pdf_cached_at,
        "pdf_sha256": pdf_sha256,
        "needs_visual_review": needs_visual_review,
        "note": note,
        "pages": pages,
        "fetched_at": datetime.now(UTC).isoformat(),
    }
