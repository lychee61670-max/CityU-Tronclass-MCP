"""Read official Registry guides and search a user-selected, re-indexed public PDF."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import unquote, urlparse
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup, Tag
from pypdf import PdfReader

from . import registry_public as registry
from .config import ALLOWED_REGISTRY_HOSTS, DEFAULT_TIMEZONE, REGISTRY_FORMS_URL, REGISTRY_HOST
from .errors import AppError
from .http_client import (
    ensure_allowed_url,
    get_shared_circuit_breaker,
    get_shared_rate_limiter,
    stream_download_verified,
)
from .privacy import strip_hidden_html

_ROOT = f"https://{REGISTRY_HOST}"
_PAGES = {
    "process": f"{_ROOT}/辦事流程/",
    "faq": f"{_ROOT}/常見問題-2/",
    "policies": f"{_ROOT}/制度與通告/",
    "forms": REGISTRY_FORMS_URL,
    "selection": f"{_ROOT}/選課安排/",
}
_SECTIONS = (*_PAGES, "selection_notices")
_DEPENDENCIES = {
    "forms": {"list_registry_forms"},
    "selection_notices": {"list_registry_notices", "get_registry_notice_detail"},
}
_MAX_PDF_SIZE = 12 * 1024 * 1024
_MAX_PAGE_TEXT = 8000


def _text(tag: Tag | None) -> str:
    if tag is None:
        return ""
    return " ".join(tag.get_text(" ", strip=True).split())


def _public_upload(url: str) -> bool:
    try:
        ensure_allowed_url(url, allowed_hosts=ALLOWED_REGISTRY_HOSTS)
        parsed = urlparse(url)
    except (AppError, ValueError):
        return False
    path = unquote(parsed.path)
    return (
        not (parsed.query or parsed.fragment or parsed.params)
        and path.startswith("/wp-content/uploads/")
        and not {"..", "."}.intersection(path.split("/"))
        and not re.search(r"[\\%?#;\x00-\x1f\x7f]", path)
        and Path(path).suffix.lower() in registry.DOC_EXTENSIONS
    )


def _attachments(section: str, documents: list[dict[str, str]]) -> list[dict[str, str]]:
    items = []
    for doc in documents:
        url = doc["url"]
        if not _public_upload(url):
            continue
        item = dict(doc)
        if doc["file_type"] == "pdf":
            digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
            item["attachment_id"] = f"{section}:{digest}"
        items.append(item)
    return items


def _faq(main: Tag, section: str, allow_forms: bool) -> list[dict[str, Any]]:
    questions = []
    for panel in main.select(".elementor-toggle-item"):
        title = _text(panel.select_one(".elementor-tab-title"))
        body = panel.select_one(".elementor-tab-content")
        if not title or not _text(body):
            raise AppError("registry_guide_schema", "教務處常見問題缺少標題或回答。")
        docs = (
            registry.parse_registry_forms_html(str(body), source_url=_PAGES[section]) if allow_forms else []
        )
        questions.append(
            {
                "kind": "faq",
                "title": title,
                "text": _text(body),
                "attachments": _attachments(section, docs),
            }
        )
    return questions


def _local_time(raw: str) -> str | None:
    if raw in {"", "-", "–", "—"}:
        return None
    try:
        when = datetime.strptime(raw.replace("：", ":"), "%d/%m/%Y %H:%M")
    except ValueError:
        return None
    return when.replace(tzinfo=ZoneInfo(DEFAULT_TIMEZONE)).isoformat(timespec="minutes")


def _term(heading: str) -> dict[str, str | None]:
    match = re.search(r"(20\d\d)\s*[/\-]\s*(20\d\d)\s*學年(?:度)?\s*第([一二三123])學期", heading)
    if not match or int(match[1]) + 1 != int(match[2]):
        return {"academic_year": None, "semester": None}
    return {"academic_year": match[1], "semester": match[3].translate(str.maketrans("一二三", "123"))}


def _selection(main: Tag, allow_forms: bool) -> list[dict[str, Any]]:
    """Keep round, rule and audience together. Do not infer a student's eligibility."""
    term = next(
        (_text(t) for t in main.select("h1, h2") if "學年" in _text(t) and "選科安排" in _text(t)), ""
    )
    term_fields = _term(term)
    items: list[dict[str, Any]] = []
    for table in main.select("table"):
        if table.find_parent(class_="elementor-toggle-item"):
            continue
        rows = [[_text(c) for c in tr.find_all(["th", "td"])] for tr in table.find_all("tr")]
        if len(rows) < 2 or rows[0][1:4] != ["開始時間", "結束時間", "規則"]:
            raise AppError("registry_guide_schema", "選科階段表頭已改變，請核對官網。")
        phase = _text(table.find_previous(["h1", "h2"]))
        for row in rows[1:]:
            if len(row) != 5 or len(rows[0]) != 5:
                raise AppError("registry_guide_schema", "選科階段欄位數量異常，請核對官網。")
            label, start, end, rule, note = row
            start_at, end_at = _local_time(start), _local_time(end)
            items.append(
                {
                    "kind": "selection_round",
                    "title": " ".join(filter(None, [phase, label])),
                    "text": " ".join(row),
                    "phase": phase,
                    "round": label,
                    "start_raw": start,
                    "end_raw": end,
                    "start_at": start_at,
                    "end_at": end_at,
                    "timezone": DEFAULT_TIMEZONE,
                    "rule": rule,
                    "context_label": rows[0][-1],
                    "context": note,
                    "needs_review": not start_at
                    or (not end_at and end not in {"", "-", "–", "—"})
                    or bool(end_at and start_at and end_at < start_at)
                    or not term_fields["academic_year"]
                    or not phase
                    or phase == term,
                }
            )
    if not items:
        raise AppError("registry_guide_schema", "未找到可核對的選科階段及規則表。")
    for block in main.select(".elementor-widget-text-editor"):
        text = _text(block)
        if block.find("table") or len(text) < 10:
            continue
        heading = block.find(["h1", "h2", "strong", "b"])
        items.append({"kind": "selection_note", "title": _text(heading)[:80] or text[:26], "text": text})
    items.extend(_faq(main, "selection", allow_forms))
    for item in items:
        item["term_heading"] = term or None
        item.update(term_fields)
    return items


