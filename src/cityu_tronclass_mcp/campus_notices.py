"""Read public CityU notices. User queries and campus sessions stay local."""

from __future__ import annotations

import calendar
import hashlib
import re
from datetime import UTC, date, datetime
from typing import Any
from unicodedata import normalize
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from .config import DEFAULT_USER_AGENT, build_ssl_context
from .errors import AppError
from .http_client import ensure_allowed_url, get_shared_circuit_breaker, get_shared_rate_limiter
from .privacy import strip_hidden_html
from .search_text import search_key

_SAO = "https://sao.cityu.edu.mo"
_UNIVERSITY = "https://www.cityu.edu.mo"
_BUSINESS = "https://fob.cityu.edu.mo"
_SECTIONS = {
    "sao": ("學生事務處 · 最新公告", f"{_SAO}/list-18"),
    "sao_news": ("學生事務處 · 最新消息", f"{_SAO}/list-16"),
    "sao_events": ("學生事務處 · 最新活動", f"{_SAO}/list-14"),
    "sao_housing": ("學生事務處 · 關於住宿", f"{_SAO}/list-29"),
    "important": ("大學 · 重要公告", f"{_UNIVERSITY}/zh/category/news/important-announcement/"),
    "business": ("商學院 · 最新通知", f"{_BUSINESS}/notice"),
    "data_science": ("數據科學學院 · 通知公告", "https://fds.cityu.edu.mo/upcoming_events"),
}
_HOSTS = frozenset(urlsplit(url).netloc for _, url in _SECTIONS.values())
_ROSTER = re.compile(
    r"名[單单]|[獲获得][獎奖](?:者|人員|人员|結果|结果)|結果通知|结果通知|入[圍围]|分[發发][結结]果|公示|答[辯辩]通知"
    r"|學號|学号|student\s+(?:id|number)|(?<![A-Z0-9])[A-Z]\d[\dX*]{6,}(?![A-Z0-9])",
    re.IGNORECASE,
)
_EXAM_PDF = re.compile(r"https://fob\.cityu\.edu\.mo/uploads/ueditor/file/[0-9]{8}/[0-9]{8,24}\.pdf")
_ACTIVITY_LABEL = re.compile(r"^(?:\d{1,2}[.、 ]*)?([\u3400-\u9fff]{2,8}?)\s*[:：为為]\s*(.*)$")
_LABELS = {
    "活动时间",
    "活动日期",
    "活动地点",
    "活动对象",
    "活动形式",
    "参加对象",
    "报名截止",
    "报名截止时间",
    "报名截止日期",
    "报名时间",
    "报名日期",
    "报名期限",
    "截止日期",
    "截止申请日期",
    "报名费用",
    "时间",
    "日期",
    "地点",
    "领票时间",
    "领票地点",
    "语言",
    "费用",
}


def _fetch(url: str, transport: httpx.BaseTransport | None, *, pdf: bool = False) -> bytes:
    """Use at most two rate-limited GETs. Never retry a refusal or follow a redirect."""
    ensure_allowed_url(url, allowed_hosts=_HOSTS)
    host = urlsplit(url).netloc
    breaker = get_shared_circuit_breaker(host)
    limit = (3 if pdf else 1) * 1024**2
    headers = {
        "User-Agent": DEFAULT_USER_AGENT,
        "Accept": "application/pdf" if pdf else "text/html",
        "Accept-Encoding": "identity",
    }
    for attempt in range(2):
        breaker.ensure_allowed()
        get_shared_rate_limiter(host).wait()
        try:
            # Separate clients prevent even a public cookie being replayed.
            with (
                httpx.Client(
                    transport=transport,
                    verify=build_ssl_context(),
                    timeout=httpx.Timeout(15, connect=8),
                    trust_env=False,
                    follow_redirects=False,
                    headers=headers,
                ) as client,
                client.stream("GET", url) as response,
            ):
                breaker.record_status(response.status_code)
                if not attempt and response.status_code in {502, 503, 504}:
                    continue
                if response.status_code != 200:
                    raise AppError(
                        "notice_fetch_failed", f"公開公告讀取失敗（HTTP {response.status_code}）。"
                    )
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise AppError("notice_encoding_unknown", "無法安全讀取壓縮的公告，請瀏覽官網。")
                data = bytearray()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    if len(data) + len(chunk) > limit:
                        raise AppError("notice_too_large", "公告或附件過大，請瀏覽官網。")
                    data.extend(chunk)
                return bytes(data)
        except httpx.HTTPError as exc:
            if not attempt and isinstance(exc, (httpx.TimeoutException, httpx.ConnectError)):
                continue
            raise AppError("notice_fetch_failed", f"無法讀取公開公告（{type(exc).__name__}）。") from exc
    raise AppError("notice_fetch_failed", "無法讀取公開公告。")


