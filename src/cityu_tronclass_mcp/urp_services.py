"""CityU Macau URP student portal parsers and read-only client."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from .config import (
    ALLOWED_AUTH_HOSTS,
    DEFAULT_USER_AGENT,
    IDENTITY_HOST,
    TRONCLASS_HOST,
    URP_HOST,
    build_ssl_context,
)
from .errors import AppError
from .http_client import TronClassHttpClient
from .tronclass import TronClassClient
from .urp_timetable import extract_aspnet_form_state, normalize_academic_year, normalize_semester_code
from .vault import SessionVault

FLOAT_RE = re.compile(r"^\d+(?:\.\d+)?$")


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


class UrpServicesClient:
    """Read-only client for CityU Macau URP student portal services."""

    def __init__(self, vault: SessionVault | None = None, *, timeout: float = 20.0) -> None:
        self.vault = vault or SessionVault()
        self.timeout = timeout

    @staticmethod
    def _ensure_allowed_host(url: str) -> None:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        port = parsed.port
        valid_port = port in (None, 443) or (host == TRONCLASS_HOST and port == 8082)
        if parsed.scheme != "https" or host not in ALLOWED_AUTH_HOSTS or not valid_port:
            raise AppError("disallowed_host", f"拒絕連線至未授權網域：{host or url}")

    def _build_cookies(self) -> httpx.Cookies:
        record = self.vault.load()
        if record is None or not record.cookies:
            raise AppError(
                "not_authenticated",
                "尚未登入 CityU TronClass。",
                hint="請執行 `cityu-tronclass-mcp login-browser` 完成登入。",
            )
        jar = httpx.Cookies()
        for c in record.cookies:
            if c.name and c.value and c.domain.lstrip(".").lower() in ALLOWED_AUTH_HOSTS:
                jar.set(c.name, c.value, domain=c.domain, path=c.path or "/")
        return jar

    def _open_app(self, client: httpx.Client, keywords: tuple[str, ...]) -> httpx.Response:
        tc = TronClassClient(TronClassHttpClient(self.vault, rpm=60))
        app_url = tc.find_campus_app_url(keywords)
        if not app_url:
            raise AppError("urp_app_not_found", f"在應用中心找不到對應入口：{keywords[0]}")

        current = app_url
        for _ in range(12):
            self._ensure_allowed_host(current)
            resp = client.get(current)
            if 300 <= resp.status_code < 400:
                loc = resp.headers.get("location", "")
                if not loc:
                    break
                current = urljoin(current, loc)
                continue
            if (resp.url.host or "").lower() == URP_HOST and len(resp.text) < 2000:
                js_redir = re.search(r"window\.location\.href\s*=\s*['\"]([^'\"]+)['\"]", resp.text)
                if js_redir:
                    current = urljoin(str(resp.url), js_redir.group(1))
                    continue
            if (resp.url.host or "").lower() == IDENTITY_HOST:
                raise AppError(
                    "needs_browser_sso",
                    "需要完整的統一身份認證瀏覽器會話才能讀取 URP 教務資料。",
                    hint="請執行 `cityu-tronclass-mcp login-browser` 透過本機 Edge/Chrome 登入一次。",
                )
            if resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"讀取 URP 頁面失敗（HTTP {resp.status_code}）。")
            return resp
        raise AppError("too_many_redirects", "開啟 URP 頁面時重導向次數過多。")

    def _make_client(self) -> httpx.Client:
        return httpx.Client(
            cookies=self._build_cookies(),
            headers={"User-Agent": DEFAULT_USER_AGENT},
            verify=build_ssl_context(),
            timeout=self.timeout,
            follow_redirects=False,
        )

    def get_academic_records(self) -> dict[str, Any]:
        with self._make_client() as client:
            resp = self._open_app(client, ("歷年成績", "academic record"))
        parsed = parse_academic_records_html(resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}{resp.url.path}",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def get_course_selection_list(self) -> dict[str, Any]:
        with self._make_client() as client:
            resp = self._open_app(client, ("選科小表", "course list"))
        parsed = parse_course_selection_html(resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}/ClassSelectWeb/ClassList/StudentClassList",
            "fetched_at": datetime.now(UTC).isoformat(),
            **parsed,
        }

    def get_study_map(self) -> dict[str, Any]:
        with self._make_client() as client:
            resp = self._open_app(client, ("個人培養方案", "personal training"))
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

        with self._make_client() as client:
            resp = self._open_app(client, ("繳費專區", "tuition"))
            soup = BeautifulSoup(resp.text, "html.parser")
            form_data = extract_aspnet_form_state(soup)
            if target_year:
                form_data["ctl00$ContentPlaceHolder1$ddlYear$ddlYears"] = target_year
            if target_sem:
                form_data["ctl00$ContentPlaceHolder1$ddlSeme"] = target_sem
            form_data["ctl00$ContentPlaceHolder1$btnQry"] = "查詢"
            query_url = str(resp.url)
            self._ensure_allowed_host(query_url)
            post_resp = client.post(query_url, data=form_data)
            if post_resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"查詢繳費專區失敗（HTTP {post_resp.status_code}）。")

        parsed = parse_tuition_bills_html(post_resp.text)
        return {
            "ok": True,
            "source_url": f"https://{URP_HOST}{post_resp.url.path}",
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

        with self._make_client() as client:
            page_resp = self._open_app(client, ("教師輔導時間查詢", "tutoring"))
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
            api_resp = client.get(api_url, params=params, headers={"Accept": "application/json"})
            if api_resp.status_code >= 400:
                raise AppError("urp_fetch_failed", f"查詢教師輔導時間失敗（HTTP {api_resp.status_code}）。")
            payload = api_resp.json()

        sirs = payload.get("Sirs", []) if isinstance(payload, dict) else []
        periods = payload.get("TimePeriods", []) if isinstance(payload, dict) else []
        return {
            "ok": True,
            "source_url": api_url,
            "fetched_at": datetime.now(UTC).isoformat(),
            "academic_year": seme_year,
            "semester": boot["semester"],
            "scope": scope,
            "week_days": week_days,
            "departments": boot["departments"],
            "teacher_count": len(sirs),
            "teachers": sirs,
            "time_periods": periods,
        }
