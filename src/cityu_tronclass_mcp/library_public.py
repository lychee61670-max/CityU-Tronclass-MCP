"""Public CityU Macau Library Primo VE search, opening hours, and announcements."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, Comment, NavigableString, Tag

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
from .privacy import strip_hidden_html
from .search_text import search_key

PRIMO_PNX_API_URL = f"https://{PRIMO_HOST}/primaws/rest/pub/pnxs"
LIBRARY_SITE = f"https://{LIBRARY_HOST}"

# Links to the library's own pages only. The catalogs also link to third-party
# databases, login providers and commercial services. Do not follow those links.
RESOURCE_PATHS = {
    "databases": "/buy.html",
    "trials": "/rial.html",
    "open": "/open.html",
    "subject": "/services/subject-service-01.html",
    "plagiarism": "/services/plagiarism-check.html",
    "malahub": "/services/malahub.html",
    "delivery": "/services/document-delivery.html",
    "equipment": "/services/computer-borrowing.html",
    "lectures": "/activity/2.html",
}
DATABASE_SOURCES = frozenset({"databases", "trials", "open"})

PRIMO_SCOPE_MAP: dict[str, tuple[str, str]] = {
    "all": ("Everything", "MyInst_and_CI"),
    "books": ("book", "MyInstitution"),
    "journals": ("journal", "MyInstitution"),
    "multimedia": ("multimedia", "MyInstitution"),
    "articles": ("CentralIndex", "CentralIndex"),
}

DATE_SLASH_RE = re.compile(r"(?<!\d)(20\d{2}/\d{1,2}/\d{1,2})(?!\d)")
ANN_ID_RE = re.compile(r"/announcement/(\d+)\.html(?:\?|$|#)", re.IGNORECASE)
BRANCH_KEYWORDS = ("圖書館", "校區", "服務中心", "共享空間")
BRANCH_SCHEDULE_START_RE = re.compile(
    r"(?:\s+|(?<=[）\)]))(?=(?:星期|週|周|每日|平日|週末|周末|公眾假期|公众假期|假期|上午|下午|早上|晚上|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b|\d{1,2}\s*[:：]\s*\d{2}))"
)
BRANCH_TIME_COLON_RE = re.compile(r"\d\s*[:：]\s*\d")
BRANCH_WEEKDAY_COLON_PREFIX_RE = re.compile(
    r"(?:(?:星期|週|周)[一二三四五六日天]?"
    r"(?:\s*(?:至|到|及|、|-|–|—|~|～)\s*(?:星期|週|周)?[一二三四五六日天]?)?"
    r"|(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    r"Mon|Tue|Wed|Thu|Fri|Sat|Sun)|週末|周末)\s*$",
    re.IGNORECASE,
)
SCHEDULE_PREFIX_RE = re.compile(
    r"^(?:星期|週|周|每日|平日|週末|周末|公眾假期|公众假期|假期|上午|下午|早上|晚上|"
    r"Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b|\d{1,2}\s*[:：]\s*\d{2})"
)
HOURS_FOOTNOTE_RE = re.compile(
    r"^(?:[*＊※]|(?:註|注|備註|备注|以上|如有|說明|说明|所有)|(?i:note|footnote|remarks?)\b)"
)
HOURS_HEADER_LABELS = frozenset(
    {
        "館別",
        "館区",
        "館區",
        "場地",
        "地點",
        "位置",
        "服務點",
        "服務地點",
        "項目",
        "圖書館",
        "開放時間",
        "开放时间",
        "時間",
        "日期",
        "星期",
    }
)
HOURS_SCHEDULE_MARKER_RE = re.compile(
    r"(?:星期|週[一二三四五六日天]|周[一二三四五六日天]|每日|平日|週末|周末|公眾假期|公众假期|假期|"
    r"上午|下午|早上|晚上|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|"
    r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\b|"
    r"\d{1,2}\s*[:：]\s*\d{2})"
)
BRANCH_BLOCK_CHILD_TAGS = ("p", "h3", "h4", "li", "table")
PARENTHETICAL_TEXT_RE = re.compile(r"[（(][^）)]*[）)]")
HOURS_LI_DIRECT_TEXT_SKIP_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "dd",
        "details",
        "dialog",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h3",
        "h4",
        "header",
        "hgroup",
        "hr",
        "li",
        "main",
        "nav",
        "noscript",
        "ol",
        "p",
        "pre",
        "script",
        "style",
        "table",
        "tbody",
        "td",
        "template",
        "tfoot",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
HOURS_LI_WRAPPER_TAGS = frozenset({"div", "section", "h1", "h2", "h5", "h6"})


def _direct_li_text(node: Tag) -> str:
    """Keep wrapped headings, skipping hidden content and blocks parsed separately."""
    parts: list[str] = []

    def _collect(element: Tag) -> None:
        for child in element.children:
            if isinstance(child, Comment):
                continue
            if isinstance(child, NavigableString):
                parts.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            tag_name = (child.name or "").lower()
            if tag_name == "br":
                parts.append(" ")
                continue
            if tag_name in HOURS_LI_DIRECT_TEXT_SKIP_TAGS:
                continue
            if tag_name in HOURS_LI_WRAPPER_TAGS:
                parts.append(" ")
                _collect(child)
                parts.append(" ")
                continue
            _collect(child)

    _collect(node)
    return " ".join("".join(parts).split())


def _has_schedule_content(text: str) -> bool:
    return bool(SCHEDULE_PREFIX_RE.match(text) or HOURS_SCHEDULE_MARKER_RE.search(text))


def _branch_core_text(text: str) -> str:
    """Return branch text with parenthetical annotations and label separators removed."""
    return PARENTHETICAL_TEXT_RE.sub("", text).strip(" \t\r\n:：-—–·")


def _is_branch_name(name: str) -> bool:
    stripped = name.strip(" \t\r\n:：-—–")
    if not stripped:
        return False
    if not any(marker in stripped for marker in BRANCH_KEYWORDS):
        return False
    core = _branch_core_text(stripped)
    return bool(core) and not _has_schedule_content(core)


def _find_branch_colon(line: str) -> int:
    """Locate a branch delimiter colon while ignoring clock and weekday colons."""
    time_colon_positions = {
        pos
        for match in BRANCH_TIME_COLON_RE.finditer(line)
        for pos in range(match.start(), match.end())
        if line[pos] in ":："
    }
    for match in re.finditer(r"[:：]", line):
        idx = match.start()
        if idx in time_colon_positions:
            continue
        if BRANCH_WEEKDAY_COLON_PREFIX_RE.search(line[:idx]):
            continue
        return idx
    return -1


def _split_branch_heading(line: str) -> tuple[str, str] | None:
    """Split a branch heading into location and optional schedule."""
    colon_index = _find_branch_colon(line)
    if colon_index >= 0:
        name = line[:colon_index].strip()
        hours = line[colon_index + 1 :].strip()
        if _is_branch_name(name):
            return name, hours

    start_match = BRANCH_SCHEDULE_START_RE.search(line)
    if start_match:
        name = line[: start_match.start()].strip()
        hours = line[start_match.end() :].strip()
        if _is_branch_name(name):
            return name, hours

    if not _has_schedule_content(_branch_core_text(line)):
        name = line.strip()
        if _is_branch_name(name):
            return name, ""
    return None


def _clean_str(value: Any) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set, bool)):
        return ""
    return str(value).strip()


def _first_str(value: Any) -> str:
    if isinstance(value, list):
        for item in value:
            text = _clean_str(item)
            if text:
                return text
        return ""
    return _clean_str(value)


def _str_list(value: Any) -> list[str]:
    if isinstance(value, list):
        values: list[str] = []
        for item in value:
            text = _clean_str(item)
            if text:
                values.append(text)
        return values
    text = _clean_str(value)
    return [text] if text else []


def _resolve_library_redirect(current: str, location: str) -> str:
    try:
        next_url = urljoin(current, location)
        parsed = urlparse(next_url)
        _ = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise AppError("invalid_redirect", "圖書館服務重導向位址格式無效。") from exc
    return next_url


def _get_verified_library_response(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    accept: str = "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    transport: httpx.BaseTransport | None = None,
    supplemental: bool = False,
) -> httpx.Response:
    ensure_allowed_url(url, allowed_hosts=ALLOWED_LIBRARY_HOSTS, error_code="disallowed_library_host")
    kwargs: dict[str, Any] = {
        "headers": {"User-Agent": DEFAULT_USER_AGENT, "Accept": accept},
        # A dated-hours query can read several supporting notices. Do not
        # multiply the direct tool's timeout and retry budget by the page count.
        "timeout": 5.0 if supplemental else 20.0,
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
            try:
                host = (urlparse(current).hostname or LIBRARY_HOST).lower()
            except ValueError as exc:
                raise AppError("invalid_redirect", "圖書館服務重導向位址格式無效。") from exc
            limiter = get_shared_rate_limiter(host, rpm=30)
            breaker = get_shared_circuit_breaker(host)
            try:
                resp = request_get_with_retry(
                    client,
                    current,
                    params=params if hop == 0 else None,
                    rate_limiter=limiter,
                    circuit_breaker=breaker,
                    max_retries=0 if supplemental else 2,
                )
            except httpx.HTTPError as exc:
                if (
                    isinstance(exc, httpx.RemoteProtocolError)
                    and "location header" in str(exc).lower()
                ):
                    raise AppError(
                        "invalid_redirect",
                        "圖書館服務重導向位址格式無效。",
                    ) from exc
                raise AppError(
                    "library_fetch_failed",
                    f"無法連線至澳門城市大學圖書館服務：{type(exc).__name__}",
                ) from exc

            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                loc = loc.strip() if isinstance(loc, str) else ""
                if not loc:
                    raise AppError(
                        "missing_location",
                        f"圖書館服務重導向回應缺少 Location（HTTP {resp.status_code}）。",
                    )
                current = _resolve_library_redirect(current, loc)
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

    result = {
        "ok": True,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        "query": cleaned_query,
        "scope": normalized_scope,
        "total_results": total,
        "offset": safe_offset,
        "limit": safe_limit,
        "count": len(items),
        "items": items,
    }
    if not docs and not total and not safe_offset:
        result["alternative_sources"] = [
            {"title": "澳門文獻港（館際互借）", "url": LIBRARY_SITE + RESOURCE_PATHS["malahub"]},
            {"title": "文獻傳遞", "url": LIBRARY_SITE + RESOURCE_PATHS["delivery"]},
        ]
    return result


def parse_library_hours_html(html: str) -> dict[str, Any]:
    """Parse library opening hours from `lib.cityu.edu.mo/services/openinghours1.html`."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    container = soup.select_one("div.enter-content") or soup.select_one("main") or soup.body
    if container is None:
        raise AppError("library_parse_error", "未能解析圖書館開放時間頁面結構。")

    lines: list[str] = []
    line_sources: list[str] = []

    def _append_line(txt: str, source: str) -> None:
        if txt and (not lines or lines[-1] != txt):
            lines.append(txt)
            line_sources.append(source)

    for node in container.find_all(["p", "li", "h3", "h4", "tr"]):
        if node.name != "tr" and node.find_parent("table") is not None:
            continue
        if node.name == "li" and node.find(list(BRANCH_BLOCK_CHILD_TAGS)) is not None:
            direct_text = _direct_li_text(node)
            if direct_text:
                _append_line(direct_text, "text")
            continue
        if node.name == "tr":
            cells = node.find_all(["th", "td"], recursive=False)
            cell_texts = [" ".join(cell.get_text(" ", strip=True).split()) for cell in cells]
            cell_texts = [text for text in cell_texts if text]
            if not cell_texts or all(text in HOURS_HEADER_LABELS for text in cell_texts):
                continue
            if len(cell_texts) == 1:
                line = cell_texts[0]
                if any(marker in line for marker in BRANCH_KEYWORDS):
                    if any(ch in line for ch in ":：") or BRANCH_SCHEDULE_START_RE.search(line):
                        _append_line(line.rstrip(), "table")
                    else:
                        _append_line(f"{line.rstrip(':： ')}：", "table")
                else:
                    _append_line(line, "table")
                continue
            first, rest = cell_texts[0], " ".join(cell_texts[1:])
            if rest in {"開放時間", "开放时间"}:
                continue
            if any(marker in first for marker in BRANCH_KEYWORDS):
                _append_line(f"{first.rstrip(':： ')}：{rest}", "table")
            else:
                _append_line(f"{first} {rest}", "table")
            continue
        txt = " ".join(node.get_text(" ", strip=True).split())
        _append_line(txt, "text")
    if not lines:
        raw_text = " ".join(container.get_text(" ", strip=True).split())
        if raw_text:
            lines = [raw_text]
            line_sources = ["text"]

    if not lines:
        raise AppError("library_parse_error", "圖書館開放時間頁面內容為空。")

    branches: list[dict[str, str]] = []
    current_branch: str | None = None
    current_parts: list[str] = []
    current_from_table = False

    def _flush_branch() -> None:
        nonlocal current_branch, current_parts, current_from_table
        if current_branch and current_parts:
            branches.append({"location": current_branch, "schedule": " ".join(current_parts)})
        current_branch = None
        current_parts = []
        current_from_table = False

    for line, source in zip(lines, line_sources, strict=True):
        if source == "text" and current_branch is not None and current_from_table:
            _flush_branch()

        if HOURS_FOOTNOTE_RE.match(line):
            _flush_branch()
            continue

        is_schedule_prefixed = bool(SCHEDULE_PREFIX_RE.match(line))
        matched_branch = False

        if not is_schedule_prefixed and any(marker in line for marker in BRANCH_KEYWORDS):
            split = _split_branch_heading(line)
            if split is not None:
                name, hours = split
                _flush_branch()
                current_branch = name
                current_from_table = source == "table"
                if hours:
                    current_parts.append(hours)
                matched_branch = True

        if matched_branch:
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
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    items: list[dict[str, Any]] = []
    by_id: dict[int, dict[str, Any]] = {}
    safe_limit = max(1, min(limit, 50))

    for link in soup.find_all("a", href=True):
        href = str(link.get("href") or "").strip()
        try:
            abs_url = urljoin(source_url, href)
            ensure_allowed_url(abs_url, allowed_hosts=(LIBRARY_HOST,))
            parsed = urlparse(abs_url)
        except (ValueError, AppError):
            continue
        m = ANN_ID_RE.search(parsed.path)
        if not m:
            continue
        ann_id = int(m.group(1))

        title = " ".join(link.get_text(" ", strip=True).split())
        ctx_text = " ".join(link.parent.get_text(" ", strip=True).split()) if link.parent else ""
        date_match = DATE_SLASH_RE.search(ctx_text)
        date_value = date_match.group(1) if date_match else ""

        existing = by_id.get(ann_id)
        if existing is not None:
            if title and not existing["title"]:
                existing["title"] = title
            if not existing["date"] and date_value:
                existing["date"] = date_value
            continue

        item = {
            "announcement_id": ann_id,
            "date": date_value,
            "title": title,
            "url": abs_url,
        }
        by_id[ann_id] = item
        items.append(item)

    return items[:safe_limit]