def _read_page(url: str, transport: httpx.BaseTransport | None) -> BeautifulSoup:
    try:
        raw = _fetch(url, transport).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError("unexpected_upstream_schema", "公告頁面編碼無法識別。") from exc
    return BeautifulSoup(strip_hidden_html(raw), "html.parser")


def _text(node: Tag | None) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node else ""


def _plain(text: str) -> str:
    """Leave outbound links and individual contact details on the original page."""
    text = re.sub(r"(?i)(?:https?://|www\.)\S+|(?<![\w.+-])[\w.+-]+@[\w.-]+", "[見原文]", text)
    text = re.sub(
        r"(?i)(?:cookie|token|password|passcode|secret|authorization|密[碼码]|[驗验][證证][碼码]"
        r"|(?:[會会][議议]|meeting)\s*(?:ID|[號号]))\s*[:：=]\s*[^\n]*",
        "[已略]",
        text,
    )
    text = re.sub(r"(?i)(?<![A-Z0-9])[A-Z]\d[\dX*]{6,}(?![A-Z0-9])", "[已略]", text)
    return re.sub(
        r"(?<!\d)(?!20\d{2}-20\d{2}|20\d{6}\.pdf)(?:\+?853[- ]?)?[2368]\d{3}[- ]?\d{4}(?!\d)",
        "[見原文]",
        text,
        flags=re.I,
    )


def _signals(title: str) -> list[str]:
    """Describe explicit wording at publication, never infer current availability."""
    terms = {
        "preview": r"预告|即将",
        "registration_invitation": r"接受报名|活动报名|开始报名|接受申请|招募",
        "registration_closed": r"报名已截止|已截止报名|报名结束",
        "retrospective": r"圆满|顺利举行|顺利开展|回顾|落幕|收官|闭幕|结果通知",
        "housing": r"宿舍|住宿",
        "exam": r"考试|缓考|补考",
        "weather": r"暴雨|热带气旋|风球|台风|恶劣天气",
    }
    key = search_key(title)
    return [name for name, pattern in terms.items() if re.search(pattern, key)]


def _published(row: Tag) -> tuple[str | None, str]:
    node = row.select_one(".date, time.entry-date")
    if not node:
        return None, "unknown"
    try:
        if node.select_one(".month"):
            value = date(int(_text(node.select_one(".year"))), int(_text(node.select_one(".month"))), 1)
            return value.isoformat()[:7], "month"
        return date.fromisoformat(_text(node).replace("/", "-")).isoformat(), "day"
    except (ValueError, OverflowError):
        return None, "unknown"


def _notice_link(href: str, source: str) -> tuple[str, str] | None:
    """Only accept the exact listing's canonical same-site article path."""
    base = _SECTIONS[source][1]
    if source != "important":
        match = re.fullmatch(re.escape(base) + r"/([1-9][0-9]{0,9})", href)
        return (match[1], href) if match else None
    if not href.startswith(f"{_UNIVERSITY}/zh/"):
        return None
    decoded = unquote(href)
    if not re.fullmatch(re.escape(_UNIVERSITY) + r"/zh/[\w，。！：、（）【】《》·—…％～-]{1,180}/", decoded):
        return None
    # WordPress does not publish a numeric post ID in this archive.
    return hashlib.sha256(decoded.encode()).hexdigest()[:16], href


