"""URP academic records, course selection, study map, tuition bills, and teacher tutoring."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import URP_HOST
from .errors import AppError
from .http_client import is_login_redirect_url
from .privacy import scrub_sensitive_fields
from .urp_academic import (
    CLASS_SELECT_STEP_URL,
    parse_course_selection_step,
    sanitize_student_text,
    sanitize_table_rows,
)
from .urp_base import UrpBaseClient, extract_js_json_value
from .urp_timetable import (
    extract_aspnet_form_state,
    normalize_academic_year,
    normalize_semester_code,
    option_value,
)

FLOAT_RE = re.compile(r"^\d+(?:\.\d+)?$")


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
                    or "尚無成績" in grade_clean
                    or "暂无成绩" in grade_clean
                )

                total_courses += 1
                if cr is not None:
                    total_credits += cr
                    sem_credits += cr
                    if gpa is not None:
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


def parse_course_selection_html(html: str) -> dict[str, Any]:
    """Parse URP `StudentClassList` (#tblStepResultList), stripping student ID and name."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("#tblStepResultList")
    if table is None:
        raise AppError("urp_parse_error", "未能解析選科小表表格（#tblStepResultList）。")

    rows = table.find_all("tr")
    program_grade = ""
    printed_date = ""
    if rows:
        meta_text = " ".join(rows[0].get_text(" ", strip=True).split())
        prog_match = re.search(r"系級[:：]\s*(.+?)(?=\s*列印日期[:：]|$)", meta_text)
        date_match = re.search(r"列印日期[:：]\s*(.+)$", meta_text)
        if prog_match:
            program_grade = prog_match.group(1).strip()
        if date_match:
            printed_date = date_match.group(1).strip()

    courses: list[dict[str, Any]] = []
    total_credits = 0.0
    for row in rows[1:]:
        cells = [" ".join(c.get_text(" ", strip=True).split()) for c in row.find_all(["th", "td"])]
        if len(cells) < 7 or cells[0] == "No." or "科目名稱" in cells[1]:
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


def parse_study_map_html(html: str) -> dict[str, Any]:
    """Parse URP `/CollegeIntroduce/StudyMap` without exposing student name in `<title>`."""
    soup = BeautifulSoup(html, "html.parser")
    content = soup.select_one("#content") or soup.body
    text = " ".join(content.get_text(" ", strip=True).split()) if content else ""
    label_el = content.find("label") if content else None
    program_name = (
        sanitize_student_text(" ".join(label_el.get_text(" ", strip=True).split()))
        if label_el
        else ""
    )

    unpublished = "尚未發佈" in text or "尚未发布" in text
    tables_data: list[list[list[str]]] = []
    if not unpublished and content is not None:
        for tbl in content.find_all("table")[:10]:
            raw_rows: list[list[str]] = []
            for tr in tbl.find_all("tr"):
                cells = [
                    " ".join(c.get_text(" ", strip=True).split())
                    for c in tr.find_all(["th", "td"])
                ]
                if any(cells):
                    raw_rows.append(cells)
            if not raw_rows:
                continue
            rows_out = sanitize_table_rows(raw_rows)
            if rows_out:
                tables_data.append(rows_out)

    return {
        "program_name": program_name,
        "published": not unpublished,
        "message": "培養方案尚未發佈" if unpublished else "已取得培養方案內容",
        "tables": tables_data,
    }


def parse_tuition_bills_html(html: str) -> dict[str, Any]:
    """Parse URP `PaymentUpload.aspx` bill items and uploaded receipt records."""
    soup = BeautifulSoup(html, "html.parser")
    year_opt = soup.select_one("#ContentPlaceHolder1_ddlYear_ddlYears option[selected]")
    sem_opt = soup.select_one("#ContentPlaceHolder1_ddlSeme option[selected]")

    bills: list[dict[str, str]] = []
    bill_tbl = soup.select_one("#ContentPlaceHolder1_gvwBillItemList")
    if bill_tbl is not None:
        for tr in bill_tbl.find_all("tr")[1:]:
            cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["th", "td"])]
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
    file_tbl = soup.select_one("#ContentPlaceHolder1_gvwFileList")
    if file_tbl is not None:
        for tr in file_tbl.find_all("tr")[1:]:
            cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["th", "td"])]
            if len(cells) >= 2 and any(cells[:2]):
                uploads.append({"uploaded_date": cells[0], "filename": cells[1]})

    return {
        "academic_year": option_value(year_opt),
        "semester_code": option_value(sem_opt),
        "semester_label": sem_opt.get_text(" ", strip=True) if sem_opt else "",
        "bill_count": len(bills),
        "bills": bills,
        "uploaded_receipt_count": len(uploads),
        "uploaded_receipts": uploads,
    }