def list_library_announcements(
    *,
    limit: int = 10,
    transport: httpx.BaseTransport | None = None,
    supplemental: bool = False,
) -> dict[str, Any]:
    """List recent public CityU Macau Library notices."""
    resp = _get_verified_library_response(
        LIBRARY_ANNOUNCEMENTS_URL, transport=transport, supplemental=supplemental
    )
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
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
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
    supplemental: bool = False,
) -> dict[str, Any]:
    """Fetch and read a specific public library announcement by numeric ID."""
    if announcement_id <= 0:
        raise AppError("invalid_announcement_id", "圖書館公告編號必須為正整數。")
    url = f"https://{LIBRARY_HOST}/announcement/{announcement_id}.html"
    resp = _get_verified_library_response(url, transport=transport, supplemental=supplemental)
    parsed = parse_library_announcement_detail_html(resp.text)
    return {
        "ok": True,
        "announcement_id": announcement_id,
        "source_url": str(resp.url),
        "fetched_at": datetime.now(UTC).isoformat(),
        **parsed,
    }


def _resource_text(node: Tag | None) -> str:
    """Keep the visible label, without embedded URLs, email addresses or link targets."""
    if node is None:
        return ""
    text = " ".join(node.get_text(" ", strip=True).split())
    return re.sub(r"(?i)(?:https?://\S+|[\w.+-]{1,100}@[\w.-]+)", "〔見原頁〕", text)