def _parse_index(
    soup: BeautifulSoup, source: str, page: int
) -> tuple[list[dict[str, Any]], int | None, bool, int]:
    important = source == "important"
    current = _text(soup.select_one(".pagination .current, .pagination .active"))
    caption = _text(soup.select_one(".pagination-count"))
    pages = re.search(r"共\s*([0-9]{1,6})\s*頁", caption)
    total_pages = int(pages[1]) if pages else None
    if total_pages is not None and page > total_pages and not current:
        return [], total_pages, True, 0
    if (current or page != 1 or soup.select_one(".pagination")) and current != str(page):
        raise AppError("notice_page_mismatch", "上游未確認所查頁碼，請重查公告首頁。")
    selector = ".news-item .title > a[href]" if important else "#content .list-layout .title a[href]"
    entries = soup.select(selector)
    notices = {}
    expected = re.search(r"顯示\s*([0-9]{1,6})\s*-\s*([0-9]{1,6})\s*個", caption)
    skipped = max(0, int(expected[2]) - int(expected[1]) + 1 - len(entries)) if expected else 0
    for anchor in entries:
        link = _notice_link(str(anchor["href"]), source)
        title = _text(anchor)
        if not link or not title or len(title) > 500:
            skipped += 1
            continue
        notice_id, url = link
        row = anchor.parent if important else anchor.parent.parent
        published, precision = _published(row)
        if notice_id in notices:
            raise AppError("unexpected_upstream_schema", "同一公告編號重複，請核實來源。")
        notices[notice_id] = {
            "id": notice_id,
            "title": _plain(title),
            "url": url,
            "published": published,
            "date_precision": precision,
            "title_signals": _signals(title),
        }
    if not notices:
        raise AppError("unexpected_upstream_schema", "未能辨認公告列表，無法確認是否有新公告。")
    return list(notices.values()), total_pages, False, skipped


def _attachments(article: Tag, url: str) -> list[dict[str, str]]:
    result: dict[str, str] = {}
    for node in article.select("a[href]"):
        href = str(node["href"])
        if not href.startswith(("/uploads/", "/wp-content/uploads/", "https://")):
            continue
        try:
            target = urljoin(url, href)
            ensure_allowed_url(target, allowed_hosts={urlsplit(url).netloc})
        except (AppError, ValueError):
            continue
        if not re.fullmatch(
            r"https://[\w.]+/(?:wp-content/)?uploads/(?:[\w-]+/)*[\w .()（）-]+\.(?:pdf|docx?|xlsx?)",
            unquote(target),
            flags=re.I,
        ) or ".." in unquote(target):
            continue
        label = _plain(_text(node))
        if label and not _ROSTER.search(label):
            result[target] = label[:200]
    return [{"title": title, "url": target} for target, title in result.items()]


def _activity_evidence(text: str) -> list[dict[str, str]]:
    """Extract explicit labels only. A publication date never supplies the event year."""
    lines = text.splitlines()
    evidence = []
    for i, line in enumerate(lines):
        match = _ACTIVITY_LABEL.fullmatch(line)
        if not match or search_key(match[1]) not in _LABELS:
            continue
        value = match[2] or (lines[i + 1] if i + 1 < len(lines) else "")
        if not value or len(value) > 180 or _ACTIVITY_LABEL.fullmatch(value):
            continue
        item = {"label": match[1], "text": value}
        written = re.match(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日(?:\s*\((?:星期|週|周)([一二三四五六日天])\))?",
            normalize("NFKC", value),
        )
        if written:
            try:
                day = date(int(written[1]), int(written[2]), int(written[3]))
            except ValueError:
                item["warning"] = "invalid_printed_date"
            else:
                if written[4] and written[4].replace("天", "日") != "一二三四五六日"[day.weekday()]:
                    item["warning"] = "date_weekday_mismatch"
                else:
                    item["date"] = day.isoformat()
        evidence.append(item)
        if len(evidence) == 12:
            break
    return evidence


