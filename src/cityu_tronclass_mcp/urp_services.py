"""CityU Macau URP student portal parsers and client."""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import URP_HOST
from .errors import AppError
from .privacy import scrub_sensitive_fields
from .urp_academic import (
    CLASS_SELECT_STEP_URL,
    EDURP_APP_CENTER_URL,
    EDURP_APP_URL_TEMPLATE,
    EDURP_BASE_URL,
    EDURP_LOGIN_URL,
    STUDENT_DATA_BASE_URL,
    SURVEY_MANAGEMENT_API_URL,
    SURVEY_SERVICE_API_URL,
    THESIS_BASE_URL,
    parse_course_selection_step,
    parse_graduation_documents,
    parse_graduation_status,
    parse_student_registration_html,
    parse_student_transcript_html,
    parse_survey_plans,
    parse_thesis_categories_html,
    parse_thesis_detail_html,
    parse_thesis_plan_html,
    parse_thesis_search_result_html,
)
from .urp_base import UrpBaseClient
from .urp_rooms import (
    WEEKDAY_LABELS,
    RoomBookingConfig,
    RoomCampus,
    build_room_availability,
    build_room_booking_payload,
    build_venue_string,
    extract_booking_error_message,
    format_minutes,
    normalize_purpose,
    normalize_room_identifier,
    parse_booking_date,
    parse_room_booking_config,
    parse_room_workflow_form,
    parse_single_day_room_timetable,
    parse_time_to_minutes,
    parse_workflow_room_templates,
    resolve_room_campus,
    rooms_for_campus,
    subtract_intervals,
)
from .urp_timetable import extract_aspnet_form_state, normalize_academic_year, normalize_semester_code
from .urp_workflows import (
    parse_my_workflow_applications,
    parse_workflow_template_fields,
    parse_workflow_templates,
)
from .vault import SessionVault

FLOAT_RE = re.compile(r"^\d+(?:\.\d+)?$")
ROOM_CONFIG_URL = f"https://{URP_HOST}/RoomManagement/Reports/Room/customizedroomrental"
ROOM_TIMETABLE_URL = f"https://{URP_HOST}/RoomManagement/WebPage/RoomListForForm.aspx?id=DiscussionRoom"
ROOM_AVAILABLE_URL = f"https://{URP_HOST}/RoomManagement/Reports/Room/GetAvailableRoom"
WORKFLOW_LIST_URL = f"https://{URP_HOST}/urp/ican/workflow"
WORKFLOW_NEW_URL = f"https://{URP_HOST}/urp/ican/workflow/new"
WORKFLOW_MY_URL = f"https://{URP_HOST}/urp/ican/workflow/my"


def _to_float_or_none(value: str) -> float | None:
    cleaned = value.strip()
    if not cleaned or not FLOAT_RE.match(cleaned):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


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

    for tr in outer.find_all("tr", recursive=False):
        inner = tr.select_one("table.inner")
        if inner is not None:
            sem_courses: list[dict[str, Any]] = []
            sem_credits = 0.0
            sem_graded_credits = 0.0
            sem_gpa_sum = 0.0

            for row in inner.find_all("tr"):
                cells = [" ".join(c.get_text(" ", strip=True).split()) for c in row.find_all(["th", "td"])]
                if len(cells) < 6:
                    continue
                if cells[0] == "科目代碼":
                    continue
                code, name, ctype, cr_raw, grade = cells[0], cells[1], cells[2], cells[3], cells[4]
                gpa_raw = cells[5]
                remark = cells[6] if len(cells) > 6 else ""

                cr = _to_float_or_none(cr_raw)
                gpa = _to_float_or_none(gpa_raw)
                is_pending = "尚無成績" in grade or "暂无成绩" in grade or gpa is None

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

        direct_cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["th", "td"], recursive=False)]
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
    program_name = " ".join(label_el.get_text(" ", strip=True).split()) if label_el else ""

    unpublished = "尚未發佈" in text or "尚未发布" in text
    tables_data: list[list[list[str]]] = []
    if not unpublished and content is not None:
        for tbl in content.find_all("table")[:10]:
            rows_out: list[list[str]] = []
            for tr in tbl.find_all("tr"):
                cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["th", "td"])]
                if any(cells):
                    rows_out.append(cells)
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
        "academic_year": str(year_opt["value"]) if year_opt else "",
        "semester_code": str(sem_opt["value"]) if sem_opt else "",
        "semester_label": sem_opt.get_text(" ", strip=True) if sem_opt else "",
        "bill_count": len(bills),
        "bills": bills,
        "uploaded_receipt_count": len(uploads),
        "uploaded_receipts": uploads,
    }


def _extract_js_json(html: str, var_name: str, default: Any) -> Any:
    match = re.search(rf"\$scope\.{re.escape(var_name)}\s*=\s*([^;\r\n]+);", html)
    if not match:
        return default
    try:
        return json.loads(match.group(1))
    except ValueError:
        return default


def extract_sir_schedule_bootstrap(html: str) -> dict[str, Any]:
    """Extract embedded defaults from `/SirSchedule/Student/SirScheduleSearch`."""
    seme_year_raw = _extract_js_json(html, "SemeYear", "")
    semester_info = _extract_js_json(html, "Semester", {})
    week_days = _extract_js_json(html, "WeekDays", [])
    all_depts = _extract_js_json(html, "AllDepts", [])
    return {
        "seme_year": str(seme_year_raw) if seme_year_raw != "" else "",
        "semester": semester_info if isinstance(semester_info, dict) else {},
        "week_days": week_days if isinstance(week_days, list) else [],
        "departments": all_depts if isinstance(all_depts, list) else [],
    }