def _database_entries(soup: BeautifulSoup) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for heading in soup.select("table tr .data-title"):
        row = heading.find_parent("tr")
        title = _resource_text(heading)
        if not row or not title:
            continue
        entry = {
            "title": title[:300],
            "description": _resource_text(row.select_one(".data-detail"))[:600],
        }
        for note in row.find_all("td", recursive=False):
            text = _resource_text(note)
            if text.startswith("試用日期"):
                entry["trial_period_text"] = text[:160]
        items.append(entry)
    return items


def _lecture_dates(text: str) -> set[date]:
    dates = set()
    for parts in re.findall(r"(20\d{2})[年/](\d{1,2})[月/](\d{1,2})", text):
        try:
            dates.add(date(*map(int, parts)))
        except ValueError:
            continue
    return dates


def _lecture_entries(soup: BeautifulSoup) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for box in soup.select(".box"):
        heading = box.select_one(".title a")
        title = _resource_text(heading)
        if heading is None or not title:
            continue
        listed = _resource_text(box.select_one(".date"))
        # The printed date and the time in the body can disagree. Preserve both,
        # with no inferred registration status or automatic calendar event.
        when = _resource_text(box.select_one(".details")).split("主講", 1)[0]
        listed_dates, detail_dates = _lecture_dates(listed), _lecture_dates(when)
        entry = {
            "title": title[:300],
            "listed_date_text": listed[:100],
            "details_text": when[:240],
            "date_conflict": listed_dates.isdisjoint(detail_dates) if listed_dates and detail_dates else None,
        }
        # Rebuild only the documented public path, never an arbitrary URL or query.
        href = str(heading.get("href") or "")
        path = re.fullmatch(rf"(?:{re.escape(LIBRARY_SITE)})?(/activity/view/[0-9]{{1,10}}\.html)", href)
        if path:
            entry["url"] = LIBRARY_SITE + path[1]
        items.append(entry)
    return items