def _read_detail(item: dict[str, Any], source: str, transport: httpx.BaseTransport | None) -> None:
    soup = _read_page(item["url"], transport)
    title = _text(soup.select_one(".entry-title-single, #content .page-title"))
    body = soup.select_one(".entry-content" if source == "important" else "#content article.enter-content")
    if not body or _plain(title) != item["title"]:
        raise AppError("notice_content_mismatch", "正文與列表不符或版面已變，請核實原公告。")
    withheld = bool(_ROSTER.search(title + "\n" + _text(body)))
    for br in body.select("br"):
        br.replace_with("\n")
    for block in body.select("p, li, tr, div, h1, h2, h3, h4"):
        block.insert_before("\n")
        block.insert_after("\n")
    lines = [" ".join(line.split()) for line in body.get_text(" ").splitlines()]
    text = "" if withheld else _plain("\n".join(line for line in lines if line))
    item.update(
        content_text=text[:8000],
        truncated=len(text) > 8000,
        content_withheld="possible_personal_data" if withheld else None,
        has_images=bool(body.select_one("img") or soup.select_one("#content .gallery-wall img")),
        activity_evidence=_activity_evidence(text[:8000]),
        attachments=[] if withheld else _attachments(body, item["url"]),
    )


def _exam_table(
    notice: dict[str, Any], programme: str, transport: httpx.BaseTransport | None
) -> dict[str, Any]:
    from .faculty_exams import parse_exam_table

    result: dict[str, Any] = {
        "programme": programme,
        "status": "unverified",
        "scope": "商學院附件班別，非個人考試表。通識、補緩考及後續改期請另查。",
    }
    matches = [
        att
        for att in notice["attachments"]
        if programme in att["title"].upper()
        and "期末考試" in att["title"]
        and _EXAM_PDF.fullmatch(att["url"])
    ]
    if len(matches) != 1:
        return {**result, "reason": "no_unique_exam_attachment"}
    # The heading, body and attachment name can disagree even on a live
    # faculty page. Report the conflict without resolving it by majority.
    stages = {
        int(digit.translate(str.maketrans("一二三四", "1234")))
        for digit in re.findall(r"第\s*([一二三四1-4])\s*段", notice["title"] + "\n" + notice["content_text"])
    }
    if len(stages) > 1:
        result["stage_conflict"] = sorted(stages)
        result["warning"] = "公告提及不同教學段，請向學院確認適用班別和考期。"
    result["source_url"] = matches[0]["url"]
    try:
        data = _fetch(result["source_url"], transport, pdf=True)
        result["fetched_at"] = datetime.now(UTC).isoformat()
        result["pdf_sha256"] = hashlib.sha256(data).hexdigest()
        result.update(parse_exam_table(data, programme, matches[0]["title"]))
    except AppError as exc:
        result["reason"] = exc.code
    return result


def _publication_window(first: str, last: str) -> tuple[date, date]:
    try:
        start = date.fromisoformat(first) if first else date.min
        end = date.fromisoformat(last) if last else date.max
        if (first and first != start.isoformat()) or (last and last != end.isoformat()) or end < start:
            raise ValueError
    except ValueError as exc:
        raise AppError("invalid_notice_date", "發文日期請用 YYYY-MM-DD，起日不能晚於結束日。") from exc
    return start, end


def _within_window(row: dict[str, Any], start: date, end: date) -> bool | None:
    """A month can establish inclusion only if the entire month fits."""
    if row["date_precision"] == "day":
        return start <= date.fromisoformat(row["published"]) <= end
    if row["date_precision"] == "month":
        first = date.fromisoformat(row["published"] + "-01")
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        if first > end or last < start:
            return False
        if start <= first and last <= end:
            return True
    return None


