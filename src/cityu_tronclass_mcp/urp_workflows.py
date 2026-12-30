"""Parsers for URP ICAN workflow / service application listings."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup

from .config import DEFAULT_TIMEZONE, URP_HOST
from .errors import AppError
from .privacy import (
    html_to_plain_text,
    sanitize_path_identifiers,
    scrub_sensitive_fields,
    strip_hidden_html,
)
from .urp_base import UrpBaseClient
from .urp_rooms import (
    ROOM_CAMPUSES,
    _field_code,
    _parse_compact_time,
    format_minutes,
    normalize_room_identifier,
)

WORKFLOW_LIST_URL = f"https://{URP_HOST}/urp/ican/workflow"
WORKFLOW_NEW_URL = f"https://{URP_HOST}/urp/ican/workflow/new"
WORKFLOW_MY_URL = f"https://{URP_HOST}/urp/ican/workflow/my"

_HISTORY_TASK_HREF_RE = re.compile(r"/urp/ican/workflow/[^/]+/history-task")
# Unlike the legacy display-only path parser, reading a detail requires the
# precise same-origin relative URL shape observed on the signed-in user's page.
_OWN_HISTORY_PATH = re.compile(
    r"/urp/ican/workflow/[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}/history-task"
)
_STAGE_STATES = frozenset(
    {
        "完成",
        "已完成",
        "退件",
        "退回",
        "待補件",
        "待審核",
        "待審批",
        "審批中",
        "已提交",
        "已批准",
        "已通過",
        "已拒絕",
        "已撤回",
        "已取消",
        "已駁回",
    }
)
_TEMPLATE_ID_HREF_RE = re.compile(r"templateId=\d+")
_EN_TEMPLATE_HEADER_RE = re.compile(
    r"(?<![a-z])(?:workflows?|forms?|templates?)(?![a-z])"
)
_EN_WORKFLOW_LIST_HEADER_RE = re.compile(
    r"(?<![a-z])(?:workflows?|forms?)(?![a-z])"
)
_TEMPLATE_STRONG_HEADERS = (
    "表單",
    "表单",
    "範本",
    "范本",
    "模板",
    "服務申請",
    "服务申请",
)
_TEMPLATE_HEADERS = (
    "名稱",
    "名称",
    "描述",
    "操作",
    "申請",
    "申请",
)
_WORKFLOW_LIST_STRONG_HEADERS = (
    "表單",
    "表单",
    "提交時間",
    "提交时间",
)
_WORKFLOW_LIST_HEADERS = (
    "標題",
    "标题",
    "申請",
    "申请",
)
_NON_DESCRIPTION_DATA_TITLES = frozenset({"名稱", "名称", "操作", "name", "action"})


def looks_like_workflow_list_page(html: str) -> bool:
    """Return True when HTML structurally looks like the user's workflow list page."""
    if not html or "<" not in html:
        return False
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    for table in soup.find_all("table"):
        header_cells = table.find_all("th")
        if not header_cells:
            first_row = table.find("tr")
            if first_row is None:
                continue
            header_cells = first_row.find_all("td", recursive=False)
        if len(header_cells) < 2:
            continue
        headers = " ".join(
            " ".join(cell.get_text(" ", strip=True).split())
            for cell in header_cells
        ).lower()
        if not headers:
            continue
        if any(marker in headers for marker in _WORKFLOW_LIST_STRONG_HEADERS):
            return True
        if _EN_WORKFLOW_LIST_HEADER_RE.search(headers):
            return True
        if sum(1 for marker in _WORKFLOW_LIST_HEADERS if marker in headers) >= 2:
            return True
    # Accept real workflow links only when they live inside a table, not in script text.
    for link in soup.find_all("a", href=True):
        if "history-task" not in str(link.get("href") or ""):
            continue
        if link.find_parent("table") is not None:
            return True
    return False