def _service_entries(soup: BeautifulSoup, keyword: str) -> list[dict[str, Any]]:
    body = soup.select_one("div.enter-content")
    if body is None:
        raise AppError("library_parse_error", "未能辨識圖書館服務頁正文。")
    title = _resource_text(soup.select_one("h4.list-page-title, h1, h2")) or _resource_text(body.select_one("p"))
    lines = []
    # Some service guides include staff contact tables and login instructions.
    # Keep only the service information and explicitly labelled subject navigation.
    for node in body.select("p, li"):
        if node.find_parent("table") or node.find(["p", "li"]):
            continue
        text = _resource_text(node)
        if text == "學科導航":
            topics = node.find_next_sibling("table")
            if topics:
                text += " " + _resource_text(topics)
        if text and not re.search(r"密碼|帳號|身份證號|身分證號|學科聯繫人|password", text, re.I):
            lines.append(text)
    if not title or not lines:
        raise AppError("library_parse_error", "圖書館服務頁未提供可讀指引。")
    needle = search_key(keyword)
    matches = [line for line in lines if needle in search_key(line)]
    if needle in search_key(title):
        matches = lines
    if not matches:
        return []
    text = "\n".join(matches)
    return [{"title": title[:300], "description": text[:2400], "truncated": len(text) > 2400}]