def _extract_scope_json(html: str, var_name: str, default: Any) -> Any:
    return extract_js_json_value(html, rf"\$scope\.{re.escape(var_name)}\s*=\s*", default)


def extract_sir_schedule_bootstrap(html: str) -> dict[str, Any]:
    """Extract embedded defaults from `/SirSchedule/Student/SirScheduleSearch`."""
    seme_year_raw = _extract_scope_json(html, "SemeYear", "")
    semester_info = _extract_scope_json(html, "Semester", {})
    week_days = _extract_scope_json(html, "WeekDays", [])
    all_depts = _extract_scope_json(html, "AllDepts", [])
    return {
        "seme_year": str(seme_year_raw) if seme_year_raw != "" else "",
        "semester": semester_info if isinstance(semester_info, dict) else {},
        "week_days": week_days if isinstance(week_days, list) else [],
        "departments": all_depts if isinstance(all_depts, list) else [],
    }


class UrpRecordsMixin(UrpBaseClient):
    """Grades, course selection, study map, tuition bills, and teacher office-hours endpoints."""

    def get_academic_records(self) -> dict[str, Any]:
        with self._session_client() as client:
            resp = self._open_campus_app(client, ("歷年成績", "academic record"))
        parsed = parse_academic_records_html(resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}{resp.url.path}",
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
            "source_url": f"https://{URP_HOST}{resp.url.path}",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def get_tuition_bills(self, *, academic_year: str = "", semester: str = "") -> dict[str, Any]:
        target_year = normalize_academic_year(academic_year)
        sem_norm = normalize_semester_code(semester)
        target_sem = "10" if sem_norm == "10:10" else ("20" if sem_norm == "10:20" else "")
        target_sem_key = sem_norm

        with self._session_client() as client:
            resp = self._open_campus_app(client, ("繳費專區", "tuition"))
            soup = BeautifulSoup(resp.text, "html.parser")
            form_data = extract_aspnet_form_state(soup)
            year_select = None
            sem_select = None
            for select in soup.find_all("select"):
                hay = f"{select.get('id') or ''} {select.get('name') or ''}".lower()
                if year_select is None and "ddlyear" in hay:
                    year_select = select
                if sem_select is None and "ddlseme" in hay:
                    sem_select = select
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
                year_options = year_select.find_all("option") if year_select is not None else []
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
            if target_sem:
                sem_options = sem_select.find_all("option") if sem_select is not None else []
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
            form_data["ctl00$ContentPlaceHolder1$btnQry"] = "查詢"
            query_url = str(resp.url)
            self._ensure_allowed_host(query_url)
            try:
                post_resp = self._request_post(client, query_url, data=form_data)
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
            if 300 <= post_resp.status_code < 400:
                location = post_resp.headers.get("location", "")
                if not location:
                    raise AppError(
                        "needs_browser_sso",
                        "查詢繳費專區時收到登入重新導向，URP 會話可能已過期。",
                        hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                    )
                next_url = urljoin(query_url, location)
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

        parsed = parse_tuition_bills_html(post_resp.text)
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
            "source_url": f"https://{URP_HOST}{post_resp.url.path}",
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

        with self._session_client() as client:
            page_resp = self._open_campus_app(client, ("教師輔導時間查詢", "tutoring"))
            boot = extract_sir_schedule_bootstrap(page_resp.text)
            week_days = boot["week_days"]
            default_mon = week_days[0].get("Date", "") if week_days else ""
            default_fri = week_days[-1].get("Date", "") if week_days else ""
            seme_code = str(boot["semester"].get("Semester") or "10")
            seme_year = boot["seme_year"] or "2026"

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
                "mondayDate": monday_date.strip() or default_mon,
                "fridayDate": friday_date.strip() or default_fri,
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

        raw_sirs = payload.get("Sirs", []) if isinstance(payload, dict) else []
        raw_periods = payload.get("TimePeriods", []) if isinstance(payload, dict) else []
        sirs = scrub_sensitive_fields(raw_sirs) if isinstance(raw_sirs, list) else []
        periods = scrub_sensitive_fields(raw_periods) if isinstance(raw_periods, list) else []
        return {
            "ok": True,
            "source_url": api_url,
            "fetched_at": datetime.now(UTC).isoformat(),
            "academic_year": seme_year,
            "semester": scrub_sensitive_fields(boot["semester"]),
            "scope": scope,
            "week_days": scrub_sensitive_fields(week_days),
            "departments": scrub_sensitive_fields(boot["departments"]),
            "teacher_count": len(sirs),
            "teachers": sirs,
            "time_periods": periods,
        }