def _page_entries(section: str, html: str, allow_forms: bool) -> list[dict[str, Any]]:
    main = BeautifulSoup(strip_hidden_html(html), "html.parser").find("main")
    if main is None:
        raise AppError("registry_guide_schema", "教務處未返回預期的正文結構。")
    if section == "faq":
        result = _faq(main, section, allow_forms)
    elif section == "selection":
        result = _selection(main, allow_forms)
    else:
        docs = registry.parse_registry_forms_html(str(main), source_url=_PAGES[section])
        result = [
            {"kind": "document", "title": d["title"], "attachments": [d]} for d in _attachments(section, docs)
        ]
        if not result:
            raise AppError("registry_guide_schema", "未找到可核對的教務處文件目錄。")
        if section == "process":
            for paragraph in main.select("p"):
                text = _text(paragraph)
                if re.match(r"^\d+\.", text):
                    result.append({"kind": "department", "title": "事務諮詢", "text": text})
        if section == "policies":
            # Preserve the title of off-site policies without accepting arbitrary destinations.
            known = {item["title"] for item in result}
            for box in main.select(".elementor-widget-icon-box"):
                title = _text(box)
                if title and title not in known:
                    result.append({"kind": "index_only", "title": title, "attachments": []})
    if not result:
        raise AppError("registry_guide_schema", "教務處頁面沒有可核對的指引條目。")
    return result


