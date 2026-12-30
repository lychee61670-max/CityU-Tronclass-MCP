"""URP thesis query form checks, local metadata search and citation drafts."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag

from .errors import AppError
from .search_text import search_key
from .urp_academic import THESIS_BASE_URL

_THESIS_PATH = urlparse(THESIS_BASE_URL).path
_SEARCH_SWITCHES = (
    "IsElectronicFullText",
    "IsTopicTitle",
    "IsStudent",
    "IsAdvisor",
    "IsKeyword",
    "IsAbstract",
)

_SEARCH_FIELDS = ("title", "author", "advisor", "degree")
_YEAR = re.compile(r"[1-9][0-9]{3}")
_TEX_ESCAPES = str.maketrans(
    {
        "\\": r"\textbackslash{}",
        "{": r"\textbraceleft{}",
        "}": r"\textbraceright{}",
        "^": r"\textasciicircum{}",
        "~": r"\textasciitilde{}",
        **{symbol: "\\" + symbol for symbol in "#$%&_"},
    }
)


def _form_changed() -> AppError:
    return AppError(
        "thesis_search_form_changed",
        "無法確認 URP 論文庫簡易查詢表單，未傳送關鍵字。",
        hint="請核對校方頁面，或指定 faculty 或 subject 搭配 local_keyword 篩選分類列表。",
        details={"scope": "urp_keyword_search", "submitted": False},
    )


def _hidden(element: Tag) -> bool:
    for node in (element, *element.parents):
        style = "".join(str(node.get("style", "")).lower().split())
        if (
            node.name in {"template", "noscript"}
            or node.has_attr("hidden")
            or node.has_attr("disabled")
            or str(node.get("aria-disabled", "")).lower() == "true"
            or str(node.get("aria-hidden", "")).lower() == "true"
            or "display:none" in style
            or "visibility:hidden" in style
        ):
            return True
    return False


def require_keyword_panel(index_html: str, index_url: str) -> None:
    """Only accept the fixed, visible EasySearch partial from the thesis index."""
    soup = BeautifulSoup(index_html, "html.parser")
    panels = soup.select("#panel-thesbase")
    if (
        index_url.partition("?")[0] != THESIS_BASE_URL
        or len(panels) != 1
        or panels[0].get("data-request-url") != f"{_THESIS_PATH}/EasySearch"
        or _hidden(panels[0])
        or soup.select_one("base[href]")
    ):
        raise _form_changed()


def simple_search_defaults(html: str, query: str) -> dict[str, str]:
    """Validate URP's rendered controls and reproduce its untouched simple-search defaults.

    The page's submit handler sets IsAnything to true when no boxes are
    checked. Each unchecked checkbox contributes only its hidden false field.
    Never relay action URLs, unknown fields or field values from upstream.
    """
    soup = BeautifulSoup(html, "html.parser")
    forms = soup.find_all("form")
    if len(forms) != 1 or soup.select_one("base[href], [form]"):
        raise _form_changed()
    form = forms[0]
    if (
        form.get("action") != f"{_THESIS_PATH}/SearchResult"
        or str(form.get("method", "")).lower() != "post"
        or str(form.get("enctype", "application/x-www-form-urlencoded")).lower()
        != "application/x-www-form-urlencoded"
        or _hidden(form)
        or any(form.has_attr(key) for key in ("target", "onsubmit", "data-ajax", "accept-charset"))
        or form.select_one(
            "[formaction], [formmethod], [formenctype], [formtarget], [disabled], [hidden], "
            "[checked], [onclick], [readonly], [maxlength], [minlength], [pattern], "
            "[data-val-length-max], [data-val-length-min], [data-val-regex-pattern], "
            "textarea, select, template, noscript"
        )
    ):
        raise _form_changed()
    buttons = form.find_all("button")
    if (
        len(buttons) != 1
        or buttons[0].get("id") != "btnSearch"
        or buttons[0].get("type") != "submit"
        or buttons[0].has_attr("name")
        or _hidden(buttons[0])
        or any(_hidden(field) for field in form.select('input[type="text"]'))
    ):
        raise _form_changed()
    controls = Counter(
        (node.get("name"), node.get("type"), node.get("value", "")) for node in form.find_all("input")
    )
    expected = Counter([("SearchKey", "text", ""), ("IsAnything", "hidden", "")])
    for name in _SEARCH_SWITCHES:
        expected.update([(name, "checkbox", "true"), (name, "hidden", "false")])
    if controls != expected:
        raise _form_changed()
    return {"SearchKey": query, "IsAnything": "true", **dict.fromkeys(_SEARCH_SWITCHES, "false")}


def validate_options(*, citation_format: str, local_keyword: str = "", year: int | None = None) -> None:
    """Validate even for direct clients, before making a campus request."""
    if citation_format not in ("none", "bibtex", "ris"):
        raise AppError("invalid_query", "citation_format 僅支援 none、bibtex 或 ris。")
    if not isinstance(local_keyword, str) or len(local_keyword) > 120:
        raise AppError("invalid_query", "local_keyword 須為不超過 120 字的文字。")
    if year is not None and (not isinstance(year, int) or not 1000 <= year <= 9999):
        raise AppError("invalid_query", "year 須為四位數年份。")


def _line(value: Any) -> str:
    """Keep RIS fields on one line and discard control characters."""
    text = " ".join(str(value or "").split())
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cf", "Cs")).strip()
    return "" if text.casefold() in {"-", "--", "—", "n/a", "null", "無", "无"} else text


def _citation(row: dict[str, Any], *, citation_format: str, year_field: str) -> tuple[str, list[str]]:
    identifier = row.get("thesis_id")
    title = _line(row.get("title")) or _line(row.get("title_cn")) or _line(row.get("title_en"))
    author = _line(row.get("author"))
    degree = _line(row.get("degree"))
    year = _line(row.get(year_field))
    missing = []
    if type(identifier) is not int or identifier < 1:
        missing.append("thesis_id")
    if not title:
        missing.append("title")
    if not author:
        missing.append("author")
    if not _YEAR.fullmatch(year):
        missing.append(year_field)
    if missing:
        return "", missing
    if citation_format == "ris":
        lines = ["TY  - THES", f"TI  - {title}", f"AU  - {author}", f"PY  - {year}"]
        if degree:
            lines.append(f"M3  - {degree}")
        lines.extend([f"AN  - {identifier}", "DB  - CityU Macau URP", "ER  - "])
        return "\r\n".join(lines) + "\r\n", []

    # URP does not identify an awarding institution. Both specialized BibTeX
    # thesis entry types require school, so keep these as metadata-only drafts.
    note = f"Thesis ({degree})" if degree else "Thesis"
    return (
        f"@misc{{CityUThesis{identifier},\n"
        f"  title = {{{{{title.translate(_TEX_ESCAPES)}}}}},\n"
        f"  author = {{{{{author.translate(_TEX_ESCAPES)}}}}},\n"
        f"  year = {{{year}}},\n"
        f"  note = {{{note.translate(_TEX_ESCAPES)}, CityU Macau URP {identifier}}}\n"
        "}\n",
        [],
    )


def citations(
    rows: list[dict[str, Any]], *, citation_format: str, year_field: str, conflicts: set[int] | None = None
) -> dict[str, Any]:
    """Render only the requested output slice. Never resolve full text or temporary URLs."""
    entries = []
    skipped = []
    for index, row in enumerate(rows):
        if conflicts and row.get("thesis_id") in conflicts:
            skipped.append({"index": index, "reason": "conflicting_metadata"})
            continue
        text, missing = _citation(row, citation_format=citation_format, year_field=year_field)
        if missing:
            skipped.append({"index": index, "reason": "missing_or_invalid_fields", "fields": missing})
        else:
            entries.append(text)
    return {
        "format": citation_format,
        "count": len(entries),
        "text": ("\n" if citation_format == "bibtex" else "").join(entries),
        "skipped": skipped,
        "year_source": year_field,
        "notice": (
            "僅為可見書目資料的引用草稿。請核對授予學校、作者拼寫與出版年。"
            "列表年度以校方列表為準，詳情只採用論文出版年。未提供永久連結。"
        ),
    }


def refine_theses(
    rows: list[dict[str, Any]],
    *,
    local_keyword: str,
    year: int | None,
    citation_format: str,
    limit: int,
    offset: int,
    category_count: int | None = None,
) -> dict[str, Any]:
    """Search one fetched HTML table, before pagination. Never fetch other categories."""
    if not (local_keyword.strip() or year is not None or citation_format != "none"):
        page = rows[offset : offset + limit]
        return {"total_results": len(rows), "offset": offset, "count": len(page), "results": page}

    needle = search_key(local_keyword)
    selected = []
    seen: dict[int, set[tuple[str, ...]]] = {}
    conflicts: set[int] = set()
    duplicates = invalid_years = 0
    for row in rows:
        identifier = row.get("thesis_id")
        if type(identifier) is int and identifier > 0:
            versions = seen.setdefault(identifier, set())
            # Compare the displayed fields verbatim. Normalization is useful
            # for searching, but must not silently merge conflicting records.
            version = tuple(row.get(field, "") for field in (*_SEARCH_FIELDS, "year", "fulltext_status"))
            if version in versions:
                duplicates += 1
                continue
            if versions:
                conflicts.add(identifier)
            versions.add(version)
        raw_year = _line(row.get("year"))
        if not _YEAR.fullmatch(raw_year):
            invalid_years += 1
        if year is not None and str(year) != raw_year:
            continue
        if needle and not any(needle in search_key(str(row.get(field) or "")) for field in _SEARCH_FIELDS):
            continue
        selected.append(row)

    page = selected[offset : offset + limit]
    end = offset + len(page)
    result = {
        "total_results": len(selected),
        "offset": offset,
        "count": len(page),
        "results": page,
        "local_search": {
            "scope": "fetched_result_table",
            "scanned_count": len(rows),
            "category_count": category_count,
            "count_matches_category": len(rows) == category_count if category_count is not None else None,
            "duplicate_count": duplicates,
            "conflicting_id_count": len(conflicts),
            "missing_or_invalid_year_count": invalid_years,
            "keyword": local_keyword.strip(),
            "fields": list(_SEARCH_FIELDS),
            "year": year,
            "next_offset": end if end < len(selected) else None,
            "notice": "只檢索本次已取得的列表欄位，未遍歷全庫、摘要或全文。年度按列表原值比對。",
        },
    }
    if citation_format != "none":
        result["citations"] = citations(
            page, citation_format=citation_format, year_field="year", conflicts=conflicts
        )
    return result
