"""Shared sensitive-key policy and response scrubbing helpers."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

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
        "profile",
        "info",
    }
)
PERSONAL_NAME_KEYS = frozenset(
    {
        "name",
        "real_name",
        "nickname",
        "username",
        "user_name",
        "full_name",
        "display_name",
        "chinese_name",
        "first_name",
        "last_name",
    }
)

SENSITIVE_EXACT_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "cookie",
        "email",
        "email_address",
        "login_name",
        "chinese_name",
        "first_name",
        "last_name",
        "phone",
        "phone_number",
        "phone_no",
        "tel",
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
        "avatar_big_url",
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
    "login_name",
    "chinese_name",
    "first_name",
    "last_name",
    "phone",
    "phone_number",
    "phone_no",
    "tel",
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
    "avatar_big_url",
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
SENSITIVE_EMAIL_DIGIT_RE = re.compile(r"^(?:.*_)?email(?:_address)?_?\d+$")
SENSITIVE_MEDIA_URL_RE = re.compile(
    r"^(?:.*_)?(?:avatar|photo|profile_picture|profile_image)(?:_.*)?_url$"
)

# Only treat angle brackets as HTML when they look like real HTML tags. This
# preserves plain text such as C++ templates (`std::vector<int>`) and math.
HTML_TAG_NAMES = frozenset(
    {
        "a",
        "abbr",
        "article",
        "aside",
        "b",
        "blockquote",
        "body",
        "br",
        "button",
        "caption",
        "code",
        "col",
        "colgroup",
        "dd",
        "del",
        "details",
        "div",
        "dl",
        "dt",
        "em",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "head",
        "header",
        "hr",
        "html",
        "i",
        "iframe",
        "img",
        "input",
        "label",
        "li",
        "link",
        "main",
        "meta",
        "nav",
        "ol",
        "p",
        "pre",
        "s",
        "script",
        "section",
        "select",
        "small",
        "span",
        "strong",
        "style",
        "sub",
        "summary",
        "sup",
        "table",
        "tbody",
        "td",
        "textarea",
        "tfoot",
        "th",
        "thead",
        "title",
        "tr",
        "u",
        "ul",
    }
)
HTML_TAG_RE = re.compile(
    r"</?(?:" + "|".join(sorted(HTML_TAG_NAMES, key=len, reverse=True)) + r")(?:\s[^<>]*)?/?>",
    re.IGNORECASE,
)
STUDENT_UID_TOKEN_RE = re.compile(r"\b[A-Za-z]{0,3}\d{6,}\b")
USER_PATH_SEGMENT_RE = re.compile(
    r"/(StudentClassList|students|users)/[^/?#]+",
    re.IGNORECASE,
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
    return (
        lowered in SENSITIVE_EXACT_KEYS
        or bool(SENSITIVE_KEY_RE.match(lowered))
        or bool(SENSITIVE_EMAIL_DIGIT_RE.match(lowered))
        or bool(SENSITIVE_MEDIA_URL_RE.match(lowered))
    )


def is_probe_sensitive_key(key: str) -> bool:
    """Return True for sensitive keys in schema probe reports (conservative substring policy)."""
    lowered = normalize_key_name(key)
    return is_sensitive_key(lowered) or any(token in lowered for token in PROBE_SENSITIVE_KEY_TOKENS)


def sanitize_path_identifiers(path: str) -> str:
    """Mask student/user identifiers embedded in URL paths without changing structure."""
    cleaned = path or "/"
    for _ in range(3):
        decoded = unquote(cleaned)
        if decoded == cleaned:
            break
        cleaned = decoded
    cleaned = USER_PATH_SEGMENT_RE.sub(r"/\1/{uid}", cleaned)
    return STUDENT_UID_TOKEN_RE.sub("{uid}", cleaned)


def html_to_plain_text(value: str, *, max_chars: int = 8000) -> str:
    """Convert rich HTML fragments into normalized plain text bounded by `max_chars`."""
    if not value:
        return ""
    if "<" in value and ">" in value and HTML_TAG_RE.search(value):
        protected: list[str] = []
        cursor = 0
        for match in HTML_TAG_RE.finditer(value):
            between = value[cursor : match.start()]
            protected.append(between.replace("<", "&lt;").replace(">", "&gt;"))
            protected.append(match.group(0))
            cursor = match.end()
        tail = value[cursor:].replace("<", "&lt;").replace(">", "&gt;")
        prepared = "".join(protected) + tail
        soup = BeautifulSoup(prepared, "html.parser")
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


def strip_hidden_html(html: str) -> str:
    """Remove scripts/styles and hidden elements before trusting visible HTML text."""
    if not html or "<" not in html:
        return html or ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    for node in list(soup.find_all(True)):
        if getattr(node, "decomposed", False) or node.attrs is None:
            continue
        style = str(node.get("style") or "").lower().replace(" ", "")
        if node.has_attr("hidden") or "display:none" in style or "visibility:hidden" in style:
            node.decompose()
    return str(soup)


def scrub_sensitive_fields(
    obj: Any,
    *,
    depth: int = 8,
    parent_key: str = "",
    strip_html_fields: bool = False,
    _personal_context: bool = False,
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
                _personal_context=_personal_context,
            )
            for item in obj
        ]
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        in_personal_container = (
            _personal_context or normalize_key_name(parent_key) in PERSONAL_OWNER_CONTAINERS
        )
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
                    _personal_context=(
                        in_personal_container or normalized in PERSONAL_OWNER_CONTAINERS
                    ),
                )
        return cleaned
    return obj