def looks_like_workflow_template_list_page(html: str) -> bool:
    """Return True when HTML structurally looks like the workflow template list page."""
    if not html or "<" not in html:
        return False
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    for link in soup.find_all("a", href=True):
        if _TEMPLATE_ID_HREF_RE.search(str(link.get("href") or "")):
            return True
    for table in soup.find_all("table"):
        header_cells = table.find_all("th")
        if not header_cells:
            first_row = table.find("tr")
            if first_row is None:
                continue
            header_cells = first_row.find_all("td", recursive=False)
        if len(header_cells) < 2:
            continue
        headers = " ".join(
            " ".join(cell.get_text(" ", strip=True).split())
            for cell in header_cells
        ).lower()
        if not headers:
            continue
        if any(marker in headers for marker in _TEMPLATE_STRONG_HEADERS):
            return True
        if _EN_TEMPLATE_HEADER_RE.search(headers):
            return True
        if sum(1 for marker in _TEMPLATE_HEADERS if marker in headers) >= 2:
            return True
    return False


def has_visible_workflow_history_link(html: str) -> bool:
    if not html or "<" not in html:
        return False
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    for link in soup.find_all("a", href=True):
        href = str(link.get("href") or "")
        if _HISTORY_TASK_HREF_RE.search(href):
            return True
    return False


_has_visible_workflow_history_link = has_visible_workflow_history_link


def _clean(value: Any, *, max_chars: int = 500) -> str:
    if value is None:
        return ""
    return html_to_plain_text(str(value), max_chars=max_chars)


def parse_workflow_templates(html: str) -> list[dict[str, Any]]:
    """Parse all template links from `/urp/ican/workflow` (handles malformed row markup)."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    templates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=True):
        href = str(link.get("href") or "")
        match = re.search(r"templateId=(\d+)", href)
        if match is None:
            continue
        template_id = match.group(1)
        if template_id in seen:
            continue
        seen.add(template_id)
        cell = link.find_parent("td")
        name = ""
        description = ""
        if cell is not None:
            name_cell = cell.find_previous_sibling("td")
            if name_cell is not None:
                name_el = name_cell.select_one(".form-template-name")
                name = _clean(
                    (name_el or name_cell).get_text(" ", strip=True),
                    max_chars=300,
                )
            if not name:
                name_el = cell.find_previous(class_="form-template-name")
                if name_el is not None:
                    name = _clean(name_el.get_text(" ", strip=True), max_chars=300)
            desc_cell = cell.find_next_sibling("td")
            if desc_cell is not None and not _looks_like_template_name_or_action_cell(desc_cell):
                description = _clean(desc_cell.get_text(" ", strip=True), max_chars=600)
        if not name:
            row = link.find_parent("tr")
            name = _clean(row.get_text(" ", strip=True), max_chars=300) if row is not None else ""
        templates.append(
            scrub_sensitive_fields(
                {
                    "template_id": template_id,
                    "name": name,
                    "description": description,
                    "url_path": f"/urp/ican/workflow/new?templateId={template_id}",
                }
            )
        )
    return templates


def _looks_like_template_name_or_action_cell(cell: Any) -> bool:
    """Return True when a sibling <td> belongs to another template row, not a description."""
    classes = cell.get("class") or []
    if "form-template-name" in classes or cell.select_one(".form-template-name") is not None:
        return True
    for anchor in cell.find_all("a", href=True):
        if "templateId=" in str(anchor.get("href") or ""):
            return True
    titles = [str(cell.get("data-title") or "")]
    titles.extend(str(node.get("data-title") or "") for node in cell.find_all(attrs={"data-title": True}))
    return any(title.strip().lower() in _NON_DESCRIPTION_DATA_TITLES for title in titles)


def parse_my_workflow_applications(html: str) -> list[dict[str, Any]]:
    """Parse `/urp/ican/workflow/my` without exposing applicant names or student numbers."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    applications: list[dict[str, Any]] = []
    for table in soup.find_all("table"):
        for row in table.find_all("tr"):
            # Rows from nested layout tables belong to (and are parsed with) their own table.
            if row.find_parent("table") is not table:
                continue
            cells = row.find_all("td", recursive=False)
            if len(cells) < 5:
                continue
            link = next(
                (
                    candidate
                    for candidate in row.find_all("a", href=_HISTORY_TASK_HREF_RE)
                    if candidate.find_parent("tr") is row
                ),
                None,
            )
            if link is None:
                continue
            href = str(link.get("href") or "")
            try:
                parsed_href = urlparse(href)
                _ = parsed_href.port
                path = sanitize_path_identifiers(parsed_href.path)
            except ValueError:
                continue
            raw_title = " ".join(cells[0].get_text(" ", strip=True).split())
            parts = [part.strip() for part in raw_title.split(" - ")]
            application_no = (
                parts[0]
                if parts and parts[0].isascii() and parts[0].isdigit()
                else ""
            )
            form_name = _clean(cells[1].get_text(" ", strip=True), max_chars=300)
            if not form_name and len(parts) >= 3:
                form_name = _clean(parts[-1], max_chars=300)
            # Deliberately omit cells[2] (submitter name) to avoid exposing PII.
            department = _clean(cells[3].get_text(" ", strip=True), max_chars=200)
            status = _clean(cells[4].get_text(" ", strip=True), max_chars=100)
            submitted_at = (
                _clean(cells[5].get_text(" ", strip=True), max_chars=100)
                if len(cells) > 5
                else ""
            )
            applications.append(
                scrub_sensitive_fields(
                    {
                        "application_no": application_no,
                        "form_name": form_name,
                        "department": department,
                        "status": status,
                        "submitted_at": submitted_at,
                        "detail_path": path,
                    }
                )
            )
    return applications


