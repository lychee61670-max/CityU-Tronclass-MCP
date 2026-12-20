"""Public CityU Macau Library Primo VE search, opening hours, and announcements."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import (
    ALLOWED_LIBRARY_HOSTS,
    DEFAULT_USER_AGENT,
    LIBRARY_ANNOUNCEMENTS_URL,
    LIBRARY_HOST,
    LIBRARY_HOURS_URL,
    PRIMO_HOST,
    PRIMO_VID,
    build_ssl_context,
)
from .errors import AppError
from .http_client import (
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    request_get_with_retry,
)

PRIMO_PNX_API_URL = f"https://{PRIMO_HOST}/primaws/rest/pub/pnxs"

PRIMO_SCOPE_MAP: dict[str, tuple[str, str]] = {
    "all": ("Everything", "MyInst_and_CI"),
    "books": ("book", "MyInstitution"),
    "journals": ("journal", "MyInstitution"),
    "multimedia": ("multimedia", "MyInstitution"),
    "articles": ("CentralIndex", "CentralIndex"),
}

DATE_SLASH_RE = re.compile(r"(?<!\d)(20\d{2}/\d{1,2}/\d{1,2})(?!\d)")
ANN_ID_RE = re.compile(r"/announcement/(\d+)\.html(?:\?|$|#)", re.IGNORECASE)


def _first_str(value: Any) -> str:
    if isinstance(value, list) and value:
        return str(value[0]).strip()
    if isinstance(value, str):
        return value.strip()
    return ""


def _str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _get_verified_library_response(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    accept: str = "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    transport: httpx.BaseTransport | None = None,
) -> httpx.Response:
    ensure_allowed_url(url, allowed_hosts=ALLOWED_LIBRARY_HOSTS, error_code="disallowed_library_host")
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
    with httpx.Client(**kwargs) as client:
        for hop in range(6):
            ensure_allowed_url(
                current, allowed_hosts=ALLOWED_LIBRARY_HOSTS, error_code="disallowed_library_host"
            )
            host = (urlparse(current).hostname or LIBRARY_HOST).lower()
            limiter = get_shared_rate_limiter(host, rpm=30)
            breaker = get_shared_circuit_breaker(host)
            try:
                resp = request_get_with_retry(
                    client,
                    current,
                    params=params if hop == 0 else None,
                    rate_limiter=limiter,
                    circuit_breaker=breaker,
                )
            except httpx.HTTPError as exc:
                raise AppError(
                    "library_fetch_failed",
                    f"無法連線至澳門城市大學圖書館服務：{type(exc).__name__}",
                ) from exc

            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                if not loc:
                    break
                current = urljoin(current, loc)
                continue
            if resp.status_code >= 400:
                raise AppError(
                    "library_fetch_failed",
                    f"圖書館服務回傳 HTTP {resp.status_code}",
                )
            return resp

    raise AppError("too_many_redirects", "圖書館服務重導向次數過多。")


def search_library_catalog(
    query: str,
    *,
    scope: str = "all",
    limit: int = 10,
    offset: int = 0,
    lang: str = "zh-tw",
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Search CityU Macau Library Primo VE catalog (no login required)."""
    cleaned_query = " ".join(re.sub(r"[,;]+", " ", query).split())
    if not cleaned_query:
        raise AppError("invalid_query", "搜尋關鍵字不可為空。")

    normalized_scope = (scope or "all").strip().lower()
    if normalized_scope not in PRIMO_SCOPE_MAP:
        raise AppError(
            "invalid_scope",
            f"不支援的館藏搜尋範圍：{scope}",
            details={"supported_scopes": sorted(PRIMO_SCOPE_MAP.keys())},
        )

    tab, primo_scope = PRIMO_SCOPE_MAP[normalized_scope]
    safe_limit = max(1, min(limit, 30))
    safe_offset = max(0, offset)

    resp = _get_verified_library_response(
        PRIMO_PNX_API_URL,
        params={
            "vid": PRIMO_VID,
            "tab": tab,
            "scope": primo_scope,
            "q": f"any,contains,{cleaned_query}",
            "limit": safe_limit,
            "offset": safe_offset,
            "lang": lang,
        },
        accept="application/json",
        transport=transport,
    )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise AppError("invalid_json", "圖書館檢索 API 回傳非 JSON 資料。") from exc

    docs = payload.get("docs") if isinstance(payload, dict) else None
    if not isinstance(docs, list):
        raise AppError("unexpected_upstream_schema", "圖書館檢索回傳缺少 docs 陣列。")

    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    try:
        total = int(info.get("total") or 0)
    except (TypeError, ValueError):
        total = 0
    total = max(0, total)

    items: list[dict[str, Any]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        pnx = doc.get("pnx") if isinstance(doc.get("pnx"), dict) else {}
        display = pnx.get("display") if isinstance(pnx.get("display"), dict) else {}
        control = pnx.get("control") if isinstance(pnx.get("control"), dict) else {}
        delivery = doc.get("delivery") if isinstance(doc.get("delivery"), dict) else {}

        record_id = _first_str(control.get("recordid")) or str(doc.get("@id") or "").strip()
        context = str(doc.get("context") or "L").strip() or "L"
        creators = _str_list(display.get("creator")) or _str_list(display.get("contributor"))
        desc = _first_str(display.get("description"))
        if len(desc) > 400:
            desc = desc[:397].rstrip() + "..."

        holdings: list[dict[str, Any]] = []
        raw_holdings = delivery.get("holding")
        if isinstance(raw_holdings, list):
            for h in raw_holdings:
                if not isinstance(h, dict):
                    continue
                holdings.append(
                    {
                        "library_code": str(h.get("libraryCode") or "").strip(),
                        "main_location": str(h.get("mainLocation") or "").strip(),
                        "sub_location": str(h.get("subLocation") or "").strip(),
                        "call_number": str(h.get("callNumber") or "").strip(),
                        "status": str(h.get("availabilityStatus") or "").strip(),
                    }
                )

        permalink = (
            f"https://{PRIMO_HOST}/discovery/fulldisplay?"
            f"docid={quote(record_id)}&context={quote(context)}&vid={quote(PRIMO_VID)}"
            if record_id
            else ""
        )

        items.append(
            {
                "record_id": record_id,
                "title": _first_str(display.get("title")),
                "creators": creators,
                "creation_date": _first_str(display.get("creationdate")),
                "publisher": _first_str(display.get("publisher")),
                "resource_type": _first_str(display.get("type")),
                "language": _str_list(display.get("language")),
                "identifiers": _str_list(display.get("identifier"))[:5],
                "description": desc,
                "availability": _str_list(delivery.get("availability")),
                "holdings": holdings,
                "permalink": permalink,
            }
        )

    return {
        "ok": True,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        "query": cleaned_query,
        "scope": normalized_scope,
        "total_results": total,
        "offset": safe_offset,
        "count": len(items),
        "items": items,
    }


def parse_library_hours_html(html: str) -> dict[str, Any]:
    """Parse library opening hours from `lib.cityu.edu.mo/services/openinghours1.html`."""
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one("div.enter-content") or soup.select_one("main") or soup.body
    if container is None:
        raise AppError("library_parse_error", "未能解析圖書館開放時間頁面結構。")

    lines: list[str] = []
    for node in container.find_all(["p", "li", "h3", "h4"]):
        txt = " ".join(node.get_text(" ", strip=True).split())
        if txt and (not lines or lines[-1] != txt):
            lines.append(txt)
    if not lines:
        raw_text = " ".join(container.get_text(" ", strip=True).split())
        if raw_text:
            lines = [raw_text]

    if not lines:
        raise AppError("library_parse_error", "圖書館開放時間頁面內容為空。")

    branches: list[dict[str, str]] = []
    current_branch: str | None = None
    current_parts: list[str] = []

    def _flush_branch() -> None:
        nonlocal current_branch, current_parts
        if current_branch and current_parts:
            branches.append({"location": current_branch, "schedule": " ".join(current_parts)})
        current_branch = None
        current_parts = []

    branch_keywords = ("圖書館", "校區", "服務中心", "共享空間")
    for line in lines:
        if line.startswith("*"):
            _flush_branch()
            continue

        is_time_prefixed = bool(re.match(r"^\d{1,2}:\d{2}", line))
        has_kw = any(marker in line for marker in branch_keywords)

        if line.endswith((":", "：")) and has_kw:
            _flush_branch()
            current_branch = line.rstrip(":： ").strip()
            continue

        if not is_time_prefixed and has_kw and ("：" in line or re.search(r"[^\d]:", line)):
            _flush_branch()
            sep = "：" if "：" in line else ":"
            name, hours = line.split(sep, 1)
            if name.strip() and hours.strip():
                branches.append({"location": name.strip(), "schedule": hours.strip()})
            continue

        if current_branch is not None and line != "開放時間":
            current_parts.append(line)

    _flush_branch()

    return {
        "branches": branches,
        "lines": lines,
    }


def get_library_hours(*, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Fetch public CityU Macau Library opening hours."""
    resp = _get_verified_library_response(LIBRARY_HOURS_URL, transport=transport)
    parsed = parse_library_hours_html(resp.text)
    return {
        "ok": True,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        **parsed,
    }


def parse_library_announcements_html(
    html: str,
    *,
    source_url: str = LIBRARY_ANNOUNCEMENTS_URL,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Parse announcement entries from `lib.cityu.edu.mo/announcement.html`."""
    soup = BeautifulSoup(html, "html.parser")
    items: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    safe_limit = max(1, min(limit, 50))

    for link in soup.find_all("a", href=True):
        href = str(link.get("href") or "").strip()
        abs_url = urljoin(source_url, href)
        parsed = urlparse(abs_url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != LIBRARY_HOST:
            continue
        m = ANN_ID_RE.search(parsed.path)
        if not m:
            continue
        ann_id = int(m.group(1))
        if ann_id in seen_ids:
            continue
        seen_ids.add(ann_id)

        title = " ".join(link.get_text(" ", strip=True).split())
        ctx_text = " ".join(link.parent.get_text(" ", strip=True).split()) if link.parent else ""
        date_match = DATE_SLASH_RE.search(ctx_text)
        items.append(
            {
                "announcement_id": ann_id,
                "date": date_match.group(1) if date_match else "",
                "title": title,
                "url": abs_url,
            }
        )
        if len(items) >= safe_limit:
            break

    return items


def list_library_announcements(
    *,
    limit: int = 10,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """List recent public CityU Macau Library notices."""
    resp = _get_verified_library_response(LIBRARY_ANNOUNCEMENTS_URL, transport=transport)
    items = parse_library_announcements_html(resp.text, source_url=str(resp.url), limit=limit)
    return {
        "ok": True,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        "count": len(items),
        "announcements": items,
    }


def parse_library_announcement_detail_html(html: str) -> dict[str, Any]:
    """Parse a single library announcement HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    title_el = soup.select_one("h4.list-page-title") or soup.select_one("h1, h2")
    title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
    if not title and soup.title:
        title = " ".join(soup.title.get_text(" ", strip=True).split())

    time_el = soup.select_one("span.time")
    pub_date = " ".join(time_el.get_text(" ", strip=True).split()) if time_el else ""

    content = soup.select_one("div.enter-content") or soup.select_one("main") or soup.body
    if content is None:
        raise AppError("library_parse_error", "未能解析圖書館公告正文結構。")

    body_text = "\n".join(
        line
        for line in (" ".join(s.split()) for s in content.stripped_strings)
        if line
    )
    tables: list[list[list[str]]] = []
    for tbl in content.find_all("table")[:5]:
        rows: list[list[str]] = []
        for tr in tbl.find_all("tr"):
            cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["th", "td"])]
            if any(cells):
                rows.append(cells)
        if rows:
            tables.append(rows)

    return {
        "title": title,
        "published_date": pub_date,
        "content_text": body_text,
        "tables": tables,
    }


def read_library_announcement(
    announcement_id: int,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch and read a specific public library announcement by numeric ID."""
    if announcement_id <= 0:
        raise AppError("invalid_announcement_id", "圖書館公告編號必須為正整數。")
    url = f"https://{LIBRARY_HOST}/announcement/{announcement_id}.html"
    resp = _get_verified_library_response(url, transport=transport)
    parsed = parse_library_announcement_detail_html(resp.text)
    return {
        "ok": True,
        "announcement_id": announcement_id,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        **parsed,
    }