class UrpServicesClient(UrpBaseClient):
    """Client for CityU Macau URP student portal services and room booking."""

    def __init__(
        self,
        vault: SessionVault | None = None,
        *,
        timeout: float = 20.0,
        rpm: int | None = None,
        transport: Any = None,
        tronclass: Any = None,
        rate_limiter: Any = None,
        circuit_breaker: Any = None,
    ) -> None:
        super().__init__(
            vault,
            timeout=timeout,
            rpm=rpm,
            transport=transport,
            tronclass=tronclass,
            rate_limiter=rate_limiter,
            circuit_breaker=circuit_breaker,
        )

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

        with self._session_client() as client:
            resp = self._open_campus_app(client, ("繳費專區", "tuition"))
            soup = BeautifulSoup(resp.text, "html.parser")
            form_data = extract_aspnet_form_state(soup)
            if target_year:
                form_data["ctl00$ContentPlaceHolder1$ddlYear$ddlYears"] = target_year
            if target_sem:
                form_data["ctl00$ContentPlaceHolder1$ddlSeme"] = target_sem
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
                    raise AppError("urp_fetch_failed", "查詢繳費專區時收到缺少目標的重新導向。")
                next_url = urljoin(query_url, location)
                if self._looks_like_login_response(post_resp) or "/login" in urlparse(next_url).path.lower():
                    raise AppError(
                        "needs_browser_sso",
                        "URP 繳費專區會話已過期。",
                        hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                    )
                post_resp = self._follow_urp_url(client, next_url)
            if post_resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"查詢繳費專區失敗（HTTP {post_resp.status_code}）。")
            if self._looks_like_login_response(post_resp):
                raise AppError(
                    "needs_browser_sso",
                    "URP 繳費專區回傳登入頁面。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )

        parsed = parse_tuition_bills_html(post_resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}{post_resp.url.path}",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def _fetch_room_config(self, client: httpx.Client, campus: RoomCampus) -> RoomBookingConfig:
        resp = self._follow_urp_url(client, f"{ROOM_CONFIG_URL}?category={campus.category}")
        return parse_room_booking_config(resp.text, campus)

    def _fetch_room_timetable(self, client: httpx.Client, day: date) -> list[dict[str, Any]]:
        page = self._follow_urp_url(client, ROOM_TIMETABLE_URL)
        soup = BeautifulSoup(page.text, "html.parser")
        form_data = extract_aspnet_form_state(soup)
        form_data["ctl00$ContentPlaceHolder1$Date$txtDate"] = day.strftime("%d/%m/%Y")
        form_data["ctl00$ContentPlaceHolder1$ucBuildSelector$DDLBuliding"] = "SR"
        form_data["ctl00$ContentPlaceHolder1$btnSubmit"] = "查詢"
        page_url = str(page.url)
        try:
            resp = self._request_post(
                client,
                page_url,
                data=form_data,
                headers={
                    "Referer": page_url,
                    "Origin": f"https://{URP_HOST}",
                },
            )
        except httpx.HTTPError as exc:
            raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
        if 300 <= resp.status_code < 400:
            location = resp.headers.get("location", "")
            if not location:
                raise AppError("urp_fetch_failed", f"讀取研討室時刻表失敗（HTTP {resp.status_code}）。")
            next_url = urljoin(page_url, location)
            if "/login" in urlparse(next_url).path.lower():
                raise AppError(
                    "needs_browser_sso",
                    "URP 會話已進入登入流程，無法讀取研討室時刻表。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            resp = self._follow_urp_url(client, next_url)
        if resp.status_code >= 400:
            raise AppError("urp_fetch_failed", f"讀取研討室時刻表失敗（HTTP {resp.status_code}）。")
        return parse_single_day_room_timetable(resp.text)

    def get_seminar_room_availability(
        self,
        campus: str,
        date: str,
        start_time: str = "",
        end_time: str = "",
    ) -> dict[str, Any]:
        """List campuses' seminar rooms, busy/free slots, and availability for a requested slot."""
        campus_info = resolve_room_campus(campus)
        day = parse_booking_date(date)

        start_raw = str(start_time or "").strip()
        end_raw = str(end_time or "").strip()
        if bool(start_raw) != bool(end_raw):
            raise AppError(
                "invalid_time_range",
                "請同時提供 start_time 與 end_time，或兩者都留空。",
            )
        requested_start = parse_time_to_minutes(start_raw) if start_raw else None
        requested_end = parse_time_to_minutes(end_raw) if end_raw else None
        if requested_start is not None and requested_end is not None and requested_end <= requested_start:
            raise AppError("invalid_time_range", "結束時間必須晚於開始時間。")

        with self._session_client() as client:
            config = self._fetch_room_config(client, campus_info)
            in_window = config.is_in_booking_window(day)
            open_windows = config.open_windows_for(day)
            weekday = day.isoweekday()
            base_result: dict[str, Any] = {
                "ok": True,
                "fetched_at": datetime.now(UTC).isoformat(),
                "campus": campus_info.key,
                "campus_label": campus_info.label,
                "floor_name": config.floor_name,
                "category": campus_info.category,
                "date": day.isoformat(),
                "weekday": weekday,
                "weekday_label": WEEKDAY_LABELS.get(weekday, ""),
                "in_booking_window": in_window,
                "booking_window": {
                    "start_date": config.booking_start.isoformat(),
                    "end_date": config.booking_end.isoformat(),
                },
                "open": bool(open_windows),
                "open_windows": [
                    {"start": format_minutes(start), "end": format_minutes(end)}
                    for start, end in open_windows
                ],
                "reservation_rules": {
                    "min_duration_minutes": config.min_duration_minutes,
                    "max_duration_minutes": config.max_duration_minutes,
                    "time_step_minutes": 10,
                    "rent_once_in_same_day_room_ids": list(config.rent_once_room_ids),
                },
                "requested_slot": None,
                "available_rooms": None,
                "rooms": [],
            }
            if not in_window:
                base_result["message"] = (
                    f"所選日期不在目前可預約範圍（{config.booking_start.isoformat()} 至 "
                    f"{config.booking_end.isoformat()}）。"
                )
                return base_result
            if not open_windows:
                base_result["message"] = "該校區研討室當日不開放預約。"
                return base_result

            parsed_rooms = self._fetch_room_timetable(client, day)

        slot_valid_for_rules = True
        slot_message = ""
        requested_slot_info: dict[str, Any] | None = None
        if requested_start is not None and requested_end is not None:
            duration = requested_end - requested_start
            if not any(
                open_start <= requested_start and requested_end <= open_end
                for open_start, open_end in open_windows
            ):
                slot_valid_for_rules = False
                open_text = "、".join(
                    f"{format_minutes(start)}-{format_minutes(end)}"
                    for start, end in open_windows
                )
                slot_message = f"所選時段不在開放預約時段內（{open_text}）。"
            elif duration < config.min_duration_minutes or duration > config.max_duration_minutes:
                slot_valid_for_rules = False
                slot_message = (
                    f"單筆租借時長需介於 {config.min_duration_minutes}～"
                    f"{config.max_duration_minutes} 分鐘（目前為 {duration} 分鐘）。"
                )

            requested_slot_info = {
                "start": format_minutes(requested_start),
                "end": format_minutes(requested_end),
                "duration_minutes": duration,
                "bookable_within_rules": slot_valid_for_rules,
            }

        availability = build_room_availability(
            config,
            day,
            parsed_rooms,
            requested_start=requested_start if slot_valid_for_rules else None,
            requested_end=requested_end if slot_valid_for_rules else None,
        )
        base_result.update(availability)
        if requested_slot_info is not None:
            if not slot_valid_for_rules:
                base_result["requested_slot"] = requested_slot_info
                base_result["available_rooms"] = []
                base_result["message"] = slot_message
            else:
                base_result["requested_slot"] = requested_slot_info
                available_count = len(base_result.get("available_rooms") or [])
                base_result["message"] = (
                    f"該時段有 {available_count} 間可用研討室。"
                    if available_count
                    else "該時段暫無可用研討室。"
                )
        else:
            base_result["message"] = "已列出當日各研討室可預約的空閒時段。"
        return base_result

    def book_seminar_room(
        self,
        campus: str,
        date: str,
        start_time: str,
        end_time: str,
        room_id: str,
        purpose: str = "自習",
        *,
        submit: bool = True,
    ) -> dict[str, Any]:
        """Submit a seminar room booking through URP `服務申請` (explicit user request only)."""
        campus_info = resolve_room_campus(campus)
        day = parse_booking_date(date)
        start_minutes = parse_time_to_minutes(start_time)
        end_minutes = parse_time_to_minutes(end_time)
        if end_minutes <= start_minutes:
            raise AppError("invalid_time_range", "結束時間必須晚於開始時間。")
        if start_minutes % 10 != 0 or end_minutes % 10 != 0:
            raise AppError(
                "invalid_time_range",
                "研討室預約時間必須以 10 分鐘為步長（例如 10:00、10:10）。",
            )
        purpose_value = normalize_purpose(purpose)
        normalized_room_id = normalize_room_identifier(room_id)
        if not normalized_room_id:
            raise AppError("invalid_room", "請提供要預約的研討室房間編號。")

        with self._session_client() as client:
            config = self._fetch_room_config(client, campus_info)
            if not config.is_in_booking_window(day):
                raise AppError(
                    "date_not_bookable",
                    f"所選日期不在目前可預約範圍（{config.booking_start.isoformat()} 至 "
                    f"{config.booking_end.isoformat()}）。",
                )
            open_windows = config.open_windows_for(day)
            if not open_windows:
                raise AppError("date_not_bookable", "該校區研討室當日不開放預約。")
            duration = end_minutes - start_minutes
            if duration < config.min_duration_minutes or duration > config.max_duration_minutes:
                raise AppError(
                    "invalid_time_range",
                    f"單筆租借時長需介於 {config.min_duration_minutes}～"
                    f"{config.max_duration_minutes} 分鐘（目前為 {duration} 分鐘）。",
                )
            if not any(
                open_start <= start_minutes and end_minutes <= open_end
                for open_start, open_end in open_windows
            ):
                open_text = "、".join(
                    f"{format_minutes(start)}-{format_minutes(end)}"
                    for start, end in open_windows
                )
                raise AppError(
                    "outside_open_hours",
                    f"所選時段不在開放預約時段內（{open_text}）。",
                )

            parsed_rooms = self._fetch_room_timetable(client, day)
            campus_rooms = rooms_for_campus(parsed_rooms, campus_info)
            matched_room = next(
                (
                    room
                    for room in campus_rooms
                    if normalize_room_identifier(str(room.get("room_id") or "")) == normalized_room_id
                ),
                None,
            )
            if matched_room is None:
                raise AppError(
                    "room_not_found",
                    f"在 {campus_info.label} 找不到房間：{room_id}",
                    hint="請先呼叫 get_seminar_room_availability 查詢可用房間與空閒時段。",
                )
            free_intervals = subtract_intervals(
                open_windows,
                list(matched_room.get("busy_intervals") or []),
            )
            if not any(
                start <= start_minutes and end_minutes <= end
                for start, end in free_intervals
            ):
                free_text = "、".join(
                    f"{format_minutes(start)}-{format_minutes(end)}"
                    for start, end in free_intervals
                    if end - start >= config.min_duration_minutes
                )
                raise AppError(
                    "room_unavailable",
                    f"{matched_room.get('room_name')} 在 {day.isoformat()} "
                    f"{format_minutes(start_minutes)}-{format_minutes(end_minutes)} 已不可預約"
                    + (f"；當日其餘空閒時段：{free_text}。" if free_text else "。"),
                )

            params = [
                ("StartHours", f"{start_minutes // 60:02d}"),
                ("StartMinutes", f"{start_minutes % 60:02d}"),
                ("EndHours", f"{end_minutes // 60:02d}"),
                ("EndMinutes", f"{end_minutes % 60:02d}"),
                ("StartDate", f"{day.isoformat()}T00:00:00.000"),
                ("EndDate", f"{day.isoformat()}T00:00:00.000"),
                ("UseClass", "00"),
                ("ActuFunction", "21"),
                ("BuildingId", "SR"),
                ("LevelId", campus_info.level_id),
                ("DaysOfWeek", str(day.isoweekday() % 7)),
                ("RoomLimitIds", ""),
            ]
            try:
                avail_resp = self._request_get(client, ROOM_AVAILABLE_URL, params=params)
            except httpx.HTTPError as exc:
                raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
            if 300 <= avail_resp.status_code < 400:
                location = avail_resp.headers.get("location", "")
                if not location:
                    raise AppError(
                        "urp_fetch_failed",
                        f"確認研討室即時可用狀態失敗（HTTP {avail_resp.status_code}）。",
                    )
                next_url = urljoin(ROOM_AVAILABLE_URL, location)
                if "/login" in urlparse(next_url).path.lower():
                    raise AppError(
                        "needs_browser_sso",
                        "URP 會話已進入登入流程，無法確認研討室狀態。",
                        hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                    )
                avail_resp = self._follow_urp_url(client, next_url)
            if avail_resp.status_code >= 400:
                raise AppError(
                    "urp_fetch_failed",
                    f"確認研討室即時可用狀態失敗（HTTP {avail_resp.status_code}）。",
                )
            try:
                avail_payload = avail_resp.json()
            except ValueError as exc:
                raise AppError("urp_parse_error", "URP 回傳的研討室可用狀態格式異常。") from exc
            if not isinstance(avail_payload, list):
                raise AppError("unexpected_upstream_schema", "URP 研討室可用狀態缺少陣列。")
            api_room = next(
                (
                    item
                    for item in avail_payload
                    if isinstance(item, dict)
                    and normalize_room_identifier(str(item.get("RoomId") or ""))
                    == normalized_room_id
                ),
                None,
            )
            if api_room is None:
                raise AppError(
                    "room_unavailable",
                    f"{matched_room.get('room_name')} 在指定時段已不可預約（可能剛被他人預約）。",
                    hint="請重新呼叫 get_seminar_room_availability 查詢最新空閒時段。",
                )
            api_room_id = str(api_room.get("RoomId") or "").strip()
            api_room_name = str(api_room.get("RoomName") or matched_room.get("room_name") or "").strip()
            if not api_room_id or not api_room_name:
                raise AppError("unexpected_upstream_schema", "URP 回傳的研討室資料不完整。")
            venue = build_venue_string(
                config,
                day,
                start_minutes,
                end_minutes,
                api_room_id,
                api_room_name,
            )

            list_resp = self._follow_urp_url(client, WORKFLOW_LIST_URL)
            templates = parse_workflow_room_templates(list_resp.text)
            template_id = templates.get(campus_info.key) or campus_info.template_id
            form_url = f"{WORKFLOW_NEW_URL}?templateId={template_id}"
            form_resp = self._follow_urp_url(client, form_url)
            form_info = parse_room_workflow_form(form_resp.text)
            if str(form_info.get("metadata_id") or "") != str(template_id):
                raise AppError(
                    "urp_template_mismatch",
                    "URP 研討室借用表單版本與預期不一致，已中止提交。",
                )
            payload = build_room_booking_payload(
                form_info,
                campus=campus_info,
                venue=venue,
                purpose=purpose_value,
            )
            capacity = api_room.get("MaxCapacity")
            try:
                capacity_value = int(capacity) if capacity is not None else matched_room.get("capacity")
            except (TypeError, ValueError):
                capacity_value = matched_room.get("capacity")
            if not submit:
                return {
                    "ok": True,
                    "status": "preview",
                    "message": (
                        "已核對研討室即時可用狀態與表單內容，尚未提交；"
                        "請向使用者確認後再提供確認令牌提交。"
                    ),
                    "campus": campus_info.key,
                    "campus_label": campus_info.label,
                    "floor_name": config.floor_name,
                    "date": day.isoformat(),
                    "weekday_label": WEEKDAY_LABELS.get(day.isoweekday(), ""),
                    "start_time": format_minutes(start_minutes),
                    "end_time": format_minutes(end_minutes),
                    "duration_minutes": end_minutes - start_minutes,
                    "room_id": api_room_id,
                    "room_name": api_room_name,
                    "capacity": capacity_value,
                    "purpose": purpose_value,
                    "venue_description": venue,
                    "approval_required": True,
                    "submitted": False,
                }

            headers = {
                "X-Requested-With": "XMLHttpRequest",
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "Referer": form_url,
                "Origin": f"https://{URP_HOST}",
            }
            try:
                post_resp = self._request_post_once(
                    client,
                    WORKFLOW_NEW_URL,
                    data=payload,
                    headers=headers,
                )
            except httpx.ConnectError as exc:
                raise AppError(
                    "network_error",
                    "連線至 URP 失敗，未能提交研討室預約申請。",
                ) from exc
            except httpx.HTTPError as exc:
                raise AppError(
                    "booking_result_unknown",
                    "提交研討室預約申請時連線中斷，無法確認學校是否已收到申請。",
                    hint="請先到 URP「我發起的申請」檢查，確認未提交後再重試。",
                ) from exc

        status = post_resp.status_code
        if 300 <= status < 400:
            location = post_resp.headers.get("location", "")
            next_url = urljoin(WORKFLOW_NEW_URL, location) if location else ""
            parsed_next = urlparse(next_url)
            if not location:
                raise AppError("urp_booking_failed", f"URP 回傳未預期的重導向（HTTP {status}）。")
            if (parsed_next.hostname or "").lower() != URP_HOST or "/login" in parsed_next.path.lower():
                raise AppError(
                    "needs_browser_sso",
                    "URP 會話已進入登入流程，無法提交預約申請。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 重新整理 URP 會話。",
                )
            if "/urp/ican/workflow/my" not in parsed_next.path:
                raise AppError(
                    "urp_booking_failed",
                    f"URP 回傳未預期的重導向（HTTP {status}）。",
                )
        elif not (200 <= status < 300):
            if status in (401, 403):
                raise AppError(
                    "needs_browser_sso",
                    "URP 拒絕提交預約申請，會話可能已過期或權限不足。",
                    hint="請先執行 `cityu-tronclass-mcp login-browser` 重新登入，再檢查 URP 權限。",
                )
            message = extract_booking_error_message(
                post_resp.text,
                form_info.get("fields") if isinstance(form_info.get("fields"), list) else None,
                redact_values=(
                    form_info.get("create_for_no"),
                    form_info.get("create_for_id"),
                    form_info.get("title"),
                ),
            )
            raise AppError(
                "urp_booking_failed",
                "URP 拒絕研討室預約申請"
                + (f"：{message}" if message else f"（HTTP {status}）。"),
                hint="請確認日期、時段、房間與用途，或先到 URP 服務申請頁面檢查表單要求。",
            )
        else:
            body_text = post_resp.text.strip()
            parsed_body: Any = None
            if body_text:
                try:
                    parsed_body = json.loads(body_text)
                except ValueError:
                    parsed_body = None
            if isinstance(parsed_body, dict):
                failed_flag = any(
                    parsed_body.get(key) is False
                    for key in ("success", "Success", "isSuccess", "IsSuccess")
                )
                status_text = str(parsed_body.get("status") or parsed_body.get("Status") or "").lower()
                error_present = bool(
                    parsed_body.get("error")
                    or parsed_body.get("Error")
                    or parsed_body.get("errors")
                    or parsed_body.get("Errors")
                    or status_text in {"error", "failed", "fail"}
                )
                if failed_flag or error_present:
                    message = extract_booking_error_message(
                        body_text,
                        form_info.get("fields") if isinstance(form_info.get("fields"), list) else None,
                        redact_values=(
                            form_info.get("create_for_no"),
                            form_info.get("create_for_id"),
                            form_info.get("title"),
                        ),
                    )
                    raise AppError(
                        "urp_booking_failed",
                        "URP 拒絕研討室預約申請"
                        + (f"：{message}" if message else "（伺服器回傳失敗狀態）。"),
                        hint="請確認日期、時段、房間與用途，或先到 URP 服務申請頁面檢查表單要求。",
                    )
            elif body_text and "<html" in body_text.lower():
                lowered = body_text.lower()
                if 'name="password"' in lowered or "/login" in lowered:
                    raise AppError(
                        "needs_browser_sso",
                        "URP 回傳登入頁面，未能確認預約申請已提交。",
                        hint="請先執行 `cityu-tronclass-mcp login-browser` 重新登入，並檢查 URP「我發起的申請」。",
                    )
                message = extract_booking_error_message(
                    body_text,
                    form_info.get("fields") if isinstance(form_info.get("fields"), list) else None,
                    redact_values=(
                        form_info.get("create_for_no"),
                        form_info.get("create_for_id"),
                        form_info.get("title"),
                    ),
                )
                if message or any(marker in lowered for marker in ("error", "錯誤", "失败", "失敗")):
                    raise AppError(
                        "urp_booking_failed",
                        "URP 回傳錯誤頁面，預約申請未確認成功"
                        + (f"：{message}" if message else "。"),
                        hint="請先到 URP「我發起的申請」檢查，確認未提交後再重試。",
                    )
        return {
            "ok": True,
            "status": "submitted",
            "message": (
                "已向 URP 提交研討室借用申請；仍需圖書館審批，"
                "請到 URP「我發起的申請」查看結果。"
            ),
            "campus": campus_info.key,
            "campus_label": campus_info.label,
            "floor_name": config.floor_name,
            "date": day.isoformat(),
            "weekday_label": WEEKDAY_LABELS.get(day.isoweekday(), ""),
            "start_time": format_minutes(start_minutes),
            "end_time": format_minutes(end_minutes),
            "duration_minutes": end_minutes - start_minutes,
            "room_id": api_room_id,
            "room_name": api_room_name,
            "capacity": capacity_value,
            "purpose": purpose_value,
            "venue_description": venue,
            "approval_required": True,
            "submitted": True,
            "submitted_at": datetime.now(UTC).isoformat(),
        }

    def _bootstrap_edurp(self, client: httpx.Client) -> None:
        """Login to the Edurp.Web portal using a fresh token from the Student Center app link."""
        resp = self._open_campus_app(client, ("畢業文件下載", "Graduation file download"))
        other = parse_qs(urlparse(str(resp.url)).query).get("other", [""])[0]
        if not other:
            raise AppError(
                "urp_edurp_login_failed",
                "無法取得 URP Edurp 登入憑證。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話後重試。",
            )
        login_resp = self._request_post(
            client,
            EDURP_LOGIN_URL,
            json_body={"other": other},
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Referer": str(resp.url),
            },
        )
        if login_resp.status_code >= 400:
            raise AppError(
                "urp_edurp_login_failed",
                f"URP Edurp 登入失敗（HTTP {login_resp.status_code}）。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話後重試。",
            )

    def _edurp_get_json(
        self,
        client: httpx.Client,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        merged_headers = {"Accept": "application/json"}
        if headers:
            merged_headers.update(headers)
        try:
            resp = self._request_get(client, url, params=params, headers=merged_headers)
        except httpx.HTTPError as exc:
            raise AppError("network_error", f"連線至 URP 失敗：{type(exc).__name__}") from exc
        if resp.status_code in (401, 403):
            raise AppError(
                "needs_browser_sso",
                "URP 子系統會話已過期或無權存取。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話。",
            )
        if resp.status_code >= 400:
            raise AppError("urp_fetch_failed", f"讀取 URP 資料失敗（HTTP {resp.status_code}）。")
        try:
            return resp.json()
        except ValueError as exc:
            raise AppError("invalid_json", "URP 回傳非 JSON 資料。") from exc

    def _resolve_edurp_app_url(
        self,
        client: httpx.Client,
        *,
        name_contains: str,
        path_equals: str = "",
    ) -> str:
        apps = self._edurp_get_json(client, EDURP_APP_CENTER_URL)
        if not isinstance(apps, list):
            raise AppError("unexpected_upstream_schema", "URP 應用中心清單格式異常。")
        target: dict[str, Any] | None = None
        for item in apps:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip("/").lower()
            name = str(item.get("name") or "")
            if path_equals and path == path_equals.strip("/").lower():
                target = item
                break
            if name_contains and name_contains in name:
                target = item
                break
        if target is None or target.get("id") is None:
            raise AppError("urp_app_not_found", f"在 URP 應用中心找不到入口：{name_contains}")
        url = str(
            self._edurp_get_json(
                client,
                EDURP_APP_URL_TEMPLATE.format(app_id=target["id"]),
            )
            or ""
        ).strip()
        if not url:
            raise AppError("urp_app_not_found", "URP 未回傳子系統入口網址。")
        self._ensure_allowed_host(url)
        return url

    def get_graduation_documents(self) -> dict[str, Any]:
        """Read graduation-file download eligibility and available document types."""
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            status_raw = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GraduationStatus",
            )
            docs_raw = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GetExportFilePara",
            )
        status = parse_graduation_status(status_raw)
        documents = parse_graduation_documents(docs_raw)
        for doc in documents:
            doc["downloadable"] = status["eligible"]
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **status,
            "count": len(documents),
            "documents": documents,
        }

    def get_graduation_document_download_link(self, document: str) -> dict[str, Any]:
        """Return a short-lived URP download URL for an eligible graduation document."""
        query = str(document or "").strip()
        if not query:
            raise AppError("invalid_document", "請指定畢業文件名稱或文件代碼。")
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            status = parse_graduation_status(
                self._edurp_get_json(
                    client,
                    f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GraduationStatus",
                )
            )
            if not status["eligible"]:
                raise AppError(
                    "graduation_not_eligible",
                    status["message"] or "目前不符合畢業文件下載資格。",
                )
            docs = parse_graduation_documents(
                self._edurp_get_json(
                    client,
                    f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/GetExportFilePara",
                )
            )
            target = next(
                (
                    doc
                    for doc in docs
                    if query == doc["document_id"]
                    or query.lower() == doc["document_id"].lower()
                    or query == doc["name"]
                    or query.lower() == doc["name_en"].lower()
                ),
                None,
            )
            if target is None:
                raise AppError(
                    "document_not_found",
                    f"找不到畢業文件：{document}",
                    hint="可用代碼：" + "、".join(str(doc["document_id"]) for doc in docs),
                )
            raw_url = self._edurp_get_json(
                client,
                f"{EDURP_BASE_URL}/api/acade/GraduateDocDownload/Download/{target['document_id']}",
            )
        download_url = str(raw_url or "").strip()
        parsed = urlparse(download_url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() != URP_HOST:
            raise AppError("unexpected_upstream_schema", "URP 回傳的畢業文件下載連結不在允許網域。")
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "document_id": target["document_id"],
            "name": target["name"],
            "name_en": target["name_en"],
            "download_url": download_url,
            "expires_hint": "此連結含短時下載憑證，請直接使用且勿分享或長期保存。",
        }

    def get_student_status(self) -> dict[str, Any]:
        """Read URP registration history and transcript availability (no personal contact PII)."""
        with self._session_client() as client:
            self._open_campus_app(client, ("學籍資訊", "Student Status Info"))
            register_resp = self._follow_urp_url(
                client,
                f"{STUDENT_DATA_BASE_URL}/RegisterData",
            )
            transcript_resp = self._follow_urp_url(
                client,
                f"{STUDENT_DATA_BASE_URL}/StudentTranscript",
            )
        registration = parse_student_registration_html(register_resp.text)
        transcript = parse_student_transcript_html(transcript_resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "registration": registration,
            "transcript": transcript,
        }

    def get_thesis_plan(self) -> dict[str, Any]:
        """Read the student's thesis plan list from URP."""
        with self._session_client() as client:
            resp = self._open_campus_app(client, ("論文計劃", "Thesis Plan"))
        parsed = parse_thesis_plan_html(resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def _open_thesis_base(self, client: httpx.Client) -> tuple[str, httpx.Response]:
        resp = self._open_campus_app(client, ("論文庫", "Thesis Base"))
        x2z = parse_qs(urlparse(str(resp.url)).query).get("x2z", [""])[0]
        if not x2z:
            raise AppError("urp_fetch_failed", "未能取得論文庫暫時授權參數。")
        return x2z, resp

    def list_thesis_categories(self) -> dict[str, Any]:
        """List accepted thesis-base browse categories (faculties and subjects)."""
        with self._session_client() as client:
            x2z, _ = self._open_thesis_base(client)
            easy = self._follow_urp_url(
                client,
                f"{THESIS_BASE_URL}/EasySearch?{urlencode({'x2z': x2z})}",
            )
        parsed = parse_thesis_categories_html(easy.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def search_thesis_base(
        self,
        *,
        query: str = "",
        faculty: str = "",
        subject: str = "",
        limit: int = 20,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Search or browse the CityU thesis base."""
        term = str(query or "").strip()
        faculty_value = str(faculty or "").strip()
        subject_value = str(subject or "").strip()
        if not (term or faculty_value or subject_value):
            raise AppError("invalid_query", "請提供 query、faculty 或 subject 其中一項。")
        safe_limit = max(1, min(limit, 50))
        safe_offset = max(0, offset)

        with self._session_client() as client:
            x2z, _ = self._open_thesis_base(client)
            easy = self._follow_urp_url(
                client,
                f"{THESIS_BASE_URL}/EasySearch?{urlencode({'x2z': x2z})}",
            )
            if term:
                resp = self._request_post(
                    client,
                    f"{THESIS_BASE_URL}/SearchResult?{urlencode({'x2z': x2z})}",
                    data={
                        "SearchKey": term,
                        "IsAnything": "False",
                        "IsElectronicFullText": "false",
                        "IsTopicTitle": "true",
                        "IsStudent": "true",
                        "IsAdvisor": "true",
                        "IsKeyword": "true",
                        "IsAbstract": "true",
                    },
                    headers={
                        "Accept": "text/html,application/xhtml+xml",
                        "Content-Type": "application/x-www-form-urlencoded",
                        "Referer": str(easy.url),
                    },
                )
                if resp.status_code >= 400:
                    raise AppError("urp_fetch_failed", f"論文庫查詢失敗（HTTP {resp.status_code}）。")
                filter_echo: dict[str, Any] = {"query": term}
            else:
                categories = parse_thesis_categories_html(easy.text)["categories"]
                wanted = subject_value or faculty_value
                preferred_type = "AcademicSubjectGroup" if subject_value else "Sdept"
                candidates = [cat for cat in categories if wanted in cat["label"] or cat["label"] in wanted]
                if not candidates:
                    raise AppError(
                        "thesis_category_not_found",
                        f"找不到論文庫分類：{wanted}",
                        hint="請先呼叫 list_thesis_categories 查看可用學院與學科名稱。",
                    )
                target = next(
                    (cat for cat in candidates if cat["search_type"] == preferred_type),
                    candidates[0],
                )
                resp = self._follow_urp_url(
                    client,
                    f"{THESIS_BASE_URL}/SearchResult?"
                    + urlencode(
                        {
                            "searchId": target["search_id"],
                            "searchKey": target["search_key"],
                            "searchType": target["search_type"],
                            "x2z": x2z,
                        }
                    ),
                )
                filter_echo = (
                    {"subject": target["label"]} if subject_value else {"faculty": target["label"]}
                )

        parsed = parse_thesis_search_result_html(resp.text)
        all_results = parsed["results"]
        sliced = all_results[safe_offset : safe_offset + safe_limit]
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            **filter_echo,
            "total_results": parsed["total_results"],
            "offset": safe_offset,
            "count": len(sliced),
            "results": sliced,
        }

    def get_thesis_detail(self, thesis_id: int) -> dict[str, Any]:
        """Read a thesis detail record from the CityU thesis base."""
        if thesis_id <= 0:
            raise AppError("invalid_id", "論文編號必須為正整數。")
        with self._session_client() as client:
            x2z, _ = self._open_thesis_base(client)
            resp = self._follow_urp_url(
                client,
                f"{THESIS_BASE_URL}/TopicDetail/{thesis_id}?{urlencode({'x2z': x2z})}",
            )
        parsed = parse_thesis_detail_html(resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "thesis_id": thesis_id,
            **parsed,
        }

    def get_teaching_evaluations(self) -> dict[str, Any]:
        """Read pending teaching-evaluation questionnaires from URP's survey system."""
        with self._session_client() as client:
            self._bootstrap_edurp(client)
            survey_url = self._resolve_edurp_app_url(
                client,
                name_contains="教學評價",
                path_equals="survey",
            )
            other = parse_qs(urlparse(survey_url).query).get("other", [""])[0]
            if not other:
                raise AppError("urp_evaluation_auth_failed", "URP 未回傳教學評價授權參數。")
            verify = self._request_get(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/users/verify",
                params={"other": other},
                headers={"Accept": "application/json"},
            )
            if verify.status_code >= 400:
                raise AppError(
                    "urp_evaluation_auth_failed",
                    f"教學評價系統驗證失敗（HTTP {verify.status_code}）。",
                )
            try:
                access_token = str(verify.json().get("access_token") or "")
            except (ValueError, AttributeError) as exc:
                raise AppError("invalid_json", "教學評價驗證回應格式異常。") from exc
            if not access_token:
                raise AppError("urp_evaluation_auth_failed", "教學評價系統未回傳有效登入憑證。")
            bearer = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
            me = self._edurp_get_json(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/users/me",
                headers=bearer,
            )
            user_id = me.get("id") if isinstance(me, dict) else None
            if not user_id:
                raise AppError("unexpected_upstream_schema", "教學評價系統缺少使用者識別。")
            seme_type_resp = self._request_get(
                client,
                f"{SURVEY_MANAGEMENT_API_URL}/seme/type/me",
                headers=bearer,
            )
            seme_type = ""
            if seme_type_resp.status_code == 200:
                try:
                    seme_type = str(seme_type_resp.json() or "")
                except ValueError:
                    seme_type = ""
            pending_resp = self._request_get(
                client,
                f"{SURVEY_SERVICE_API_URL}/plans/me/canWrite",
                params={"userId": user_id, "planStatus": "InProgress"},
                headers=bearer,
            )
            if pending_resp.status_code >= 400:
                raise AppError(
                    "urp_evaluation_fetch_failed",
                    f"讀取教學評價問卷失敗（HTTP {pending_resp.status_code}）。",
                )
            try:
                pending_raw = pending_resp.json()
            except ValueError as exc:
                raise AppError("invalid_json", "教學評價問卷回應格式異常。") from exc
            pending = parse_survey_plans(pending_raw)

            completed: list[dict[str, Any]] = []
            history_available = False
            history_resp = self._request_get(
                client,
                f"{SURVEY_SERVICE_API_URL}/plans/me",
                params={"userId": user_id},
                headers=bearer,
            )
            if history_resp.status_code == 200:
                try:
                    all_plans = parse_survey_plans(history_resp.json())
                    pending_ids = {plan.get("plan_id") for plan in pending}
                    completed_statuses = {"completed", "finished", "done", "submitted"}
                    completed = [
                        plan
                        for plan in all_plans
                        if plan.get("plan_id") not in pending_ids
                        and str(plan.get("status") or "").strip().lower() in completed_statuses
                    ]
                    history_available = True
                except (ValueError, AppError):
                    pass

        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "semester_type": seme_type,
            "pending_count": len(pending),
            "pending": pending,
            "history_available": history_available,
            "completed_count": len(completed),
            "completed": completed,
            "message": (
                "目前沒有需要填寫的教學評價問卷。"
                if not pending
                else f"目前有 {len(pending)} 份可填寫的教學評價問卷。"
            ),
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
        if resp.status_code in (401, 403):
            raise AppError(
                "needs_browser_sso",
                "URP 選課資訊需要有效的 URP 會話。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 更新 URP 會話。",
            )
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

    def list_service_application_templates(self) -> dict[str, Any]:
        """List URP service-application templates (read-only)."""
        with self._session_client() as client:
            resp = self._follow_urp_url(client, WORKFLOW_LIST_URL)
        templates = parse_workflow_templates(resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "count": len(templates),
            "templates": templates,
        }

    def get_service_application_template(self, template_id: int) -> dict[str, Any]:
        """Inspect a URP service-application form's field definitions (no applicant PII)."""
        if template_id <= 0:
            raise AppError("invalid_id", "表單範本 ID 必須為正整數。")
        with self._session_client() as client:
            list_resp = self._follow_urp_url(client, WORKFLOW_LIST_URL)
            all_templates = parse_workflow_templates(list_resp.text)
            template = next(
                (item for item in all_templates if str(item.get("template_id")) == str(template_id)),
                None,
            )
            if template is None:
                raise AppError("urp_app_not_found", f"找不到 URP 服務申請表單：{template_id}")
            form_resp = self._follow_urp_url(
                client,
                f"{WORKFLOW_NEW_URL}?templateId={template_id}",
            )
        fields = parse_workflow_template_fields(form_resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "template_id": template_id,
            "name": template.get("name") or "",
            "description": template.get("description") or "",
            "field_count": len(fields),
            "fields": fields,
            "submission_note": (
                "URP 學生活動空間／研討室借用可使用 book_seminar_room；"
                "其他服務申請目前僅提供表單與欄位檢視，請由使用者本人在 URP 提交。"
            ),
        }

    def list_my_service_applications(self) -> dict[str, Any]:
        """List the user's URP service applications without applicant name/student number."""
        with self._session_client() as client:
            resp = self._follow_urp_url(client, WORKFLOW_MY_URL)
        applications = parse_my_workflow_applications(resp.text)
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "count": len(applications),
            "applications": applications,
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