def _own_history_path(html: str, application: dict[str, Any]) -> str:
    """Require a unique, visible title link in the current 'my applications' table."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    matches = []
    for table in soup.find_all("table"):
        headers = [h.get_text(strip=True) for h in table.find_all("th") if h.find_parent("table") is table]
        if headers[:2] != ["標題", "表單名稱"] or headers[4:6] != ["狀態", "提交時間"]:
            continue
        for row in table.find_all("tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) < 6 or row.find_parent("table") is not table:
                continue
            links = cells[0].find_all("a", href=True)
            if len(links) != 1 or links[0].find_parent("tr") is not row:
                continue
            title = " ".join(links[0].get_text(" ", strip=True).split())
            href = str(links[0]["href"])
            if (
                title.startswith(application["application_no"] + " - ")
                and _OWN_HISTORY_PATH.fullmatch(href)
                and sanitize_path_identifiers(href) == application["detail_path"]
            ):
                matches.append(href)
    if len(matches) != 1:
        raise AppError("application_link_unverified", "無法核實該申請的本人紀錄連結，請在 URP 查核。")
    return matches[0]


def _history_stages(html: str) -> list[dict[str, Any]]:
    """Return structural evidence only, skipping all staff and comment cells."""
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    tables = []
    for table in soup.find_all("table"):
        labels = [h.get_text(strip=True) for h in table.find_all("th")]
        if labels[:1] == ["#"] and labels[2:] == ["人員姓名", "狀態", "日期", "審批備註"]:
            tables.append(table)
    if len(tables) != 1:
        return []
    stages = []
    for row in tables[0].find_all("tr"):
        cells = row.find_all("td", recursive=False)
        if len(cells) != 6 or row.find_parent("table") is not tables[0]:
            continue
        step = cells[0].get_text(strip=True)
        if not re.fullmatch(r"[0-9]{1,4}", step):
            continue
        label = cells[1].get_text(strip=True)
        kind = "other"
        if label == "填寫表單":
            kind = "submission"
        elif "審核" in label or "審批" in label:
            kind = "review"
        status = cells[3].get_text(strip=True)
        try:
            stamp = datetime.strptime(cells[4].get_text(strip=True), "%Y-%m-%d %H:%M")
            observed_date = stamp.isoformat(timespec="minutes")
        except ValueError:
            observed_date = None
        stages.append(
            {
                "step": int(step),
                "kind": kind,
                "status": status if status in _STAGE_STATES else None,
                "date": observed_date,
            }
        )
    return stages


def _room_request(soup: BeautifulSoup) -> dict[str, str] | None:
    """Read only the structured RoomRental value. Never expose the original form data."""
    forms = soup.select('input[type=hidden][name="form-json"]')
    values = soup.select('input[type=hidden][name="form-data-json"]')
    if len(forms) != 1 or len(values) != 1:
        return None
    try:
        definition = json.loads(str(forms[0].get("value") or ""))
        fields = definition.get("fields") if isinstance(definition, dict) else None
        if not isinstance(fields, list):
            return None
        ids = [
            str(f.get("id") or "")
            for f in fields
            if isinstance(f, dict)
            and isinstance(f.get("constraints"), list)
            and _field_code(f) == "RoomRental"
        ]
        if (
            len(ids) != 1
            or not ids[0]
            or sum(str(f.get("id")) == ids[0] for f in fields if isinstance(f, dict)) != 1
        ):
            return None
        data = json.loads(str(values[0].get("value") or ""))
    except (ValueError, RecursionError):
        return None
    venue = data.get(ids[0]) if isinstance(data, dict) else None
    if not isinstance(venue, str) or len(venue) > 512:
        return None
    parts = [part.strip() for part in venue.split("|")]
    if len(parts) != 5:
        return None
    dates = re.fullmatch(r"date[：:]([0-9]{1,2}/[0-9]{1,2}/[0-9]{4})-\1", parts[0])
    times = re.fullmatch(r"time[：:]([0-9]{4})-([0-9]{4})", parts[2])
    room = re.fullmatch(
        r"room[：:]\(((?:HLG|GDCF)[0-9]{3,5}[A-Z]?)\)([A-Z]+[0-9]{3,5}[A-Z]?)(?: .*)?", parts[4]
    )
    if not (dates and times and room):
        return None
    try:
        day = datetime.strptime(dates[1], "%d/%m/%Y").date()
    except ValueError:
        return None
    start, end = _parse_compact_time(times[1]), _parse_compact_time(times[2])
    if (
        start is None
        or end is None
        or start >= end
        or not re.fullmatch(rf"week[：:]{day.isoweekday()}", parts[1])
        or normalize_room_identifier(room[2]) != room[1]
    ):
        return None
    campuses = [c for c in ROOM_CAMPUSES.values() if c.label[:2] in parts[3]]
    if len(campuses) != 1 or not room[1].startswith(campuses[0].room_id_prefix):
        return None
    return {
        "date": day.isoformat(),
        "start_time": format_minutes(start),
        "end_time": format_minutes(end),
        "campus": campuses[0].key,
        "room_id": room[1],
        "timezone": DEFAULT_TIMEZONE,
    }


def _application_detail(html: str, application: dict[str, Any]) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    ids = soup.select("input[type=hidden]#wg-form-formId")
    if len(ids) != 1 or ids[0].get("value") != application["application_no"]:
        raise AppError("application_mismatch", "詳情頁的申請編號不符或無法核實，已停止讀取。")
    stages = _history_stages(html)
    detail: dict[str, Any] = {
        "application_no": application["application_no"],
        "history_available": bool(stages),
        "stages": stages,
        "returned": True if application["status"] in {"退件", "退回"} else None,
        "supplement_required": True if application["status"] == "待補件" else None,
        "note": "只列可核實的流程節點。「完成」未必代表批准。退件原因、所需材料及期限請到 URP 本人申請查閱。",
    }
    if re.search(r"研[討讨]室|\b(?:seminar|discussion) room\b", application["form_name"], re.I):
        detail["room_request"] = _room_request(soup)
        detail["room_note"] = "僅顯示所申請的使用時段與地點，不能據此確認已獲批或仍有效。"
    return detail


def parse_workflow_template_fields(html: str) -> list[dict[str, Any]]:
    """Extract field definitions (not user-entered values) from a workflow new-form page."""
    soup = BeautifulSoup(html, "html.parser")
    form_json_el = soup.find("input", {"name": "form-json"})
    if form_json_el is None or not form_json_el.get("value"):
        raise AppError("urp_parse_error", "未能解析服務申請表單欄位設定。")
    try:
        form_json = json.loads(str(form_json_el.get("value")))
    except ValueError as exc:
        raise AppError("urp_parse_error", "服務申請表單欄位設定格式異常。") from exc
    raw_fields = form_json.get("fields") if isinstance(form_json, dict) else None
    if not isinstance(raw_fields, list):
        raise AppError("urp_parse_error", "服務申請表單缺少欄位定義。")

    fields: list[dict[str, Any]] = []
    for item in raw_fields:
        if not isinstance(item, dict):
            continue
        constraints = item.get("constraints") if isinstance(item.get("constraints"), list) else []
        required = any(
            isinstance(constraint, dict) and constraint.get("type") == "not_null"
            for constraint in constraints
        )
        options = item.get("options")
        safe_options = (
            [_clean(option, max_chars=120) for option in options[:50]]
            if isinstance(options, list)
            else []
        )
        field_out: dict[str, Any] = {
            "field_id": str(item.get("id") or ""),
            "name": _clean(item.get("name"), max_chars=300),
            "type": str(item.get("type") or ""),
            "required": required,
        }
        description = _clean(item.get("description"), max_chars=500)
        if description:
            field_out["description"] = description
        if safe_options:
            field_out["options"] = safe_options
        link = str(item.get("link") or "").strip()
        if link:
            try:
                parsed = urlparse(link)
                _ = parsed.port
            except ValueError:
                parsed = None
            if parsed is not None and parsed.scheme == "https" and parsed.hostname and "@" not in parsed.netloc:
                safe_path = sanitize_path_identifiers(parsed.path)
                field_out["link"] = urlunparse(
                    (parsed.scheme, parsed.netloc, safe_path, "", "", "")
                )
        fields.append(scrub_sensitive_fields(field_out))
    return fields


class UrpWorkflowsMixin(UrpBaseClient):
    """Read-only URP service-application template and submission-history client methods."""

    def list_service_application_templates(self) -> dict[str, Any]:
        """List URP service-application templates (read-only)."""
        with self._session_client() as client:
            resp = self._follow_ican_url(client, WORKFLOW_LIST_URL)
            templates = parse_workflow_templates(resp.text)
            if not templates and not looks_like_workflow_template_list_page(resp.text):
                raise AppError(
                    "urp_parse_error",
                    "URP 服務申請表單列表頁面結構異常（可能為維護或錯誤頁），無法確認可用表單。",
                    hint="請稍後重試，或由使用者本人登入 URP 服務申請頁面查看。",
                )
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
            list_resp = self._follow_ican_url(client, WORKFLOW_LIST_URL)
            all_templates = parse_workflow_templates(list_resp.text)
            if not all_templates and not looks_like_workflow_template_list_page(list_resp.text):
                raise AppError(
                    "urp_parse_error",
                    "URP 服務申請表單列表頁面結構異常（可能為維護或錯誤頁），無法確認可用表單。",
                    hint="請稍後重試，或由使用者本人登入 URP 服務申請頁面查看。",
                )
            template = next(
                (item for item in all_templates if str(item.get("template_id")) == str(template_id)),
                None,
            )
            if template is None:
                raise AppError("urp_app_not_found", f"找不到 URP 服務申請表單：{template_id}")
            form_resp = self._follow_ican_url(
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

    def list_my_service_applications(self, *, application_no: str = "") -> dict[str, Any]:
        """List own applications, optionally checking one currently linked, verified detail."""
        if application_no and not re.fullmatch(r"[0-9]{1,20}", application_no):
            raise AppError("invalid_application_no", "請使用本人申請列表中的數字編號。")
        detail = None
        with self._session_client() as client:
            resp = self._follow_ican_url(client, WORKFLOW_MY_URL)
            if not looks_like_workflow_list_page(resp.text):
                raise AppError(
                    "urp_parse_error",
                    "URP「我發起的申請」頁面結構異常（可能為維護或錯誤頁），無法確認申請紀錄。",
                    hint=(
                        "請勿在未確認前重複提交申請；請稍後重試，"
                        "或由使用者本人登入 URP「我發起的申請」核查。"
                    ),
                )
            applications = parse_my_workflow_applications(resp.text)
            if not applications and has_visible_workflow_history_link(resp.text):
                raise AppError(
                    "urp_parse_error",
                    "URP「我發起的申請」頁面含有申請連結，但未能解析申請紀錄結構。",
                    hint=(
                        "請勿在未確認前重複提交申請；請稍後重試，"
                        "或由使用者本人登入 URP「我發起的申請」核查。"
                    ),
                )
            if application_no:
                if str(resp.url) != WORKFLOW_MY_URL:
                    raise AppError("application_list_unverified", "無法確認申請清單來源。")
                applications = [a for a in applications if a["application_no"] == application_no]
                if len(applications) != 1:
                    raise AppError("application_not_found", "當前本人列表中沒有唯一匹配的申請。")
                path = _own_history_path(resp.text, applications[0])
                # No redirect, free-form URL, ID interpolation or separate session.
                page = self._request_get(client, f"https://{URP_HOST}{path}")
                self._ensure_urp_session_response(page, context="URP 本人申請詳情")
                if page.status_code != 200:
                    raise AppError("urp_fetch_failed", "無法讀取該申請詳情，請到 URP 查核。")
                detail = _application_detail(page.text, applications[0])
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "count": len(applications),
            "applications": applications,
            **({"detail": detail} if detail is not None else {}),
        }
