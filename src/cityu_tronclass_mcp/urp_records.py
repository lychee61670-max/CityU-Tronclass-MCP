"""URP academic records, course selection, study map, tuition bills, and teacher tutoring."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from .config import URP_HOST
from .errors import AppError
from .http_client import is_login_redirect_url
from .privacy import sanitize_path_identifiers, scrub_sensitive_fields, strip_hidden_html
from .urp_academic import (
    CLASS_SELECT_STEP_URL,
    _html_cell_span,
    _looks_like_table_header_label,
    _TableCell,
    ensure_json_not_error_envelope,
    parse_course_selection_step,
    sanitize_student_text,
    sanitize_table_cell_rows,
)
from .urp_base import UrpBaseClient, extract_js_json_value, resolve_urp_target
from .urp_timetable import (
    extract_aspnet_form_state,
    normalize_academic_year,
    normalize_semester_code,
    option_value,
)

FLOAT_RE = re.compile(r"^\d+(?:\.\d+)?$")

NON_GPA_GRADES = frozenset(
    {
        "p",
        "np",
        "pass",
        "fail",
        "ex",
        "exempt",
        "w",
        "wd",
        "withdrawn",
        "i",
        "ip",
        "cr",
        "nc",
        "credit",
        "no credit",
        "s",
        "u",
        "tr",
        "transfer",
        "合格",
        "不合格",
        "通過",
        "不通過",
        "通过",
        "不通过",
        "免修",
        "免考",
        "抵免",
        "轉學分",
        "转学分",
        "退選",
        "退选",
        "--",
        "—",
        "n/a",
    }
)


def _to_float_or_none(value: str) -> float | None:
    cleaned = value.strip()
    if not cleaned or not FLOAT_RE.match(cleaned):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _table_direct_rows(table: Any) -> list[Any]:
    rows: list[Any] = []
    for child in table.children:
        name = getattr(child, "name", None)
        if name == "tr":
            rows.append(child)
        elif name in {"thead", "tbody", "tfoot"}:
            rows.extend(child.find_all("tr", recursive=False))
    return rows


def _cell_text_without_nested_tables(cell: Any) -> str:
    """Return a cell's own visible text without double-counting nested tables."""
    if cell.find("table") is None:
        return " ".join(cell.get_text(" ", strip=True).split())
    fragment = BeautifulSoup(str(cell), "html.parser")
    for nested in fragment.find_all("table"):
        nested.decompose()
    return " ".join(fragment.get_text(" ", strip=True).split())


def _scalar_text(value: Any) -> str:
    if value is None or isinstance(value, (bool, dict, list, tuple, set)):
        return ""
    text = str(value).strip()
    if not text or text.casefold() in {"none", "null", "undefined", "nan"}:
        return ""
    return text


