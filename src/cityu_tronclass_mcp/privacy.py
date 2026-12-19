"""Shared sensitive-key policy and response scrubbing helpers."""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup

PERSONAL_OWNER_CONTAINERS = frozenset(
    {
        "user",
        "users",
        "student",
        "students",
        "created_user",
        "updated_user",
        "created_by",
        "updated_by",
        "author",
        "authors",
        "submitter",
        "submitters",
        "grader",
        "graders",
        "sender",
        "senders",
        "receiver",
        "receivers",
        "recipient",
        "recipients",
        "uploader",
        "uploaders",
        "owner",
        "owners",
        "applicant",
        "applicants",
    }
)
PERSONAL_NAME_KEYS = frozenset({"name", "real_name", "nickname", "username", "user_name", "full_name", "display_name"})

SENSITIVE_EXACT_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "cookie",
        "email",
        "email_address",
        "phone",
        "phone_number",
        "mobile",
        "mobile_phone",
        "telephone",
        "office_telephone",
        "contact_telephone",
        "home_telephone",
        "extension",
        "office_extension",
        "contact_extension",
        "ext",
        "office_ext",
        "contact_ext",
        "fax",
        "fax_number",
        "id_card",
        "id_card_no",
        "identity_no",
        "identity_number",
        "user_no",
        "student_no",
        "student_number",
        "student_id",
        "id_number",
        "id_no",
        "card_no",
        "card_number",
        "student_card_no",
        "passport_no",
        "passport_number",
        "staff_id",
        "staff_no",
        "employee_id",
        "employee_no",
        "teacher_id",
        "teacher_no",
        "sir_id",
        "sir_no",
        "bank_account",
        "avatar",
        "avatar_url",
        "profile_picture",
        "photo",
        "photo_url",
        "birthday",
        "birth_date",
        "date_of_birth",
        "dob",
        "address",
        "home_address",
        "residential_address",
        "mailing_address",
    }
)

_SENSITIVE_KEY_SUFFIXES = (
    "password",
    "passwd",
    "secret",
    "token",
    "cookie",
    "email",
    "email_address",
    "phone",
    "phone_number",
    "mobile",
    "mobile_phone",
    "telephone",
    "extension",
    "office_extension",
    "contact_extension",
    "office_ext",
    "contact_ext",
    "fax",
    "fax_number",
    "id_card",
    "id_card_no",
    "identity_no",
    "identity_number",
    "user_no",
    "student_no",
    "student_number",
    "student_id",
    "id_number",
    "id_no",
    "card_no",
    "card_number",
    "student_card_no",
    "passport_no",
    "passport_number",
    "staff_id",
    "staff_no",
    "employee_id",
    "employee_no",
    "teacher_id",
    "teacher_no",
    "sir_id",
    "sir_no",
    "bank_account",
    "avatar",
    "avatar_url",
    "profile_picture",
    "photo",
    "photo_url",
    "birthday",
    "birth_date",
    "date_of_birth",
    "dob",
    "address",
    "home_address",
    "residential_address",
    "mailing_address",
)
SENSITIVE_KEY_RE = re.compile(
    r"^(?:.*_)?(?:" + "|".join(re.escape(suffix) for suffix in _SENSITIVE_KEY_SUFFIXES) + r")$"
)

# Schema probes are extra conservative and redact by substring (including names).
PROBE_SENSITIVE_KEY_TOKENS = (
    "token",
    "cookie",
    "password",
    "passwd",
    "secret",
    "email",
    "phone",
    "mobile",
    "telephone",
    "extension",
    "office_ext",
    "contact_ext",
    "fax",
    "id_card",
    "identity",
    "user_no",
    "student_no",
    "student_id",
    "id_number",
    "id_no",
    "card_no",
    "card_number",
    "student_card_no",
    "passport",
    "staff_id",
    "staff_no",
    "employee_id",
    "employee_no",
    "teacher_id",
    "teacher_no",
    "sir_id",
    "sir_no",
    "name",
    "nickname",
    "avatar",
    "photo",
    "address",
    "birthday",
    "birth_date",
    "dob",
)

RICH_TEXT_KEYS = frozenset(
    {"content", "description", "body", "course_outline", "syllabus", "announcement_content"}
)


def normalize_key_name(key: str) -> str:
    """Normalize snake_case, kebab-case, and Pascal/camelCase field names."""
    text = str(key).strip()
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", text)
    return re.sub(r"[\s\-]+", "_", text).strip("_").lower()


def is_sensitive_key(key: str) -> bool:
    """Return True for credential/PII keys in the data-response pipeline."""
    lowered = normalize_key_name(key)
    return lowered in SENSITIVE_EXACT_KEYS or bool(SENSITIVE_KEY_RE.match(lowered))


def is_probe_sensitive_key(key: str) -> bool:
    """Return True for sensitive keys in schema probe reports (conservative substring policy)."""
    lowered = normalize_key_name(key)
    return is_sensitive_key(lowered) or any(token in lowered for token in PROBE_SENSITIVE_KEY_TOKENS)


def html_to_plain_text(value: str, *, max_chars: int = 8000) -> str:
    """Convert rich HTML fragments into normalized plain text bounded by `max_chars`."""
    if not value:
        return ""
    if "<" in value and ">" in value:
        soup = BeautifulSoup(value, "html.parser")
        for br in soup.find_all("br"):
            br.replace_with("\n")
        for blk in soup.find_all(["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"]):
            blk.insert_before("\n")
            blk.insert_after("\n")
        raw_lines = [" ".join(line.split()) for line in soup.get_text(" ").splitlines()]
        cleaned = "\n".join(line for line in raw_lines if line)
    else:
        cleaned = "\n".join(" ".join(line.split()) for line in value.splitlines()).strip()
    if max_chars > 0 and len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def scrub_sensitive_fields(
    obj: Any,
    *,
    depth: int = 8,
    parent_key: str = "",
    strip_html_fields: bool = False,
) -> Any:
    """Redact credential/PII keys (including personal-container names), strip HTML, and bound depth."""
    if depth <= 0:
        return "<truncated>" if isinstance(obj, (dict, list)) else obj
    if isinstance(obj, list):
        return [
            scrub_sensitive_fields(
                item,
                depth=depth - 1,
                parent_key=parent_key,
                strip_html_fields=strip_html_fields,
            )
            for item in obj
        ]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        in_personal_container = normalize_key_name(parent_key) in PERSONAL_OWNER_CONTAINERS
        for k, v in obj.items():
            key_str = str(k)
            normalized = normalize_key_name(key_str)
            if is_sensitive_key(key_str) or (in_personal_container and normalized in PERSONAL_NAME_KEYS):
                cleaned[key_str] = "<redacted>" if v not in (None, "") else v
            elif strip_html_fields and normalized in RICH_TEXT_KEYS and isinstance(v, str):
                cleaned[key_str] = html_to_plain_text(v)
            else:
                cleaned[key_str] = scrub_sensitive_fields(
                    v,
                    depth=depth - 1,
                    parent_key=key_str,
                    strip_html_fields=strip_html_fields,
                )
        return cleaned
    return obj