def search_campus_notices(
    *,
    source: str = "sao",
    keyword: str = "",
    page: int = 1,
    notice_id: str = "",
    exam_programme: str = "",
    interests: list[str] | None = None,
    category: str = "",
    published_from: str = "",
    published_until: str = "",
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Search one public title page, or verify one listed article before reading it."""
    if source not in _SECTIONS or type(page) is not int or not 1 <= page <= 100:
        raise AppError("invalid_notice_query", "請選擇支援的公告欄及第 1 至 100 頁。")
    if category and category not in {
        "preview",
        "registration_invitation",
        "registration_closed",
        "retrospective",
        "housing",
        "exam",
        "weather",
    }:
        raise AppError("invalid_notice_category", "請選擇支援的標題分類。")
    if interests is not None and (
        not isinstance(interests, list)
        or not 1 <= len(interests) <= 10
        or any(not isinstance(value, str) or not value.strip() or len(value) > 50 for value in interests)
    ):
        raise AppError("invalid_notice_interests", "請提供 1–10 個不含個人資料的字詞，每項最多 50 字。")
    start, end = _publication_window(published_from, published_until)
    if len(keyword) > 120 or (
        notice_id and any((keyword.strip(), interests, category, published_from, published_until))
    ):
        raise AppError("invalid_notice_query", "關鍵字最多 120 字。閱讀詳情時請僅提供來源、頁碼和公告 ID。")
    pattern = r"[a-f0-9]{16}" if source == "important" else r"[1-9][0-9]{0,9}"
    if not isinstance(notice_id, str) or (notice_id and not re.fullmatch(pattern, notice_id)):
        raise AppError("invalid_notice_id", "請使用該公告欄列表傳回的 ID。")
    if exam_programme and (source != "business" or not notice_id or exam_programme not in {"BBA", "MBA"}):
        raise AppError("invalid_exam_query", "只可在商學院公告詳情中指定 BBA 或 MBA。")
    label, url = _SECTIONS[source]
    if page > 1:
        url += f"page/{page}/" if source == "important" else f"?p={page}"
    soup = _read_page(url, transport)
    rows, total_pages, out_of_range, skipped = _parse_index(soup, source, page)
    query = search_key(keyword)
    # Local matching only. Never send a reader's degree, interests or dates to a school site.
    terms = {search_key(value) for value in interests or []}
    notices, uncertain = [], []
    for row in rows:
        title = search_key(row["title"])
        if query not in title or (terms and not any(word in title for word in terms)):
            continue
        if category and category not in row["title_signals"]:
            continue
        if published_from or published_until:
            inside = _within_window(row, start, end)
            if inside is None:
                uncertain.append(row)
                continue
            if not inside:
                continue
        notices.append(row)
    if notice_id:
        notices = [row for row in notices if row["id"] == notice_id]
        if not notices:
            raise AppError("notice_not_found", "本頁沒有此 ID，請在相同來源重新定位頁碼。")
        _read_detail(notices[0], source, transport)
    result = {
        "ok": True,
        "source": source,
        "section": label,
        "source_url": url,
        "fetched_at": datetime.now(UTC).isoformat(),
        "page": page,
        "total_pages": total_pages,
        "has_next_page": page < total_pages
        if total_pages is not None
        else bool(soup.select_one(".pagination a.next[href]")),
        "out_of_range": out_of_range,
        "scanned": len(rows),
        "skipped": skipped,
        "count": len(notices),
        "notices": notices,
        "scope": "只查本欄本頁標題。日期和標題訊號僅反映發文，活動場次、報名現況及名額請核實原文和海報。",
    }
    if published_from or published_until or category or terms:
        result["filter_scope"] = {
            "published_from": published_from or None,
            "published_until": published_until or None,
            "category": category or None,
            "interest_count": len(terms),
            "unverified_publication_dates": uncertain,
            "note": "只按標題用詞和發文日期篩選，日期精度不足的項目另列。請核實正文中的適用對象和報名期限。",
        }
    if source == "important":
        result["weather"] = {
            "policy_url": f"{_UNIVERSITY}/zh/有關熱帶氣旋及暴雨時之停課安排/",
            "observatory_url": "https://www.dsmg.gov.mo/zh-hant",
            "warning": "本欄包含歷史公告，未核對即時警告與停復課通知。勿據此取消課程或考試。",
        }
    if source.startswith("sao"):
        result["related_pages"] = {
            "forms": f"{_SAO}/page-26",
            "lockers": f"{_SAO}/page-39",
            "careers": "https://ungchoikunecc.cityu.edu.mo/",
            "scholarship_overview": f"{_UNIVERSITY}/zh/11nov2026-01/",
        }
        result["scholarship_note"] = "官網將體驗學習獎學金計劃標示為校園網入口。未查個人資格、崗位或名額。"
    if exam_programme:
        result["exam_schedule"] = _exam_table(notices[0], exam_programme, transport)
    return result