def search_library_resources(
    *,
    source: str = "databases",
    keyword: str = "",
    page: int = 1,
    limit: int = 20,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Read one page of a public resource catalog or service guide; never log in."""
    if source not in RESOURCE_PATHS:
        raise AppError("invalid_source", "未知的圖書館資源類別。", details={"sources": sorted(RESOURCE_PATHS)})
    keyword = " ".join(keyword.split())
    if len(keyword) > 120:
        raise AppError("invalid_query", "關鍵字不可超過 120 字。")
    if not 1 <= page <= 100 or not 1 <= limit <= 30:
        raise AppError("invalid_pagination", "頁碼須為 1–100，筆數須為 1–30。")
    catalog = source in DATABASE_SOURCES
    service = not catalog and source != "lectures"
    if service and page != 1:
        raise AppError("invalid_pagination", "此服務指引只有單頁。")
    params: dict[str, Any] = {}
    if catalog and keyword:
        params["keywords"] = keyword
    if page > 1:
        params["p"] = page
    url = LIBRARY_SITE + RESOURCE_PATHS[source]
    resp = _get_verified_library_response(url, params=params, transport=transport)
    if resp.url.host != LIBRARY_HOST or resp.url.path != RESOURCE_PATHS[source]:
        raise AppError("library_page_mismatch", "圖書館資源頁已重導向其他頁面，請核實原頁。")
    soup = BeautifulSoup(strip_hidden_html(resp.text), "html.parser")
    if service:
        rows = _service_entries(soup, keyword)
    else:
        rows = _database_entries(soup) if catalog else _lecture_entries(soup)
        if not rows and "暫時沒有添加資料" not in _resource_text(soup.select_one(".m_notice")):
            raise AppError("library_parse_error", "未能辨識圖書館資源清單或空結果提示。")

    pagination = soup.select_one(".pagination")
    active_page = _resource_text(pagination.select_one(".active")) if pagination else ""
    if (active_page and active_page != str(page)) or (page > 1 and rows and not active_page):
        raise AppError("library_page_mismatch", "無法確認圖書館回傳所要求的頁碼。")
    next_link = pagination.select_one("a.next") if pagination else None
    has_next = bool(next_link and next_link.get("href") not in {None, "", "#"})
    if source == "lectures" and keyword:
        needle = search_key(keyword)
        rows = [row for row in rows if needle in search_key(row["title"])]
    return {
        "ok": True,
        "source": source,
        "source_url": url,
        "fetched_at": datetime.now(UTC).isoformat(),
        "keyword": keyword,
        "search_scope": "library_catalog_page" if catalog else "local_page",
        "page": page,
        "next_page": page + 1 if has_next else None,
        "limit": limit,
        "truncated": len(rows) > limit,
        "count": min(limit, len(rows)),
        "items": rows[:limit],
        "notice": (
            "只列指定頁面的公開資料，使用權限、試用期限、校外登入及活動日期請在圖書館原頁核實。"
            "指引已省略聯絡與帳號資料。"
        ),
    }
