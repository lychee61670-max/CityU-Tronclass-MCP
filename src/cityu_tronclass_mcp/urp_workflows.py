"""Parsers for URP ICAN workflow / service application listings."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .errors import AppError
from .privacy import html_to_plain_text, scrub_sensitive_fields


def _clean(value: Any, *, max_chars: int = 500) -> str:
    if value is None:
        return ""
    return html_to_plain_text(str(value), max_chars=max_chars)


def parse_workflow_templates(html: str) -> list[dict[str, Any]]:
    """Parse all template links from `/urp/ican/workflow` (handles malformed row markup)."""
    soup = BeautifulSoup(html, "html.parser")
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
            if desc_cell is not None:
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


def parse_my_workflow_applications(html: str) -> list[dict[str, Any]]:
    """Parse `/urp/ican/workflow/my` without exposing applicant names or student numbers."""
    soup = BeautifulSoup(html, "html.parser")
    applications: list[dict[str, Any]] = []
    for table in soup.find_all("table"):
        for row in table.find_all("tr"):
            cells = row.find_all("td", recursive=False)
            if len(cells) < 5:
                continue
            link = row.find("a", href=re.compile(r"/urp/ican/workflow/[^/]+/history-task"))
            if link is None:
                continue
            href = str(link.get("href") or "")
            path = urlparse(href).path
            raw_title = " ".join(cells[0].get_text(" ", strip=True).split())
            parts = [part.strip() for part in raw_title.split(" - ")]
            application_no = parts[0] if parts and parts[0].isdigit() else ""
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
        if link and urlparse(link).scheme == "https":
            field_out["link"] = link
        fields.append(scrub_sensitive_fields(field_out))
    return fields
