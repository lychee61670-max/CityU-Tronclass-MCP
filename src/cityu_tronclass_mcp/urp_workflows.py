"""Parsers for URP ICAN workflow / service application listings."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse, urlunparse

from bs4 import BeautifulSoup

from .config import URP_HOST
from .errors import AppError
from .privacy import (
    html_to_plain_text,
    sanitize_path_identifiers,
    scrub_sensitive_fields,
    strip_hidden_html,
)
from .urp_base import UrpBaseClient

WORKFLOW_LIST_URL = f"https://{URP_HOST}/urp/ican/workflow"
WORKFLOW_NEW_URL = f"https://{URP_HOST}/urp/ican/workflow/new"
WORKFLOW_MY_URL = f"https://{URP_HOST}/urp/ican/workflow/my"

_HISTORY_TASK_HREF_RE = re.compile(r"/urp/ican/workflow/[^/]+/history-task")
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

    def list_my_service_applications(self) -> dict[str, Any]:
        """List the user's URP service applications without applicant name/student number."""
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
        return {
            "ok": True,
            "fetched_at": datetime.now(UTC).isoformat(),
            "count": len(applications),
            "applications": applications,
        }