def _normalize_year_key(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    try:
        return normalize_academic_year(cleaned)
    except AppError:
        return cleaned


def _normalize_semester_key(value: str) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    try:
        return normalize_semester_code(cleaned)
    except AppError:
        return cleaned


def parse_academic_records_html(html: str) -> dict[str, Any]:
    """Parse URP `scorehistory.aspx` without retaining student ID or name."""
    soup = BeautifulSoup(html, "html.parser")
    outer = soup.select_one("table.detailtable.table-primary")
    if outer is None:
        raise AppError("urp_parse_error", "未能解析歷年成績表格結構。")

    semesters: list[dict[str, Any]] = []
    current_sem_label = ""
    official_cum_gpa: float | None = None

    total_credits = 0.0
    graded_credits = 0.0
    weighted_gpa_sum = 0.0
    pending_count = 0
    total_courses = 0

    for tr in _table_direct_rows(outer):
        inner = tr.select_one("table.inner")
        if inner is not None:
            sem_courses: list[dict[str, Any]] = []
            sem_credits = 0.0
            sem_graded_credits = 0.0
            sem_gpa_sum = 0.0

            for row in _table_direct_rows(inner):
                # Skip header rows (any <th> cells and no <td> data cells).
                if row.find("th") is not None and row.find("td") is None:
                    continue
                cells = [" ".join(c.get_text(" ", strip=True).split()) for c in row.find_all(["th", "td"])]
                if len(cells) < 6:
                    continue
                code_lower = cells[0].strip().lower()
                if code_lower in {
                    "科目代碼",
                    "科目代码",
                    "課程代碼",
                    "課程代码",
                    "课程代码",
                    "课程代碼",
                    "course code",
                    "course_code",
                }:
                    continue
                code, name, ctype, cr_raw, grade = cells[0], cells[1], cells[2], cells[3], cells[4]
                gpa_raw = cells[5]
                remark = cells[6] if len(cells) > 6 else ""

                cr = _to_float_or_none(cr_raw)
                gpa = _to_float_or_none(gpa_raw)
                grade_clean = grade.strip()
                grade_lower = grade_clean.lower()
                is_pending = (
                    not grade_clean
                    or grade_lower in {"--", "pending"}
                    or any(label in grade_clean for label in ("尚無成績", "尚无成绩", "暫無成績", "暂无成绩"))
                )
                if is_pending:
                    gpa = None

                total_courses += 1
                if cr is not None:
                    total_credits += cr
                    sem_credits += cr
                    if (
                        gpa is not None
                        and not is_pending
                        and grade_lower not in NON_GPA_GRADES
                    ):
                        graded_credits += cr
                        weighted_gpa_sum += cr * gpa
                        sem_graded_credits += cr
                        sem_gpa_sum += cr * gpa
                if is_pending:
                    pending_count += 1

                sem_courses.append(
                    {
                        "course_code": code,
                        "course_name": name,
                        "course_type": ctype,
                        "credits": cr if cr is not None else cr_raw,
                        "grade": grade,
                        "gpa": gpa,
                        "remark": remark,
                    }
                )

            sem_gpa = round(sem_gpa_sum / sem_graded_credits, 3) if sem_graded_credits > 0 else None
            semesters.append(
                {
                    "semester": current_sem_label or "未分學期",
                    "course_count": len(sem_courses),
                    "credits": round(sem_credits, 2),
                    "semester_gpa": sem_gpa,
                    "courses": sem_courses,
                }
            )
            continue

        direct_cells = [
            " ".join(c.get_text(" ", strip=True).split())
            for c in tr.find_all(["th", "td"], recursive=False)
        ]
        if len(direct_cells) == 1:
            txt = direct_cells[0]
            maybe_gpa = _to_float_or_none(txt)
            if maybe_gpa is not None:
                official_cum_gpa = maybe_gpa
            elif txt and "科目代碼" not in txt:
                current_sem_label = txt

    note_el = soup.select_one("#ContentPlaceHolder1_lblMessage")
    note = " ".join(note_el.get_text(" ", strip=True).split()) if note_el else ""
    computed_gpa = round(weighted_gpa_sum / graded_credits, 3) if graded_credits > 0 else None

    return {
        "semester_count": len(semesters),
        "course_count": total_courses,
        "pending_count": pending_count,
        "total_credits": round(total_credits, 2),
        "graded_credits": round(graded_credits, 2),
        "official_cumulative_gpa": official_cum_gpa,
        "computed_cumulative_gpa": computed_gpa,
        "note": note,
        "semesters": semesters,
    }


_COURSE_SELECTION_HEADER_FIRST = frozenset(
    {
        "no.",
        "no",
        "#",
        "序號",
        "序号",
        "編號",
        "编号",
        "項次",
        "项次",
        "seq",
        "seq.",
        "serial",
    }
)
_COURSE_SELECTION_HEADER_NAME = frozenset(
    {
        "科目名稱",
        "科目名称",
        "課程名稱",
        "课程名称",
        "course name",
        "course title",
        "subject name",
    }
)
_COURSE_SELECTION_HEADER_BY_COLUMN: tuple[frozenset[str], ...] = (
    _COURSE_SELECTION_HEADER_FIRST,
    frozenset(
        {
            *_COURSE_SELECTION_HEADER_NAME,
            "科目",
            "课程",
            "課程",
            "subject",
            "course",
        }
    ),
    frozenset(
        {
            "科目代號",
            "科目代号",
            "科目代碼",
            "科目代码",
            "課程代碼",
            "课程代码",
            "課程代號",
            "课程代号",
            "course code",
            "course_code",
            "course no.",
            "course no",
            "code",
        }
    ),
    frozenset({"學分", "学分", "credits", "credit"}),
    frozenset({"學時", "学时", "hours", "hour"}),
    frozenset(
        {
            "任課老師",
            "任课老师",
            "任課教師",
            "任课教师",
            "教師",
            "教师",
            "老師",
            "老师",
            "instructor",
            "teacher",
        }
    ),
    frozenset(
        {
            "上課時段",
            "上课时段",
            "上課時間",
            "上课时间",
            "schedule",
            "schedule text",
            "time",
        }
    ),
    frozenset({"教室", "classroom", "room"}),
)
_COURSE_SELECTION_TOTAL_LABELS = frozenset({"合計", "合计", "總計", "总计", "total"})


def _normalize_course_selection_label(value: str) -> str:
    return value.strip().rstrip(":：").strip().casefold()


def _is_course_selection_header_row(cells: list[str]) -> bool:
    labels = [_normalize_course_selection_label(cell) for cell in cells]
    if not labels:
        return False
    if labels[0] in _COURSE_SELECTION_HEADER_FIRST:
        return True
    if len(labels) > 1 and labels[1] in _COURSE_SELECTION_HEADER_NAME:
        return True
    matched_columns = sum(
        1
        for label, expected in zip(
            labels[: len(_COURSE_SELECTION_HEADER_BY_COLUMN)],
            _COURSE_SELECTION_HEADER_BY_COLUMN,
            strict=False,
        )
        if label and label in expected
    )
    return matched_columns >= 2


def _is_course_selection_total_row(cell_elements: list[Any], cells: list[str]) -> bool:
    labels = [_normalize_course_selection_label(cell) for cell in cells]
    total_flags = [label in _COURSE_SELECTION_TOTAL_LABELS for label in labels]
    if not any(total_flags):
        return False
    if labels[0] in _COURSE_SELECTION_TOTAL_LABELS:
        return True
    if labels and not labels[0] and len(labels) > 1 and total_flags[1]:
        return True
    for element, is_total in zip(cell_elements, total_flags, strict=True):
        if not is_total:
            continue
        if element.name == "th":
            return True
        raw_colspan = element.get("colspan")
        if raw_colspan is not None:
            try:
                if int(str(raw_colspan).strip()) > 1:
                    return True
            except ValueError:
                pass
    return sum(bool(cell) for cell in cells) <= 3


def parse_course_selection_html(html: str) -> dict[str, Any]:
    """Parse URP `StudentClassList` (#tblStepResultList), stripping student ID and name."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("#tblStepResultList")
    if table is None:
        raise AppError("urp_parse_error", "未能解析選科小表表格（#tblStepResultList）。")

    rows = _table_direct_rows(table)
    program_grade = ""
    printed_date = ""
    if rows:
        for cell in rows[0].find_all(["th", "td"], recursive=False):
            # Keep inline formatting together but never take a value from another
            # line, layout table or cell. A line can contain several labels.
            for nested in cell.find_all("table"):
                nested.decompose()
            for block in cell.find_all(["br", "p", "div"]):
                block.insert_before("\n")
                block.insert_after("\n")
            for line in cell.get_text(" ").splitlines():
                parts = re.split(r"(系級|列印日期)\s*[:：]", line)
                for label, value in zip(parts[1::2], parts[2::2], strict=True):
                    value = re.split(r"(?:學\s*生|学\s*生)?姓\s*名|[學学]\s*[號号]", value, maxsplit=1)[0]
                    value = " ".join(value.split())
                    if not value or re.search(r"[:：]", value) or sanitize_student_text(value) != value:
                        continue
                    if label == "系級":
                        program_grade = value
                    elif re.fullmatch(r"[0-9年月日./ -]+", value):
                        printed_date = value

    courses: list[dict[str, Any]] = []
    total_credits = 0.0
    for row in rows[1:]:
        if row.find_parent("tfoot") is not None or row.find_parent("thead") is not None:
            continue
        cell_elements = row.find_all(["th", "td"], recursive=False)
        if not cell_elements or all(cell.name == "th" for cell in cell_elements):
            continue
        cells = [" ".join(cell.get_text(" ", strip=True).split()) for cell in cell_elements]
        if len(cells) < 7:
            continue
        if _is_course_selection_header_row(cells) or _is_course_selection_total_row(
            cell_elements, cells
        ):
            continue
        cr = _to_float_or_none(cells[3])
        if cr is not None:
            total_credits += cr
        courses.append(
            {
                "no": cells[0],
                "course_name": cells[1],
                "course_code": cells[2],
                "credits": cr if cr is not None else cells[3],
                "hours": cells[4],
                "instructor": cells[5],
                "schedule_text": cells[6],
                "classroom": cells[7] if len(cells) > 7 else "",
            }
        )

    return {
        "program_grade": program_grade,
        "printed_date": printed_date,
        "course_count": len(courses),
        "total_credits": round(total_credits, 2),
        "courses": courses,
    }


STUDY_MAP_UNPUBLISHED_MARKERS = (
    "尚未發佈",
    "尚未发布",
    "尚未公佈",
    "尚未公布",
    "暫未發佈",
    "暂未发布",
    "未發佈",
    "未发布",
)


def _has_study_map_unpublished_marker(value: Any) -> bool:
    text = " ".join(str(value or "").split())
    return bool(text) and any(marker in text for marker in STUDY_MAP_UNPUBLISHED_MARKERS)


_STUDY_MAP_PLACEHOLDER_LABELS = frozenset(
    {
        "培養方案",
        "培养方案",
        "學程",
        "学程",
        "課程",
        "课程",
        "科目",
        "資料",
        "资料",
        "項目",
        "项目",
        "項目名稱",
        "项目名称",
        "名稱",
        "名称",
        "內容",
        "内容",
        "狀態",
        "状态",
        "備註",
        "备注",
    }
)


def _study_map_row_texts(row: list[tuple[str, bool]]) -> list[str]:
    return [
        text.strip()
        for text, _ in row
        if text and text.strip()
    ]


def _is_study_map_placeholder_row(
    row: list[tuple[str, bool]],
    *,
    page_unpublished: bool,
) -> bool:
    texts = _study_map_row_texts(row)
    if not texts:
        return False
    if all(_has_study_map_unpublished_marker(text) for text in texts):
        return True
    if not page_unpublished or not any(
        _has_study_map_unpublished_marker(text) for text in texts
    ):
        return False
    if len(texts) > 2:
        return False
    return all(
        _has_study_map_unpublished_marker(text)
        or text in _STUDY_MAP_PLACEHOLDER_LABELS
        or _looks_like_table_header_label(text)
        for text in texts
    )


def _is_study_map_unpublished_placeholder_table(
    raw_rows: list[list[tuple[str, bool]]],
    *,
    page_unpublished: bool,
) -> bool:
    nonempty_rows = [
        row for row in raw_rows if _study_map_row_texts(row)
    ]
    nonempty_texts = [
        text
        for row in nonempty_rows
        for text in _study_map_row_texts(row)
    ]
    if not nonempty_texts:
        return False
    if all(_has_study_map_unpublished_marker(text) for text in nonempty_texts):
        return True
    if not page_unpublished:
        return False
    if len(nonempty_rows) == 1:
        return all(
            _has_study_map_unpublished_marker(text)
            or text in _STUDY_MAP_PLACEHOLDER_LABELS
            or _looks_like_table_header_label(text)
            for text in nonempty_texts
        )
    first_row = nonempty_rows[0]
    first_texts = _study_map_row_texts(first_row)
    first_is_header = bool(first_texts) and (
        all(is_th for _, is_th in first_row)
        or all(_looks_like_table_header_label(text) for text in first_texts)
    )
    body_rows = nonempty_rows[1:] if first_is_header else nonempty_rows
    return bool(body_rows) and all(
        _is_study_map_placeholder_row(row, page_unpublished=True)
        for row in body_rows
    )


def parse_study_map_html(html: str) -> dict[str, Any]:
    """Parse URP `/CollegeIntroduce/StudyMap` without exposing student name in `<title>`."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    content = soup.select_one("#content") or soup.body
    text = " ".join(content.get_text(" ", strip=True).split()) if content else ""
    label_el = content.find("label") if content else None
    program_name = (
        sanitize_student_text(" ".join(label_el.get_text(" ", strip=True).split()))
        if label_el
        else ""
    )

    tables_data: list[list[list[str]]] = []
    page_unpublished = _has_study_map_unpublished_marker(text)
    if content is not None:
        for tbl in content.find_all("table")[:10]:
            raw_rows: list[list[tuple[str, bool]]] = []
            for tr in _table_direct_rows(tbl):
                cells = [
                    _TableCell(
                        _cell_text_without_nested_tables(c),
                        c.name == "th",
                        _html_cell_span(c, "colspan"),
                        _html_cell_span(c, "rowspan"),
                    )
                    for c in tr.find_all(["th", "td"], recursive=False)
                ]
                if any(text for text, _ in cells):
                    raw_rows.append(cells)
            if not raw_rows or _is_study_map_unpublished_placeholder_table(
                raw_rows,
                page_unpublished=page_unpublished,
            ):
                continue
            if page_unpublished:
                raw_rows = [
                    row
                    for row in raw_rows
                    if not _is_study_map_placeholder_row(
                        row,
                        page_unpublished=True,
                    )
                ]
                if not raw_rows:
                    continue
            rows_out = sanitize_table_cell_rows(raw_rows)
            if rows_out:
                tables_data.append(rows_out)

    published = bool(tables_data)
    if published:
        message = "已取得培養方案內容"
    elif page_unpublished:
        message = "培養方案尚未發佈"
    else:
        message = "未能取得培養方案內容（頁面可能為空白或載入失敗）"
    return {
        "program_name": program_name,
        "published": published,
        "message": message,
        "tables": tables_data,
    }


def _find_tuition_select(soup: BeautifulSoup, token: str) -> Any:
    token_lower = token.lower()
    for select in soup.find_all("select"):
        hay = f"{select.get('id') or ''} {select.get('name') or ''}".lower()
        if token_lower in hay:
            return select
    return None


def _find_tuition_table(soup: BeautifulSoup, token: str) -> Any:
    token_lower = token.lower()
    for table in soup.find_all("table"):
        hay = f"{table.get('id') or ''} {table.get('name') or ''}".lower()
        if token_lower in hay:
            return table
    return None


_TUITION_TOTAL_LABELS = frozenset({"合計", "合计", "總計", "总计", "total"})


def _normalize_tuition_label(value: str) -> str:
    normalized = " ".join(value.split()).strip()
    return normalized.rstrip(":：").strip().casefold()


def _is_tuition_total_row(cells: list[str]) -> bool:
    return any(_normalize_tuition_label(cell) in _TUITION_TOTAL_LABELS for cell in cells)


def _tuition_data_rows(table: Any) -> list[list[str]]:
    rows: list[list[str]] = []
    for tr in _table_direct_rows(table)[1:]:
        if tr.find_parent("tfoot") is not None:
            continue
        cell_elements = tr.find_all(["th", "td"], recursive=False)
        if not cell_elements or all(cell.name == "th" for cell in cell_elements):
            continue
        cells = [_cell_text_without_nested_tables(cell) for cell in cell_elements]
        if _is_tuition_total_row(cells):
            continue
        rows.append(cells)
    return rows


_TUITION_QUERY_BUTTON_FALLBACK = "ctl00$ContentPlaceHolder1$btnQry"
_TUITION_POSTBACK_RE = re.compile(r"__doPostBack\(\s*['\"]([^'\"]*btnqry[^'\"]*)['\"]", re.IGNORECASE)
_TUITION_QUERY_LABELS = frozenset({"查詢", "查询", "查詢帳單", "查询账单"})


def _tuition_option_disabled(option: Any) -> bool:
    if option.has_attr("disabled"):
        return True
    optgroup = option.find_parent("optgroup")
    return optgroup is not None and optgroup.has_attr("disabled")


def _selected_tuition_option(select: Any) -> Any:
    if select is None:
        return None
    options = select.find_all("option")
    for option in options:
        if option.has_attr("selected") and not _tuition_option_disabled(option):
            return option
    for option in options:
        if not _tuition_option_disabled(option):
            return option
    return None


def _tuition_query_submission(soup: BeautifulSoup) -> dict[str, str]:
    """Find the current query button/postback target instead of assuming a fixed control prefix."""
    scope: Any = soup
    for token in ("ddlyear", "ddlseme"):
        select = _find_tuition_select(soup, token)
        if select is not None:
            form = select.find_parent("form")
            scope = form if form is not None else soup
            break
    for field in scope.find_all(["input", "button"]):
        name = str(field.get("name") or "").strip()
        if not name:
            continue
        if field.name == "input":
            input_type = str(field.get("type") or "text").strip().lower()
            if input_type in {"hidden", "file"}:
                continue
        hay = f"{name} {field.get('id') or ''}".lower()
        if "btnqry" not in hay:
            continue
        if field.name == "input":
            value = str(field.get("value") or "").strip()
        else:
            value = " ".join(field.get_text(" ", strip=True).split())
        return {name: value or "查詢"}
    for link in scope.find_all("a", href=True):
        match = _TUITION_POSTBACK_RE.search(str(link.get("href") or ""))
        if match is not None:
            return {"__EVENTTARGET": match.group(1), "__EVENTARGUMENT": ""}
    for field in scope.find_all(["input", "button"]):
        name = str(field.get("name") or "").strip()
        if not name:
            continue
        if field.name == "input":
            input_type = str(field.get("type") or "text").strip().lower()
            if input_type not in {"submit", "button", "image"}:
                continue
            label = str(field.get("value") or field.get("alt") or "").strip()
        else:
            button_type = str(field.get("type") or "submit").strip().lower()
            if button_type not in {"submit", "button"}:
                continue
            label = " ".join(field.get_text(" ", strip=True).split())
        if label in _TUITION_QUERY_LABELS:
            return {name: label}
    return {_TUITION_QUERY_BUTTON_FALLBACK: "查詢"}


def _ensure_tuition_page_structure(soup: BeautifulSoup) -> None:
    has_select = (
        _find_tuition_select(soup, "ddlyear") is not None or _find_tuition_select(soup, "ddlseme") is not None
    )
    has_table = (
        _find_tuition_table(soup, "gvwbillitemlist") is not None
        or _find_tuition_table(soup, "gvwfilelist") is not None
    )
    if has_select or has_table:
        return
    raise AppError(
        "urp_parse_error",
        "URP 繳費專區頁面結構異常（可能為 ViewState 驗證失敗、系統維護或錯誤頁），無法確認帳單與繳費狀態。",
        hint=(
            "請稍後重試，或執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話後再查詢；"
            "請勿將此結果視為無欠費。"
        ),
    )


def _parse_tuition_bills_soup(soup: BeautifulSoup) -> dict[str, Any]:
    year_opt = _selected_tuition_option(_find_tuition_select(soup, "ddlyear"))
    sem_opt = _selected_tuition_option(_find_tuition_select(soup, "ddlseme"))

    bills: list[dict[str, str]] = []
    bill_tbl = _find_tuition_table(soup, "gvwbillitemlist")
    if bill_tbl is not None:
        for cells in _tuition_data_rows(bill_tbl):
            if len(cells) >= 6:
                bills.append(
                    {
                        "item_name": cells[0],
                        "amount": cells[1],
                        "reduction": cells[2],
                        "adjustment": cells[3],
                        "payable": cells[4],
                        "status": cells[5],
                    }
                )

    uploads: list[dict[str, str]] = []
    file_tbl = _find_tuition_table(soup, "gvwfilelist")
    if file_tbl is not None:
        for cells in _tuition_data_rows(file_tbl):
            if len(cells) >= 2 and any(cells[:2]):
                uploads.append(
                    {
                        "uploaded_date": cells[0],
                        "filename": sanitize_student_text(cells[1]),
                    }
                )

    return {
        "academic_year": option_value(year_opt),
        "semester_code": option_value(sem_opt),
        "semester_label": sem_opt.get_text(" ", strip=True) if sem_opt else "",
        "bill_count": len(bills),
        "bills": bills,
        "uploaded_receipt_count": len(uploads),
        "uploaded_receipts": uploads,
    }


def parse_tuition_bills_html(html: str) -> dict[str, Any]:
    """Parse URP `PaymentUpload.aspx` bill items and uploaded receipt records."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    return _parse_tuition_bills_soup(soup)


def _extract_scope_json(html: str, var_name: str, default: Any) -> Any:
    return extract_js_json_value(html, rf"\$scope\.{re.escape(var_name)}\s*=\s*", default)


def extract_sir_schedule_bootstrap(html: str) -> dict[str, Any]:
    """Extract embedded defaults from `/SirSchedule/Student/SirScheduleSearch`."""
    seme_year_raw = _extract_scope_json(html, "SemeYear", "")
    semester_info = _extract_scope_json(html, "Semester", {})
    week_days = _extract_scope_json(html, "WeekDays", [])
    all_depts = _extract_scope_json(html, "AllDepts", [])
    return {
        "seme_year": _scalar_text(seme_year_raw),
        "semester": semester_info if isinstance(semester_info, dict) else {},
        "week_days": (
            [item for item in week_days if isinstance(item, dict)]
            if isinstance(week_days, list)
            else []
        ),
        "departments": all_depts if isinstance(all_depts, list) else [],
    }


def _requested_tutoring_week(monday_date: str, friday_date: str) -> list[dict[str, str]]:
    """Build a custom query's date labels without reusing the portal's default dates."""
    if not monday_date and not friday_date:
        return []
    fmt = "%d/%m/%Y"
    try:
        monday = datetime.strptime(monday_date, fmt).date() if monday_date else None
        friday = datetime.strptime(friday_date, fmt).date() if friday_date else None
    except ValueError as exc:
        raise AppError("invalid_date", "教師輔導日期需使用 DD/MM/YYYY 格式。") from exc
    if (
        (monday and monday.weekday() != 0)
        or (friday and friday.weekday() != 4)
        or (monday and friday and (friday - monday).days != 4)
    ):
        raise AppError("invalid_date_range", "教師輔導查詢需指定同一週的星期一與星期五。")
    if monday is None:
        assert friday is not None
        monday = friday - timedelta(days=4)
    # Preserve the supplied endpoints. URP does not pad inferred days or months.
    supplied = [monday_date, "", "", "", friday_date]
    week = []
    for offset, name in enumerate("一二三四五"):
        day = monday + timedelta(days=offset)
        date_text = supplied[offset] or f"{day.day}/{day.month}/{day.year:04d}"
        week.append({"WeekDayName": f"星期{name}", "Date": date_text})
    return week


class UrpRecordsMixin(UrpBaseClient):
    """Grades, course selection, study map, tuition bills, and teacher office-hours endpoints."""

    def get_academic_records(self) -> dict[str, Any]:
        with self._session_client() as client:
            resp = self._open_campus_app(client, ("歷年成績", "academic record"))
        parsed = parse_academic_records_html(resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}{sanitize_path_identifiers(resp.url.path)}",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def get_course_selection_list(self) -> dict[str, Any]:
        with self._session_client() as client:
            resp = self._open_campus_app(client, ("選科小表", "course list"))
        parsed = parse_course_selection_html(resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}/ClassSelectWeb/ClassList/StudentClassList",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def get_study_map(self) -> dict[str, Any]:
        with self._session_client() as client:
            resp = self._open_campus_app(client, ("個人培養方案", "personal training"))
        parsed = parse_study_map_html(resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}{sanitize_path_identifiers(resp.url.path)}",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def get_tuition_bills(self, *, academic_year: str = "", semester: str = "") -> dict[str, Any]:
        target_year = normalize_academic_year(academic_year)
        sem_norm = normalize_semester_code(semester)
        target_sem = {"10:10": "10", "10:20": "20", "10:30": "30"}.get(sem_norm, "")
        target_sem_key = sem_norm

        with self._session_client() as client:
            resp = self._open_campus_app(client, ("繳費專區", "tuition"))
            raw_soup = BeautifulSoup(resp.text, "html.parser")
            soup = BeautifulSoup(strip_hidden_html(resp.text), "html.parser")
            _ensure_tuition_page_structure(soup)
            form_data = extract_aspnet_form_state(raw_soup)
            year_select = _find_tuition_select(soup, "ddlyear")
            sem_select = _find_tuition_select(soup, "ddlseme")
            year_field_name = (
                str(year_select.get("name") or "ctl00$ContentPlaceHolder1$ddlYear$ddlYears")
                if year_select is not None
                else "ctl00$ContentPlaceHolder1$ddlYear$ddlYears"
            )
            sem_field_name = (
                str(sem_select.get("name") or "ctl00$ContentPlaceHolder1$ddlSeme")
                if sem_select is not None
                else "ctl00$ContentPlaceHolder1$ddlSeme"
            )
            if target_year:
                year_options = (
                    [opt for opt in year_select.find_all("option") if not _tuition_option_disabled(opt)]
                    if year_select is not None
                    else []
                )
                matched_year = ""
                for opt in year_options:
                    value = option_value(opt)
                    if value == target_year:
                        matched_year = value
                        break
                if not matched_year:
                    for opt in year_options:
                        value = option_value(opt)
                        if _normalize_year_key(value) == target_year:
                            matched_year = value
                            break
                if not matched_year:
                    raise AppError(
                        "semester_not_available",
                        f"URP 繳費專區目前不提供學年 `{academic_year}`。",
                        hint="請確認可查詢的學年後再試。",
                    )
                form_data[year_field_name] = matched_year
            elif (
                year_select is not None
                and not year_select.has_attr("disabled")
                and str(year_select.get("name") or "").strip()
            ):
                selected_year = _selected_tuition_option(year_select)
                if selected_year is not None:
                    form_data[year_field_name] = option_value(selected_year)
            if target_sem:
                sem_options = (
                    [opt for opt in sem_select.find_all("option") if not _tuition_option_disabled(opt)]
                    if sem_select is not None
                    else []
                )
                matched_sem = ""
                for opt in sem_options:
                    value = option_value(opt)
                    if value == target_sem:
                        matched_sem = value
                        break
                if not matched_sem:
                    for opt in sem_options:
                        value = option_value(opt)
                        if _normalize_semester_key(value) == target_sem_key:
                            matched_sem = value
                            break
                if not matched_sem:
                    raise AppError(
                        "semester_not_available",
                        f"URP 繳費專區目前不提供學期 `{semester}`。",
                        hint="請確認可查詢的學期後再試。",
                    )
                form_data[sem_field_name] = matched_sem
            elif (
                sem_select is not None
                and not sem_select.has_attr("disabled")
                and str(sem_select.get("name") or "").strip()
            ):
                selected_sem = _selected_tuition_option(sem_select)
                if selected_sem is not None:
                    form_data[sem_field_name] = option_value(selected_sem)
            form_data.update(_tuition_query_submission(soup))
            query_url = str(resp.url)
            self._ensure_allowed_host(query_url)
            try:
                post_resp = self._request_post(client, query_url, data=form_data)
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
            if 300 <= post_resp.status_code < 400:
                location = post_resp.headers.get("location", "").strip()
                if not location:
                    raise AppError(
                        "needs_browser_sso",
                        "查詢繳費專區時收到登入重新導向，URP 會話可能已過期。",
                        hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                    )
                next_url = resolve_urp_target(query_url, location)
                if (
                    self._looks_like_login_response(post_resp)
                    or is_login_redirect_url(next_url)
                    or "/login" in urlparse(next_url).path.lower()
                ):
                    raise AppError(
                        "needs_browser_sso",
                        "URP 繳費專區會話已過期。",
                        hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                    )
                post_resp = self._follow_urp_url(client, next_url)
            if post_resp.status_code in (401, 403):
                raise AppError(
                    "needs_browser_sso",
                    "URP 繳費專區會話已過期或無權存取。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            if post_resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"查詢繳費專區失敗（HTTP {post_resp.status_code}）。")
            if self._looks_like_login_response(post_resp):
                raise AppError(
                    "needs_browser_sso",
                    "URP 繳費專區回傳登入頁面。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )

        post_soup = BeautifulSoup(strip_hidden_html(post_resp.text), "html.parser")
        _ensure_tuition_page_structure(post_soup)
        parsed = _parse_tuition_bills_soup(post_soup)
        if target_year and _normalize_year_key(parsed.get("academic_year", "")) != target_year:
            raise AppError(
                "semester_not_available",
                f"URP 繳費專區未能切換至指定學年 `{academic_year}`。",
                hint="請確認該學年是否已開放查詢後再試。",
            )
        if target_sem_key and _normalize_semester_key(parsed.get("semester_code", "")) != target_sem_key:
            raise AppError(
                "semester_not_available",
                f"URP 繳費專區未能切換至指定學期 `{semester}`。",
                hint="請確認該學期是否已開放查詢後再試。",
            )
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}{sanitize_path_identifiers(post_resp.url.path)}",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def get_course_selection_announcement(self) -> dict[str, Any]:
        """Read current URP course-selection phase, announcements, and target schedules."""
        with self._session_client() as client:
            try:
                resp = self._request_get(
                    client,
                    CLASS_SELECT_STEP_URL,
                    headers={"Accept": "application/json"},
                )
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
            self._ensure_urp_session_response(resp, context="URP 選課階段資訊")
            if resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"讀取選課階段資訊失敗（HTTP {resp.status_code}）。")
            try:
                payload = resp.json()
            except ValueError as exc:
                raise AppError("invalid_json", "選課階段資訊回傳非 JSON 資料。") from exc
            parsed = parse_course_selection_step(payload)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def search_teacher_tutoring(
        self,
        *,
        keyword: str = "",
        scope: str = "my_teachers",
        department_id: str = "",
        monday_date: str = "",
        friday_date: str = "",
    ) -> dict[str, Any]:
        if scope not in {"my_teachers", "all_teachers"}:
            raise AppError("invalid_scope", "scope 僅支援 `my_teachers` 或 `all_teachers`。")

        requested_week = _requested_tutoring_week(monday_date.strip(), friday_date.strip())
        with self._session_client() as client:
            page_resp = self._open_campus_app(client, ("教師輔導時間查詢", "tutoring"))
            boot = extract_sir_schedule_bootstrap(page_resp.text)
            week_days = boot["week_days"]
            if requested_week:
                english_names = {
                    _scalar_text(day.get("WeekDayName")): _scalar_text(day.get("WeekDayEName"))
                    for day in week_days
                }
                for day in requested_week:
                    if name := english_names.get(day["WeekDayName"]):
                        day["WeekDayEName"] = name
                week_days = requested_week
            dates = [value for item in week_days if (value := _scalar_text(item.get("Date")))]
            semester_info = boot.get("semester")
            if not isinstance(semester_info, dict):
                semester_info = {}
            seme_code = _scalar_text(semester_info.get("Semester")) or "10"
            seme_year = (
                _scalar_text(boot.get("seme_year"))
                or _scalar_text(semester_info.get("SemeYear"))
                or _scalar_text(semester_info.get("semeYear"))
                or str(datetime.now(UTC).year)
            )

            endpoint = (
                "/SirSchedule/Student/SearchByStudent"
                if scope == "my_teachers"
                else "/SirSchedule/Student/SearchSirTimetables"
            )
            api_url = f"https://{URP_HOST}{endpoint}"
            self._ensure_allowed_host(api_url)
            params = {
                "ramdom": "0.5",
                "semeYear": seme_year,
                "semester": seme_code,
                "sirIdName": keyword.strip(),
                "sdeptId": department_id.strip(),
                "mondayDate": dates[0] if dates else "",
                "fridayDate": dates[-1] if dates else "",
            }
            try:
                api_resp = self._request_get(
                    client,
                    api_url,
                    params=params,
                    headers={"Accept": "application/json"},
                )
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
            self._ensure_urp_session_response(api_resp, context="URP 教師輔導時間")
            if api_resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"查詢教師輔導時間失敗（HTTP {api_resp.status_code}）。")
            try:
                payload = api_resp.json()
            except ValueError as exc:
                raise AppError("invalid_json", "教師輔導時間端點回傳非 JSON 資料。") from exc

            if not isinstance(payload, dict):
                raise AppError(
                    "urp_parse_error",
                    "URP 教師輔導時間端點回傳格式異常，無法確認查詢結果。",
                )
            ensure_json_not_error_envelope(payload, context="URP 教師輔導時間端點")
            if "Sirs" not in payload and "TimePeriods" not in payload:
                raise AppError(
                    "urp_parse_error",
                    "URP 教師輔導時間端點缺少 Sirs/TimePeriods 陣列，無法確認查詢結果。",
                )
            raw_sirs = payload.get("Sirs", [])
            raw_periods = payload.get("TimePeriods", [])
            if raw_sirs is None:
                raw_sirs = []
            if raw_periods is None:
                raw_periods = []
            if not isinstance(raw_sirs, list) or not isinstance(raw_periods, list):
                raise AppError(
                    "urp_parse_error",
                    "URP 教師輔導時間端點回傳格式異常，無法確認查詢結果。",
                )
        sirs = scrub_sensitive_fields(raw_sirs)
        periods = scrub_sensitive_fields(raw_periods)
        return {
            "ok": True,
            "source_url": api_url,
            "fetched_at": datetime.now(UTC).isoformat(),
            "academic_year": seme_year,
            "semester": scrub_sensitive_fields(semester_info),
            "scope": scope,
            "week_days": scrub_sensitive_fields(week_days),
            "departments": scrub_sensitive_fields(boot.get("departments", [])),
            "teacher_count": len(sirs),
            "teachers": sirs,
            "time_periods": periods,
        }
