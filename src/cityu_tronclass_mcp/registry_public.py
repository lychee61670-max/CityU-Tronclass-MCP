"""Public CityU Macau Registry (教務處) notices and downloadable application forms."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import (
    ALLOWED_REGISTRY_HOSTS,
    DEFAULT_USER_AGENT,
    REGISTRY_API_BASE,
    REGISTRY_FORMS_URL,
    build_ssl_context,
)
from .errors import AppError
from .http_client import (
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    request_get_with_retry,
)
from .privacy import strip_hidden_html
from .search_text import search_key

REGISTRY_CATEGORY_BY_LANG: dict[str, int | None] = {
    "zh": 22,  # 通知公告
    "en": 54,  # Announcement
    "all": None,
}
DOC_EXTENSIONS = (".pdf", ".doc", ".docx", ".xls", ".xlsx")


def registry_search_key(value: str) -> str:
    """Fold Registry terminology for local comparisons while preserving official wording."""
    # The Registry uses both 成績覆核 (link) and 成績複核 (filename).
    folded = search_key(value).replace(" ", "").replace("覆核", "复核").replace("选课", "选科")
    return folded.replace("加/退选", "加选/退选").replace("加退选", "加选/退选")


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    soup = BeautifulSoup(strip_hidden_html(raw_html), "html.parser")
    return " ".join(soup.get_text(" ", strip=True).split())


def _extract_doc_attachments(raw_html: str, *, base_url: str = REGISTRY_FORMS_URL) -> list[dict[str, str]]:
    if not raw_html:
        return []
    soup = BeautifulSoup(strip_hidden_html(raw_html), "html.parser")
    attachments: list[dict[str, str]] = []
    by_url: dict[str, dict[str, str]] = {}
    explicit_title_urls: set[str] = set()
    for link in soup.find_all("a", href=True):
        href = str(link["href"]).strip()
        try:
            abs_url = urljoin(base_url, href)
            ensure_allowed_url(abs_url, allowed_hosts=ALLOWED_REGISTRY_HOSTS)
            parsed = urlparse(abs_url)
        except (ValueError, AppError):
            continue
        ext = Path(parsed.path).suffix.lower()
        if ext not in DOC_EXTENSIONS:
            continue
        link_title = " ".join(link.get_text(" ", strip=True).split())
        if abs_url in by_url:
            if link_title and abs_url not in explicit_title_urls:
                by_url[abs_url]["title"] = link_title
                explicit_title_urls.add(abs_url)
            continue
        title = link_title or Path(unquote(parsed.path)).name
        attachment = {"title": title, "file_type": ext.lstrip("."), "url": abs_url}
        attachments.append(attachment)
        by_url[abs_url] = attachment
        if link_title:
            explicit_title_urls.add(abs_url)
    return attachments


def _wp_header_count(resp: httpx.Response, name: str) -> int | None:
    raw = resp.headers.get(name)
    if raw is None:
        return None
    raw = raw.strip()
    if not raw or not raw.isascii() or not raw.isdigit():
        return None
    return int(raw)


def _rendered_field(post: dict[str, Any], key: str) -> str:
    field = post.get(key)
    if not isinstance(field, dict):
        return ""
    return str(field.get("rendered") or "")


def parse_registry_post(post: dict[str, Any], *, include_full_content: bool = False) -> dict[str, Any]:
    """Normalize a WordPress REST post from `registry.cityu.edu.mo`."""
    title_raw = _rendered_field(post, "title")
    excerpt_raw = _rendered_field(post, "excerpt")
    content_raw = _rendered_field(post, "content")
    raw_id = post.get("id")
    if isinstance(raw_id, bool) or raw_id is None:
        post_id = 0
    else:
        try:
            post_id = int(raw_id)
        except (TypeError, ValueError, OverflowError):
            post_id = 0
    link = str(post.get("link") or "").strip()
    if link:
        ensure_allowed_url(
            link,
            allowed_hosts=ALLOWED_REGISTRY_HOSTS,
            error_code="disallowed_registry_host",
        )

    item: dict[str, Any] = {
        "id": post_id,
        "date": str(post.get("date") or ""),
        "modified": str(post.get("modified") or ""),
        "title": _strip_html(title_raw),
        "excerpt": _strip_html(excerpt_raw),
        "link": link,
        "categories": post.get("categories") if isinstance(post.get("categories"), list) else [],
        "attachments": _extract_doc_attachments(content_raw, base_url=link or REGISTRY_FORMS_URL),
    }
    if include_full_content:
        soup = BeautifulSoup(strip_hidden_html(content_raw), "html.parser")
        lines = [" ".join(line.split()) for line in soup.stripped_strings]
        item["content_text"] = "\n".join(line for line in lines if line)
    return item


def _resolve_registry_redirect(current: str, location: str) -> str:
    try:
        next_url = urljoin(current, location)
        parsed = urlparse(next_url)
        _ = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise AppError("invalid_redirect", "教務處網站重導向位址格式無效。") from exc
    return next_url


def _get_verified_registry(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    accept: str = "application/json, text/html;q=0.9, */*;q=0.8",
    transport: httpx.BaseTransport | None = None,
) -> httpx.Response:
    ensure_allowed_url(url, allowed_hosts=ALLOWED_REGISTRY_HOSTS, error_code="disallowed_registry_host")
    kwargs: dict[str, Any] = {
        "headers": {"User-Agent": DEFAULT_USER_AGENT, "Accept": accept},
        "timeout": 20.0,
        "follow_redirects": False,
        "verify": build_ssl_context(),
        "trust_env": False,
    }
    if transport is not None:
        kwargs["transport"] = transport

    current = url
    limiter = get_shared_rate_limiter(ALLOWED_REGISTRY_HOSTS and "registry.cityu.edu.mo", rpm=30)
    breaker = get_shared_circuit_breaker("registry.cityu.edu.mo")
    with httpx.Client(**kwargs) as client:
        for hop in range(6):
            ensure_allowed_url(
                current, allowed_hosts=ALLOWED_REGISTRY_HOSTS, error_code="disallowed_registry_host"
            )
            try:
                resp = request_get_with_retry(
                    client,
                    current,
                    params=params if hop == 0 else None,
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
                        "教務處網站重導向位址格式無效。",
                    ) from exc
                raise AppError(
                    "registry_fetch_failed",
                    f"無法連線至澳門城市大學教務處網站：{type(exc).__name__}",
                ) from exc

            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                loc = loc.strip() if isinstance(loc, str) else ""
                if not loc:
                    raise AppError(
                        "missing_location",
                        f"教務處網站重導向回應缺少 Location（HTTP {resp.status_code}）。",
                    )
                current = _resolve_registry_redirect(current, loc)
                continue
            return resp

    raise AppError("too_many_redirects", "教務處網站重導向次數過多。")


def list_registry_notices(
    *,
    keyword: str = "",
    language: str = "zh",
    page: int = 1,
    page_size: int = 10,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """List official notices published by CityU Macau Registry (`registry.cityu.edu.mo`)."""
    lang_norm = (language or "zh").strip().lower()
    if lang_norm not in REGISTRY_CATEGORY_BY_LANG:
        raise AppError(
            "invalid_language",
            f"不支援的語言篩選：{language}",
            details={"supported_languages": sorted(REGISTRY_CATEGORY_BY_LANG.keys())},
        )

    safe_page = max(1, page)
    safe_size = max(1, min(page_size, 30))
    params: dict[str, Any] = {"page": safe_page, "per_page": safe_size}
    cat_id = REGISTRY_CATEGORY_BY_LANG[lang_norm]
    if cat_id is not None:
        params["categories"] = cat_id
    if keyword.strip():
        params["search"] = keyword.strip()

    url = f"{REGISTRY_API_BASE}/posts"
    resp = _get_verified_registry(url, params=params, accept="application/json", transport=transport)
    if resp.status_code == 400:
        try:
            err_json = resp.json()
        except ValueError:
            err_json = {}
        if isinstance(err_json, dict) and err_json.get("code") == "rest_post_invalid_page_number":
            return {
                "ok": True,
                "source_url": str(resp.url),
                "fetched_at": datetime.now(UTC).isoformat(),
                "language": lang_norm,
                "page": safe_page,
                "page_size": safe_size,
                "total": _wp_header_count(resp, "x-wp-total"),
                "total_pages": _wp_header_count(resp, "x-wp-totalpages"),
                "count": 0,
                "notices": [],
                "out_of_range": True,
            }

    if resp.status_code >= 400:
        raise AppError("registry_fetch_failed", f"查詢教務處公告失敗（HTTP {resp.status_code}）。")

    try:
        posts = resp.json()
    except ValueError as exc:
        raise AppError("invalid_json", "教務處公告 API 回傳非 JSON 資料。") from exc

    if not isinstance(posts, list):
        raise AppError("unexpected_upstream_schema", "教務處公告回傳格式非陣列。")

    notices = [parse_registry_post(p, include_full_content=False) for p in posts if isinstance(p, dict)]
    total = _wp_header_count(resp, "x-wp-total")
    total_pages = _wp_header_count(resp, "x-wp-totalpages")
    pagination_known = total is not None and total_pages is not None
    if total is None:
        total = len(notices)
    if total_pages is None:
        total_pages = 1

    return {
        "ok": True,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        "language": lang_norm,
        "page": safe_page,
        "page_size": safe_size,
        "total": total,
        "total_pages": total_pages,
        "pagination_known": pagination_known,
        "count": len(notices),
        "notices": notices,
        "out_of_range": False,
    }


def get_registry_notice_detail(
    post_id: int,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch full content and downloadable attachments for a Registry notice by post ID."""
    if post_id <= 0:
        raise AppError("invalid_post_id", "教務處公告 ID 必須為正整數。")
    url = f"{REGISTRY_API_BASE}/posts/{post_id}"
    resp = _get_verified_registry(url, accept="application/json", transport=transport)
    if resp.status_code == 404:
        raise AppError("notice_not_found", f"找不到編號為 {post_id} 的教務處公告。")
    if resp.status_code >= 400:
        raise AppError("registry_fetch_failed", f"讀取教務處公告詳情失敗（HTTP {resp.status_code}）。")

    try:
        post = resp.json()
    except ValueError as exc:
        raise AppError("invalid_json", "教務處公告詳情回傳非 JSON 資料。") from exc

    if not isinstance(post, dict):
        raise AppError("unexpected_upstream_schema", "教務處公告詳情格式異常。")

    return {
        "ok": True,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        "notice": parse_registry_post(post, include_full_content=True),
    }


def parse_registry_forms_html(
    html: str,
    *,
    source_url: str = REGISTRY_FORMS_URL,
    keyword: str = "",
) -> list[dict[str, str]]:
    """Extract official downloadable application forms from Registry downloads page."""
    forms = _extract_doc_attachments(html, base_url=source_url)
    kw = registry_search_key(keyword)
    if kw:
        forms = [
            f
            for f in forms
            if kw in registry_search_key(f["title"])
            or kw in registry_search_key(unquote(Path(urlparse(f["url"]).path).name))
        ]
    return forms


def list_registry_forms(
    *,
    keyword: str = "",
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """List official downloadable forms from CityU Macau Registry (no login required)."""
    resp = _get_verified_registry(REGISTRY_FORMS_URL, accept="text/html", transport=transport)
    if resp.status_code >= 400:
        raise AppError("registry_fetch_failed", f"讀取教務處表格下載頁失敗（HTTP {resp.status_code}）。")

    forms = parse_registry_forms_html(resp.text, source_url=str(resp.url), keyword=keyword)
    return {
        "ok": True,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        "keyword": keyword.strip(),
        "count": len(forms),
        "forms": forms,
    }
