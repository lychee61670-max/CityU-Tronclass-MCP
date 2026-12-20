"""Parsers and helpers for additional URP academic services."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from .config import URP_HOST
from .errors import AppError
from .privacy import (
    STUDENT_UID_TOKEN_RE,
    html_to_plain_text,
    sanitize_path_identifiers,
    scrub_sensitive_fields,
)

EDURP_BASE_URL = f"https://{URP_HOST}/Edurp.Web"
EDURP_LOGIN_URL = f"{EDURP_BASE_URL}/api/acade/login/Student"
EDURP_APP_CENTER_URL = f"{EDURP_BASE_URL}/api/acade/SystemApplicationCenter"
EDURP_APP_URL_TEMPLATE = f"{EDURP_APP_CENTER_URL}/GetUrl/{{app_id}}"
SURVEY_MANAGEMENT_API_URL = f"https://{URP_HOST}/survey-management-api/api"
SURVEY_SERVICE_API_URL = f"https://{URP_HOST}/survey-service-api/api/v1"
THESIS_BASE_URL = f"https://{URP_HOST}/thesisManagement/ThesBase"
THESIS_PLAN_URL = f"https://{URP_HOST}/thesisManagement/StudentHome/PlanList"
STUDENT_DATA_BASE_URL = f"https://{URP_HOST}/AcadeService/MVC/StudData"
CLASS_SELECT_STEP_URL = (
    f"https://{URP_HOST}/ClassSelect.Web.Student/api/ScasStep/CurrentStepIncludeTarget"
)

SEMESTER_LABELS = {
    "10": "第一學期",
    "20": "第二學期",
    "30": "第三學期",
}

COURSE_SELECTION_ENTER_TYPE_LABELS = {
    "FSFI": "先選先贏",
    "RAND": "亂數加選",
    "VLUN": "志願加選",
    "PSEL": "預選",
}

THESIS_DETAIL_FIELD_MAP = {
    "作者": "author",
    "指導教授": "advisor",
    "學院": "college",
    "課程": "program",
    "學位類別": "degree",
    "畢業學年度": "graduation_year",
    "論文中文題目": "title_cn",
    "論文英文題目": "title_en",
    "中文關鍵詞": "keywords_cn",
    "英文關鍵詞": "keywords_en",
    "電子全文": "fulltext_status",
    "中文摘要": "abstract_cn",
    "英文摘要": "abstract_en",
}


def _clean_text(value: Any, *, max_chars: int = 8000) -> str:
    if value is None:
        return ""
    return html_to_plain_text(str(value), max_chars=max_chars)


SENSITIVE_TABLE_HEADER_RE = re.compile(
    r"(?:學號|学号|學生姓名|学生姓名|姓名|學生編號|学生编号|申請人|申请人|"
    r"student\s*(?:no\.?|id|number|name)|student_id|student_no|"
    r"e-?mail|email|電郵|电邮|郵箱|邮箱|電話|电话|phone|mobile|"
    r"身份證|身份证|id\s*card|passport|護照|护照)",
    re.IGNORECASE,
)
LABELED_PII_RE = re.compile(
    r"(?P<label>學號|学号|學生姓名|学生姓名|姓名|Student\s*(?:No\.?|ID|Number|Name)|Name)"
    r"\s*[:：]\s*(?P<value>[^\n]+)",
    re.IGNORECASE,
)


def sanitize_student_text(value: Any) -> str:
    """Redact inline labeled PII and standalone student-number tokens in table text."""
    text = "" if value is None else str(value)
    if not text:
        return text
    text = LABELED_PII_RE.sub(lambda m: f"{m.group('label')}：<redacted>", text)
    return STUDENT_UID_TOKEN_RE.sub("<redacted>", text)


def _is_sensitive_table_header(value: Any) -> bool:
    return bool(SENSITIVE_TABLE_HEADER_RE.search(str(value or "")))


def _redact_vertical_pairs(cells: list[str]) -> list[str]:
    """Redact the value cell that follows a sensitive label in a row."""
    cleaned = list(cells)
    for index in range(len(cleaned) - 1):
        if (
            _is_sensitive_table_header(cleaned[index])
            and str(cleaned[index + 1]).strip()
            and not _is_sensitive_table_header(cleaned[index + 1])
        ):
            cleaned[index + 1] = "<redacted>"
    return cleaned


def _looks_like_vertical_pair_row(row: list[str]) -> bool:
    return (
        len(row) >= 2
        and _is_sensitive_table_header(row[0])
        and str(row[1]).strip() != ""
        and not _is_sensitive_table_header(row[1])
    )


def sanitize_table_with_headers(
    headers: list[str],
    rows: list[list[str]],
) -> tuple[list[str], list[list[str]]]:
    """Mask sensitive columns (student ID/name) and student identifiers in table output."""
    vertical_table = any(_looks_like_vertical_pair_row(row) for row in rows) or (
        not rows and _looks_like_vertical_pair_row(headers)
    )
    clean_headers = [sanitize_student_text(header) for header in headers]
    if vertical_table:
        clean_headers = _redact_vertical_pairs(clean_headers)
    sensitive_cols = (
        set()
        if vertical_table
        else {
            index
            for index, header in enumerate(headers)
            if _is_sensitive_table_header(header)
        }
    )
    clean_rows: list[list[str]] = []
    for row in rows:
        sanitized_row = [sanitize_student_text(cell) for cell in row]
        if vertical_table:
            sanitized_row = _redact_vertical_pairs(sanitized_row)
        clean_row: list[str] = []
        for index, cell in enumerate(sanitized_row):
            if index in sensitive_cols:
                clean_row.append("<redacted>" if str(cell).strip() else cell)
            else:
                clean_row.append(cell)
        clean_rows.append(clean_row)
    return clean_headers, clean_rows


def sanitize_table_rows(rows: list[list[str]]) -> list[list[str]]:
    """Mask sensitive columns/labels in a table whose first row is its header row."""
    if not rows:
        return []
    vertical_rows = sum(1 for row in rows if _looks_like_vertical_pair_row(row))
    vertical_table = vertical_rows >= 2 or (
        len(rows) == 1 and vertical_rows == 1
    )
    first = rows[0]
    sensitive_cols = (
        set()
        if vertical_table
        else {
            index
            for index, header in enumerate(first)
            if _is_sensitive_table_header(header)
        }
    )
    cleaned_rows: list[list[str]] = []
    for row_index, row in enumerate(rows):
        sanitized_row = [sanitize_student_text(cell) for cell in row]
        if vertical_table:
            sanitized_row = _redact_vertical_pairs(sanitized_row)
        clean_row: list[str] = []
        for index, cell in enumerate(sanitized_row):
            if index in sensitive_cols and row_index > 0:
                clean_row.append("<redacted>" if str(cell).strip() else cell)
            else:
                clean_row.append(cell)
        cleaned_rows.append(clean_row)
    return cleaned_rows


def format_semester_code(value: Any) -> str:
    code = str(value or "").strip()
    return SEMESTER_LABELS.get(code, code)


def extract_js_json_assignment(html: str, variable: str) -> Any:
    """Extract a JSON value assigned to a JS variable (e.g. `$scope.studentTranscript = [...]`)."""
    for match in re.finditer(rf"(?<![A-Za-z0-9_]){re.escape(variable)}\s*=\s*", html):
        rest = html[match.end() :].lstrip()
        if not rest or rest[0] not in "[{":
            continue
        try:
            value, _ = json.JSONDecoder().raw_decode(rest)
        except ValueError:
            continue
        if isinstance(value, (list, dict)):
            return value
    return None


def parse_student_registration_html(html: str) -> dict[str, Any]:
    records_raw = extract_js_json_assignment(html, "registerData")
    if not isinstance(records_raw, list):
        raise AppError("urp_parse_error", "未能解析學籍註冊記錄。")
    records: list[dict[str, Any]] = []
    for item in records_raw:
        if not isinstance(item, dict):
            continue
        records.append(
            {
                "academic_year": item.get("Seme_SemeYear"),
                "semester": _clean_text(item.get("Seme_Semester"), max_chars=80),
                "program": _clean_text(item.get("Coll"), max_chars=300),
                "study_status": _clean_text(item.get("Sdrg_StudStatus"), max_chars=80),
                "enrollment_status": _clean_text(item.get("Sdrg_LiveStatus"), max_chars=80),
                "academic_status": _clean_text(item.get("Sdrg_GradStatus"), max_chars=80),
                "registration_status": _clean_text(item.get("Sdrg_RegiStatus"), max_chars=80),
                "is_latest": bool(item.get("Sdrg_NewestStatus")),
            }
        )
    return {"count": len(records), "records": records}


def parse_student_transcript_html(html: str) -> dict[str, Any]:
    transcripts_raw = extract_js_json_assignment(html, "studentTranscript")
    if not isinstance(transcripts_raw, list):
        raise AppError("urp_parse_error", "未能解析網上成績單資料。")
    limited_raw = extract_js_json_assignment(html, "surveyScoreLimitedDtoList")

    transcripts: list[dict[str, Any]] = []
    downloadable_count = 0
    for item in transcripts_raw:
        if not isinstance(item, dict):
            continue
        has_score = bool(item.get("IsScoreExist"))
        can_download = bool(item.get("CanDownloadTranscript"))
        if can_download:
            downloadable_count += 1
        if not has_score:
            status_text = "無修課資料"
        elif not can_download:
            status_text = "尚未公告"
        else:
            status_text = "可下載"
        transcripts.append(
            {
                "academic_year": item.get("SemeSemeYear"),
                "semester": _clean_text(
                    item.get("SemeSemesterInCurrentLanguage") or item.get("SemeSemester"),
                    max_chars=80,
                ),
                "program": _clean_text(item.get("Coll"), max_chars=300),
                "enrollment_status": _clean_text(item.get("SdrgLiveStatus"), max_chars=80),
                "has_score": has_score,
                "can_download_transcript": can_download,
                "download_status": status_text,
                "is_latest": bool(item.get("SdrgNewestStatus")),
                "open_date": _clean_text(item.get("OpenDate"), max_chars=80),
            }
        )

    limited_semesters: list[dict[str, Any]] = []
    if isinstance(limited_raw, list):
        for item in limited_raw:
            if isinstance(item, dict) and item.get("IsLimitedCheckScore"):
                limited_semesters.append(
                    {
                        "academic_year": item.get("SemeYear"),
                        "semester": format_semester_code(item.get("Semester")),
                    }
                )

    return {
        "transcript_count": len(transcripts),
        "downloadable_count": downloadable_count,
        "pending_survey_warning": "尚有未完成的問卷" in html,
        "score_view_limited_semesters": limited_semesters,
        "transcripts": transcripts,
    }


def parse_thesis_plan_html(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one("#content-body") or soup.select_one(".contentpanel") or soup.body
    if content is None:
        raise AppError("urp_parse_error", "未能解析論文計劃頁面。")
    text = " ".join(content.get_text(" ", strip=True).split())
    no_plan = any(
        marker in text
        for marker in ("目前暫無計畫", "暫無計畫", "暫無計劃", "暫无计划", "尚無計畫", "尚无计划")
    )
    tables: list[dict[str, Any]] = []
    if not no_plan:
        for table in content.find_all("table")[:10]:
            rows = table.find_all("tr")
            if not rows:
                continue
            raw_headers = [
                _clean_text(cell.get_text(" ", strip=True), max_chars=100)
                for cell in rows[0].find_all(["th", "td"])
            ]
            raw_rows: list[list[str]] = []
            for row in rows[1:101]:
                cells = [
                    _clean_text(cell.get_text(" ", strip=True), max_chars=300)
                    for cell in row.find_all(["th", "td"])
                ]
                if any(cells):
                    raw_rows.append(cells)
            headers, body_rows = sanitize_table_with_headers(raw_headers, raw_rows)
            if headers or body_rows:
                tables.append({"headers": headers, "rows": body_rows})

    links: list[dict[str, str]] = []
    seen_links: set[str] = set()
    for link in content.find_all("a", href=True):
        href = str(link.get("href") or "").strip()
        if "/thesisManagement/" not in href and not href.startswith("http"):
            continue
        if any(part in href for part in ("SetLanguage", "Manual", "Manual_MCU")):
            continue
        parsed = urlparse(href)
        path = parsed.path if parsed.netloc else href.split("?", 1)[0].split("#", 1)[0]
        path = sanitize_path_identifiers(path)
        if path in seen_links:
            continue
        seen_links.add(path)
        links.append(
            {
                "text": sanitize_student_text(
                    _clean_text(link.get_text(" ", strip=True), max_chars=120)
                ),
                "path": path,
            }
        )
    return {
        "has_plan": not no_plan,
        "message": "目前暫無計畫" if no_plan else "已取得論文計劃資料",
        "tables": tables,
        "links": links[:30],
    }


def _parse_thesis_categories_from_html(html: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    categories: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for link in soup.find_all("a", href=True):
        href = str(link.get("href") or "")
        if "/thesisManagement/ThesBase/SearchResult" not in href:
            continue
        parsed = urlparse(href)
        query = parse_qs(parsed.query)
        search_id = (query.get("searchId") or [""])[0]
        search_key = (query.get("searchKey") or [""])[0]
        search_type = (query.get("searchType") or [""])[0]
        if not search_id or not search_key:
            continue
        key = (search_id, search_key, search_type)
        if key in seen:
            continue
        seen.add(key)
        label_raw = " ".join(link.get_text(" ", strip=True).split())
        count_match = re.search(r"\[(\d+)\]", label_raw)
        count = int(count_match.group(1)) if count_match else None
        label = re.sub(r"\s*\[\d+\]\s*$", "", label_raw).strip()
        categories.append(
            {
                "label": label,
                "count": count,
                "search_id": search_id,
                "search_key": search_key,
                "search_type": search_type,
            }
        )
    return categories


def parse_thesis_categories_html(html: str) -> dict[str, Any]:
    categories = _parse_thesis_categories_from_html(html)
    return {"count": len(categories), "categories": categories}


def parse_thesis_search_result_html(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("#tblList")
    if table is None:
        page_text = " ".join(soup.get_text(" ", strip=True).split())
        if "對不起" in page_text or "網路問題" in page_text:
            raise AppError(
                "thesis_search_failed",
                "URP 論文庫查詢端點回傳系統錯誤，暫無法執行關鍵字查詢。",
                hint="可改用學院／學科瀏覽（faculty / subject）或直接查看論文詳情。",
            )
        raise AppError("urp_parse_error", "未能解析論文庫查詢結果。")

    table_rows = table.find_all("tr")
    if not table_rows:
        raise AppError("urp_parse_error", "論文庫查詢結果表格為空。")
    headers = [
        _clean_text(cell.get_text(" ", strip=True), max_chars=50)
        for cell in table_rows[0].find_all(["th", "td"])
    ]
    col = {name: idx for idx, name in enumerate(headers)}

    def _cell(cells: list[Any], *names: str) -> Any:
        for name in names:
            idx = col.get(name)
            if idx is not None and idx < len(cells):
                return cells[idx]
        return None

    results: list[dict[str, Any]] = []
    rows = table_rows[1:]
    for row in rows:
        cells = row.find_all("td")
        if len(cells) < 4:
            continue
        title_cell = _cell(cells, "論文題目")
        if title_cell is None:
            continue
        link = title_cell.find("a", href=True)
        href = str(link.get("href") or "") if link is not None else ""
        match = re.search(r"/TopicDetail/(\d+)", href)
        thesis_id = int(match.group(1)) if match else None
        fulltext_cell = _cell(cells, "電子全文")
        fulltext_text = _clean_text(fulltext_cell.get_text(" ", strip=True), max_chars=120) if fulltext_cell else ""
        author_cell = _cell(cells, "作者")
        advisor_cell = _cell(cells, "指導教授")
        year_cell = _cell(cells, "年度")
        degree_cell = _cell(cells, "學位")
        results.append(
            {
                "thesis_id": thesis_id,
                "title": _clean_text(title_cell.get_text(" ", strip=True), max_chars=500),
                "author": _clean_text(author_cell.get_text(" ", strip=True), max_chars=120) if author_cell else "",
                "advisor": _clean_text(advisor_cell.get_text(" ", strip=True), max_chars=120) if advisor_cell else "",
                "year": _clean_text(year_cell.get_text(" ", strip=True), max_chars=20) if year_cell else "",
                "degree": _clean_text(degree_cell.get_text(" ", strip=True), max_chars=40) if degree_cell else "",
                "fulltext_status": fulltext_text,
            }
        )
    return {"total_results": len(results), "results": results}


def parse_thesis_detail_html(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    container = soup.select_one(".rwdtable.topic") or soup.select_one(".panel-body")
    if container is None:
        raise AppError("urp_parse_error", "未能解析論文詳情頁面。")
    parsed: dict[str, Any] = {}
    for row in container.select(".tr"):
        label_el = row.select_one(".th label") or row.select_one(".th")
        value_el = row.select_one(".td")
        if label_el is None or value_el is None:
            continue
        label = " ".join(label_el.get_text(" ", strip=True).split())
        key = THESIS_DETAIL_FIELD_MAP.get(label)
        if key is None:
            continue
        raw_value = value_el.get_text(" ", strip=True)
        if key in {"abstract_cn", "abstract_en"}:
            parsed[key] = _clean_text(raw_value, max_chars=12000)
        else:
            parsed[key] = _clean_text(raw_value, max_chars=1000)
    if not parsed:
        raise AppError("urp_parse_error", "論文詳情頁面缺少可解析欄位。")
    parsed["trust"] = "external"
    return parsed


def parse_graduation_status(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        status = str(payload.get("status") or payload.get("Status") or "").strip()
    else:
        status = str(payload or "").strip().strip('"')
    messages = {
        "graduated": "可下載畢業文件",
        "notGraduated": "僅開放畢業學生下載",
        "outOfThreshold": "此功能不適用",
    }
    return {
        "status": status,
        "eligible": status == "graduated",
        "message": messages.get(status, ""),
    }


def parse_graduation_documents(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        raise AppError("unexpected_upstream_schema", "URP 畢業文件清單格式異常。")
    documents: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        document_id = str(item.get("Para_PhsiName") or "").strip()
        if not document_id:
            continue
        documents.append(
            {
                "document_id": document_id,
                "name": _clean_text(item.get("Para_DispName"), max_chars=120),
                "name_en": _clean_text(item.get("Para_DispNameInEnglish"), max_chars=160),
                "iso": _clean_text(item.get("Para_ISO"), max_chars=20),
            }
        )
    return scrub_sensitive_fields(documents)


def _sanitize_survey_plan(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {}
    output: dict[str, Any] = {}
    mapping = (
        ("id", "plan_id"),
        ("name", "name"),
        ("academicYear", "academic_year"),
        ("startDatetime", "start_at"),
        ("endDatetime", "end_at"),
        ("planStatus", "status"),
        ("isExpired", "is_expired"),
        ("surveyId", "survey_id"),
        ("targetId", "target_id"),
    )
    for source, target in mapping:
        if source in item:
            value = item[source]
            output[target] = _clean_text(value, max_chars=300) if isinstance(value, str) else value
    targets = item.get("targets")
    if isinstance(targets, dict):
        output["target"] = {
            "target_id": scrub_sensitive_fields(targets.get("targetId")),
            "name": _clean_text(targets.get("name"), max_chars=200),
        }
    elif isinstance(targets, list):
        output["targets"] = [
            {
                "target_id": scrub_sensitive_fields(target.get("targetId")),
                "name": _clean_text(target.get("name"), max_chars=200),
            }
            for target in targets[:20]
            if isinstance(target, dict)
        ]
    return scrub_sensitive_fields(output)


def parse_survey_plans(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, dict):
        error_present = bool(payload.get("error"))
        success_flag = payload.get("success", payload.get("ok"))
        if success_flag is False or (
            isinstance(success_flag, str)
            and success_flag.strip().lower() in {"false", "0", "no", "n"}
        ):
            error_present = True
        for key in ("code", "status", "statusCode", "httpStatus"):
            if key not in payload:
                continue
            value = payload.get(key)
            if isinstance(value, bool):
                if value is False:
                    error_present = True
                continue
            if isinstance(value, (int, float)):
                if not (value == 0 or 200 <= value < 300):
                    error_present = True
                continue
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"ok", "success", "succeeded", "true"}:
                    continue
                if lowered.lstrip("-").isdigit():
                    numeric = int(lowered)
                    if not (numeric == 0 or 200 <= numeric < 300):
                        error_present = True
                elif lowered:
                    error_present = True
        if error_present:
            raise AppError("urp_parse_error", "URP 問卷端點回傳錯誤資料，無法確認問卷狀態。")
        list_value = next(
            (
                payload.get(key)
                for key in ("items", "plans", "data")
                if isinstance(payload.get(key), list)
            ),
            None,
        )
        if list_value is not None:
            items = list_value
        elif any(key in payload for key in ("items", "plans", "data")):
            raise AppError("urp_parse_error", "URP 問卷端點回傳格式異常，無法確認問卷狀態。")
        elif any(key in payload for key in ("error", "message", "detail", "status", "code")):
            raise AppError("urp_parse_error", "URP 問卷端點回傳錯誤資料，無法確認問卷狀態。")
        else:
            items = []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    if not isinstance(items, list):
        return []
    return [plan for plan in (_sanitize_survey_plan(item) for item in items) if plan]


def parse_course_selection_step(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AppError("unexpected_upstream_schema", "URP 選課階段資料格式異常。")
    raw_targets = payload.get("ScasStepTargetDtos")
    targets: list[dict[str, Any]] = []
    if isinstance(raw_targets, list):
        for item in raw_targets[:100]:
            if not isinstance(item, dict):
                continue
            targets.append(
                {
                    "target_name": _clean_text(item.get("TargetName"), max_chars=500),
                    "grade": _clean_text(item.get("SemeGrade"), max_chars=80),
                    "start_time": _clean_text(item.get("StartDate"), max_chars=80),
                    "end_time": _clean_text(item.get("EndDate"), max_chars=80),
                    "daily_start_time": scrub_sensitive_fields(item.get("DailyStartTime")),
                    "daily_end_time": scrub_sensitive_fields(item.get("DailyEndTime")),
                    "status": _clean_text(item.get("Status"), max_chars=80),
                    "is_display": bool(item.get("IsDisplay")),
                }
            )
    enter_type = str(payload.get("StepEnterType") or "").strip()
    return {
        "academic_year": payload.get("SemeYear"),
        "semester": format_semester_code(payload.get("SemeSter")),
        "semester_code": str(payload.get("SemeSter") or ""),
        "selection_id": payload.get("ScasNo"),
        "step_no": payload.get("StepNo"),
        "selection_title": _clean_text(payload.get("ScasTitle"), max_chars=300),
        "step_title": _clean_text(payload.get("StepTitle"), max_chars=300),
        "step_status": _clean_text(payload.get("StepStatus"), max_chars=40),
        "enter_type": enter_type,
        "enter_type_label": COURSE_SELECTION_ENTER_TYPE_LABELS.get(enter_type, enter_type),
        "start_time": _clean_text(payload.get("StepStartDate"), max_chars=80),
        "end_time": _clean_text(payload.get("StepEndDate"), max_chars=80),
        "is_in_selection_step": bool(payload.get("IsInClassSelectStep")),
        "user_time_limit_minutes": scrub_sensitive_fields(payload.get("UserTime")),
        "user_limit": scrub_sensitive_fields(payload.get("UserLimit")),
        "selection_announcement": _clean_text(payload.get("ScasAnnouncement"), max_chars=8000),
        "step_announcement": _clean_text(payload.get("StepAnnouncement"), max_chars=8000),
        "targets": targets,
        "trust": "external",
    }