def _source(
    section: str, *, allow_forms: bool, transport: httpx.BaseTransport | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if section == "selection_notices":
        response = registry.list_registry_notices(keyword="選科指引", page_size=30, transport=transport)
        source_url = f"{registry.REGISTRY_API_BASE}/posts?categories=22&search=選科指引&per_page=30"
        entries = []
        for notice in response["notices"]:
            link = notice["link"]
            if not link or urlparse(link).query or urlparse(link).fragment:
                link = source_url
            entries.append(
                {
                    "kind": "selection_notice",
                    "post_id": notice["id"],
                    "title": notice["title"],
                    **_term(notice["title"]),
                    "published": notice["date"],
                    "modified": notice["modified"],
                    "source_url": link,
                    "attachments": _attachments(section, notice["attachments"]),
                }
            )
        info = {
            "source_url": source_url,
            "fetched_at": response["fetched_at"],
            "upstream_total": response["total"],
            "pagination_known": response.get("pagination_known", False),
            "truncated": not response.get("pagination_known")
            or response["total_pages"] > 1
            or response["count"] != response["total"],
        }
    else:
        url = _PAGES[section]
        result = registry._get_verified_registry(url, accept="text/html", transport=transport)
        if result.status_code != 200:
            raise AppError("registry_fetch_failed", f"教務處指引頁 HTTP {result.status_code}。")
        if len(result.content) > 4 * 1024 * 1024:
            raise AppError("registry_guide_too_large", "教務處指引頁超出解析上限。")
        if (
            unquote(result.url.path).rstrip("/") != unquote(urlparse(url).path).rstrip("/")
            or result.url.query
        ):
            raise AppError("registry_guide_schema", "教務處指引已轉向其他頁面，請核對來源。")
        entries = _page_entries(section, result.text, allow_forms)
        info = {
            "source_url": url,
            "fetched_at": datetime.now(UTC).isoformat(),
            "truncated": False,
            "needs_review": any(item.get("needs_review") for item in entries),
        }
    for item in entries:
        item["section"] = section
        item.setdefault("source_url", info["source_url"])
    info.update(section=section, status="read", count=len(entries))
    return info, entries


def _read_pdf(
    attachment: dict[str, str], *, start: int, count: int, transport: httpx.BaseTransport | None
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read bounded pages into memory from an attachment re-discovered in this call."""
    get_shared_rate_limiter(REGISTRY_HOST, rpm=30).wait()
    get_shared_circuit_breaker(REGISTRY_HOST).ensure_allowed()
    with TemporaryDirectory(prefix="cityu-registry-") as directory:
        try:
            path, _, final = stream_download_verified(
                attachment["url"],
                Path(directory) / "guide.pdf",
                allowed_hosts=ALLOWED_REGISTRY_HOSTS,
                max_bytes=_MAX_PDF_SIZE,
                max_hops=1,
                expect_pdf=True,
                timeout=25.0,
                transport=transport,
                host_error_code="disallowed_registry_host",
                fetch_error_code="registry_pdf_fetch_failed",
            )
        except AppError as exc:
            if exc.code == "not_authenticated":
                raise AppError(
                    "registry_pdf_fetch_failed", "公開教務處附件沒有返回 PDF，請查閱來源頁。"
                ) from exc
            raise
        if not _public_upload(final):
            raise AppError("registry_pdf_fetch_failed", "教務處附件已轉向非公開文件路徑。")
        try:
            reader = PdfReader(str(path))
            total = len(reader.pages)
            if start > total:
                raise AppError(
                    "registry_page_out_of_range", "起始頁超出附件頁數。", details={"total_pages": total}
                )
            pages = []
            stop = min(total, start + count - 1)
            for number in range(start, stop + 1):
                raw = (reader.pages[number - 1].extract_text() or "").strip()
                pages.append(
                    {
                        "kind": "pdf_page",
                        "page": number,
                        "text": raw[:_MAX_PAGE_TEXT],
                        "text_truncated": len(raw) > _MAX_PAGE_TEXT,
                        "sparse_text": len("".join(raw.split())) < 40,
                    }
                )
        except AppError:
            raise
        except Exception as exc:
            raise AppError("registry_pdf_parse_failed", "未能提取教務處 PDF 文字。") from exc
        info = {
            "attachment": attachment,
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "fetched_at": datetime.now(UTC).isoformat(),
            "total_pages": total,
            "scanned_pages": [p["page"] for p in pages],
            "next_page": stop + 1 if stop < total else None,
            "sparse_pages": [p["page"] for p in pages if p["sparse_text"]],
            "truncated_pages": [p["page"] for p in pages if p["text_truncated"]],
            "note": "只按指定頁範圍的文字搜尋。版面、表格、流程圖、簽署次序和時限請按 PDF 原頁核對。",
        }
        return info, pages


def _matches(item: dict[str, Any], key: str) -> bool:
    fields = [item.get("title", ""), item.get("text", ""), item.get("term_heading") or ""]
    fields.extend(doc["title"] for doc in item.get("attachments", []))
    return not key or any(key in registry.registry_search_key(value) for value in fields)


def search_registry_guides(
    *,
    keyword: str = "",
    section: str = "all",
    offset: int = 0,
    limit: int = 10,
    attachment_id: str = "",
    start_page: int = 1,
    max_pages: int = 6,
    disabled: frozenset[str] = frozenset(),
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Search Registry HTML and document titles, or one selected official PDF. No campus session."""
    if section not in ("all", *_SECTIONS) or len(keyword) > 200:
        raise AppError("invalid_registry_query", "請選擇有效的教務處分類及不超過 200 字的關鍵詞。")
    if offset < 0 or not 1 <= limit <= 30 or start_page < 1 or not 1 <= max_pages <= 12:
        raise AppError(
            "invalid_registry_query", "offset 不可為負，limit 1–30，起始頁至少 1，每次最多 12 頁。"
        )
    if attachment_id:
        prefix, _, digest = attachment_id.partition(":")
        if (
            prefix not in _SECTIONS
            or section not in {"all", prefix}
            or not re.fullmatch("[0-9a-f]{24}", digest)
        ):
            raise AppError("invalid_attachment_id", "請使用本工具同分類傳回的 PDF attachment_id。")
        section = prefix
    sections = _SECTIONS if section == "all" else (section,)
    sources: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    for selected in sections:
        if _DEPENDENCIES.get(selected, set()).intersection(disabled):
            if section != "all":
                raise AppError("tool_disabled", "相應教務處來源已停用。")
            sources.append({"section": selected, "status": "disabled"})
            continue
        try:
            source, items = _source(
                selected, allow_forms="list_registry_forms" not in disabled, transport=transport
            )
        except AppError as exc:
            if section != "all":
                raise
            sources.append({"section": selected, "status": "failed", "code": exc.code})
            continue
        sources.append(source)
        entries.extend(items)
    if not any(source["status"] == "read" for source in sources):
        raise AppError("registry_fetch_failed", "無法取得所選教務處指引。", details={"sources": sources})
    complete = all(
        s["status"] == "read" and not s["truncated"] and not s.get("needs_review") for s in sources
    )
    pdf = None
    if attachment_id:
        selected_doc = next(
            (
                (item, doc)
                for item in entries
                for doc in item.get("attachments", [])
                if doc.get("attachment_id") == attachment_id
            ),
            None,
        )
        if not selected_doc:
            raise AppError("registry_attachment_not_found", "附件已更改或無法核對，請重新查詢目錄。")
        parent, doc = selected_doc
        pdf, entries = _read_pdf(doc, start=start_page, count=max_pages, transport=transport)
        pdf["source_url"] = parent["source_url"]
        pdf["source_title"] = parent["title"]
        complete = complete and not (
            start_page > 1 or pdf["next_page"] or pdf["sparse_pages"] or pdf["truncated_pages"]
        )
    key = registry.registry_search_key(keyword)
    matches = [entry for entry in entries if _matches(entry, key)]
    page = matches[offset : offset + limit]
    has_more = offset + len(page) < len(matches)
    return {
        "ok": True,
        "section": section,
        "keyword": keyword.strip(),
        "search_scope": "pdf_pages" if pdf else "web_text_and_attachment_titles",
        "sources": sources,
        "complete": complete and not has_more and offset == 0,
        "offset": offset,
        "total_matches": len(matches),
        "count": len(page),
        "next_offset": offset + len(page) if has_more else None,
        "items": page,
        "pdf": pdf,
        "note": "僅供核對官網所列規則、受眾與版本。圖片、站外文件及未選取的 PDF 正文未搜尋；不判定個人資格或申請結果。",
    }
