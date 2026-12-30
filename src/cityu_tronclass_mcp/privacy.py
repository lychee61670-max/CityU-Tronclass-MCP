"""Shared sensitive-key policy and response scrubbing helpers."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import unquote

from bs4 import BeautifulSoup, Comment

_PRIVATE_TEXT = re.compile(
    r"(?i)(?:https?://|www\.|/downloads/|(?:token|signature|password|cookie|authorization)\s*[=:]\s*"
    r"(?:(?:bearer|basic)\s+)?|bearer\s+)[^\s<>]+"
    r"|[^\s<>@]{1,128}@[^\s<>@]{1,256}|(?<![a-z0-9])[a-z]{1,3}\d{7,}(?![a-z0-9])"
)


def scrub_private_text(value: str, replacement: str = "[已隱藏]") -> str:
    """Mask credentials, addresses and student numbers embedded in bounded labels."""
    return _PRIVATE_TEXT.sub(replacement, value)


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
    }
)
NON_PERSONAL_CONTEXT_CONTAINERS = frozenset(
    {
        "department",
        "departments",
        "faculty",
        "faculties",
        "org",
        "orgs",
        "organization",
        "organizations",
        "institution",
        "institutions",
        "school",
        "schools",
        "college",
        "colleges",
        "role",
        "roles",
        "course",
        "courses",
        "instructor",
        "instructors",
        "teacher",
        "teachers",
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
        "student_name",
        "applicant_name",
        "name_en",
        "name_zh",
        "name_cn",
    }
)
PERSONAL_ID_KEYS = frozenset({"id", "code"})

SENSITIVE_EXACT_KEYS = frozenset(
    {
        "reference_answer",
        "reference_answers",
        "assign_student_ids",
        "survey_url",
        "password",
        "passwd",
        "secret",
        "token",
        "cookie",
        "email",
        "email_address",
        "e_mail",
        "e_mail_address",
        "emails",
        "login_name",
        "chinese_name",
        "first_name",
        "last_name",
        "username",
        "user_name",
        "student_name",
        "applicant_name",
        "phone",
        "phone_number",
        "phone_no",
        "phones",
        "tel",
        "mobile",
        "mobile_phone",
        "mobile_number",
        "mobile_no",
        "cell_phone",
        "cellphone",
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
        "user_id",
        "user_code",
        "author_id",
        "patron_id",
        "by_id",
        "student_no",
        "student_number",
        "student_id",
        "student_code",
        "id_number",
        "id_no",
        "card_no",
        "card_number",
        "student_card_no",
        "passport_no",
        "passport_number",
        "staff_id",
        "staff_no",
        "staff_code",
        "employee_id",
        "employee_no",
        "teacher_id",
        "teacher_no",
        "teacher_code",
        "sir_id",
        "sir_no",
        "bank_account",
        "tokens",
        "passwords",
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
        "addresses",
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
    "e_mail",
    "e_mail_address",
    "emails",
    "login_name",
    "chinese_name",
    "first_name",
    "last_name",
    "username",
    "user_name",
    "student_name",
    "applicant_name",
    "phone",
    "phone_number",
    "phone_no",
    "phones",
    "tel",
    "mobile",
    "mobile_phone",
    "mobile_number",
    "mobile_no",
    "cell_phone",
    "cellphone",
    "telephone",
    "office_extension",
    "contact_extension",
    "phone_extension",
    "tel_extension",
    "telephone_extension",
    "work_extension",
    "business_extension",
    "company_extension",
    "direct_extension",
    "internal_extension",
    "home_extension",
    "office_ext",
    "contact_ext",
    "fax",
    "fax_number",
    "id_card",
    "id_card_no",
    "identity_no",
    "identity_number",
    "user_no",
    "user_id",
    "user_code",
    "author_id",
    "patron_id",
    "by_id",
    "student_no",
    "student_number",
    "student_id",
    "student_code",
    "id_number",
    "id_no",
    "card_no",
    "card_number",
    "student_card_no",
    "passport_no",
    "passport_number",
    "staff_id",
    "staff_no",
    "staff_code",
    "employee_id",
    "employee_no",
    "teacher_id",
    "teacher_no",
    "teacher_code",
    "sir_id",
    "sir_no",
    "bank_account",
    "tokens",
    "passwords",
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
    "addresses",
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
        "center",
        "circle",
        "clippath",
        "code",
        "col",
        "colgroup",
        "dd",
        "del",
        "defs",
        "desc",
        "details",
        "div",
        "dl",
        "dt",
        "ellipse",
        "em",
        "figcaption",
        "figure",
        "font",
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
        "ins",
        "input",
        "label",
        "line",
        "lineargradient",
        "li",
        "link",
        "main",
        "mark",
        "mask",
        "meta",
        "nav",
        "noscript",
        "ol",
        "p",
        "path",
        "pattern",
        "polygon",
        "polyline",
        "pre",
        "radialgradient",
        "rect",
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
        "svg",
        "symbol",
        "table",
        "tbody",
        "td",
        "template",
        "text",
        "textarea",
        "tfoot",
        "th",
        "thead",
        "title",
        "tr",
        "tspan",
        "u",
        "ul",
        "use",
    }
)
_NAMESPACED_HTML_TAG_PATTERN = r"[owvmx]:[A-Za-z][\w.-]*"
_HTML_TAG_NAME_PATTERN = (
    r"(?:"
    + _NAMESPACED_HTML_TAG_PATTERN
    + "|"
    + "|".join(sorted(HTML_TAG_NAMES, key=len, reverse=True))
    + r")"
)
_HTML_ATTR_NAME = r"[A-Za-z_:][\w:.-]*"
_HTML_ATTR_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s"'<>`]+)"""
_HTML_ATTR_WITH_VALUE = rf"{_HTML_ATTR_NAME}\s*=\s*{_HTML_ATTR_VALUE}"
# Real HTML boolean attributes remain valid on any tag, but arbitrary bare
# words (for example `<i and j>` or `<em and b>`) must not be eaten as tags.
_HTML_BOOLEAN_ATTR_NAMES = (
    "allowfullscreen",
    "async",
    "autofocus",
    "autoplay",
    "checked",
    "compact",
    "contenteditable",
    "controls",
    "declare",
    "default",
    "defer",
    "disabled",
    "download",
    "draggable",
    "formnovalidate",
    "hidden",
    "inert",
    "ismap",
    "itemscope",
    "loop",
    "multiple",
    "muted",
    "nohref",
    "nomodule",
    "noresize",
    "noshade",
    "novalidate",
    "nowrap",
    "open",
    "playsinline",
    "popover",
    "readonly",
    "required",
    "reversed",
    "scoped",
    "seamless",
    "selected",
    "spellcheck",
    "translate",
    "truespeed",
    "typemustmatch",
)
_STRICT_HTML_ATTR_PATTERN = (
    r"(?:"
    + _HTML_ATTR_WITH_VALUE
    + r"|(?:"
    + "|".join(_HTML_BOOLEAN_ATTR_NAMES)
    + r")(?=[\s/>])"
    + r"|(?:data|aria)-[A-Za-z0-9_.:-]+(?=[\s/>])"
    + r")"
)
_HTML_DOCTYPE_PATTERN = (
    r"<!DOCTYPE"
    r"""(?:\s+(?:"[^"]*"|'[^']*'|\[(?:[^\[\]"']|"[^"]*"|'[^']*')*\]|[^\s<>"'[\]]+))*"""
    r"\s*>"
)
_HTML_XML_ATTR_TOKEN = r"""(?:[^\s<>"'?]|"[^"]*"|'[^']*'|\?(?!>))+"""
_HTML_XML_DECLARATION_PATTERN = rf"""<\?xml(?:\s+{_HTML_XML_ATTR_TOKEN})*\s*\?>"""
HTML_TAG_RE = re.compile(
    rf"</{_HTML_TAG_NAME_PATTERN}\s*>"
    rf"|<{_HTML_TAG_NAME_PATTERN}(?:\s+{_STRICT_HTML_ATTR_PATTERN})*\s*/?>"
    rf"|{_HTML_DOCTYPE_PATTERN}"
    rf"|{_HTML_XML_DECLARATION_PATTERN}",
    re.IGNORECASE,
)
_CPP_STD_TEMPLATE_RE = re.compile(
    r"\bstd::(?:[A-Za-z_]\w*::)*[A-Za-z_]\w*<[^<>\n]*>"
)
STUDENT_UID_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Za-z]{1,3}\d{5,}|\d{6,})(?![A-Za-z0-9])")
FIVE_DIGIT_UID_SEGMENT_RE = re.compile(r"(?<=/)(\d{5})(?=/|;|$)")
PROTECTED_ID_RESOURCE_SEGMENTS = frozenset(
    {
        "activities",
        "alert",
        "assignments",
        "bulletin",
        "bulletins",
        "categories",
        "classroom-list",
        "classrooms",
        "course",
        "courses",
        "exam-list",
        "exam-scores",
        "exams",
        "files",
        "forum",
        "homework-activities",
        "materials",
        "messages",
        "modules",
        "org-bulletin",
        "org-bulletins",
        "rollcalls",
        "semesters",
        "topics",
        "uploads",
    }
)
USER_PATH_SEGMENT_RE = re.compile(
    r"/(StudentClassList|students?|users?|members?|profiles?)/[^/?#;]+",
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
    candidates = {lowered}
    if "e_mail" in lowered:
        candidates.add(lowered.replace("e_mail", "email"))
    for candidate in list(candidates):
        if len(candidate) > 1 and candidate.endswith("s"):
            candidates.add(candidate[:-1])
    return any(
        candidate in SENSITIVE_EXACT_KEYS
        or bool(SENSITIVE_KEY_RE.match(candidate))
        or bool(SENSITIVE_EMAIL_DIGIT_RE.match(candidate))
        or bool(SENSITIVE_MEDIA_URL_RE.match(candidate))
        for candidate in candidates
    )


def is_probe_sensitive_key(key: str) -> bool:
    """Return True for sensitive keys in schema probe reports (conservative substring policy)."""
    lowered = normalize_key_name(key)
    return is_sensitive_key(lowered) or any(token in lowered for token in PROBE_SENSITIVE_KEY_TOKENS)


def sanitize_path_identifiers(path: str) -> str:
    """Mask student/user identifiers embedded in URL paths without changing structure."""
    cleaned = path or "/"
    for _ in range(16):
        decoded = unquote(cleaned)
        if decoded == cleaned:
            break
        cleaned = decoded
    cleaned = cleaned.split("?", 1)[0].split("#", 1)[0]
    cleaned = re.sub(r";[^/]*", "", cleaned)
    cleaned = USER_PATH_SEGMENT_RE.sub(r"/\1/{uid}", cleaned)
    cleaned = STUDENT_UID_TOKEN_RE.sub("{uid}", cleaned)
    path_text = cleaned

    def _mask_five_digit_segment(match: re.Match[str]) -> str:
        prefix = path_text[: match.start()].rstrip("/")
        previous = prefix.rsplit("/", 1)[-1].lower()
        if previous in PROTECTED_ID_RESOURCE_SEGMENTS:
            return match.group(1)
        return "{uid}"

    return FIVE_DIGIT_UID_SEGMENT_RE.sub(_mask_five_digit_segment, cleaned)


def html_to_plain_text(value: str, *, max_chars: int = 8000) -> str:
    """Convert rich HTML fragments into normalized plain text bounded by `max_chars`.

    A non-positive ``max_chars`` disables truncation.
    """
    if not value:
        return ""
    parts = []
    cursor = 0
    while (start := value.find("<!--", cursor)) >= 0:
        parts.append(value[cursor:start])
        end = value.find("-->", start + 4)
        if end < 0:
            break
        cursor = end + 3
    else:
        parts.append(value[cursor:])
    text = "".join(parts)
    # Preserve C++ standard-library template expressions such as
    # `std::vector<link>` whose argument happens to share an HTML tag name.
    text = _CPP_STD_TEMPLATE_RE.sub(
        lambda match: match.group(0).replace("<", "&lt;").replace(">", "&gt;"),
        text,
    )
    if "<" in text and ">" in text and HTML_TAG_RE.search(text):
        protected: list[str] = []
        cursor = 0
        for match in HTML_TAG_RE.finditer(text):
            between = text[cursor : match.start()]
            protected.append(between.replace("<", "&lt;").replace(">", "&gt;"))
            tag_text = match.group(0)
            if tag_text.startswith(("<!", "<?")):
                # Declarations/PIs are markup metadata, not visible text, and
                # omitting them avoids feeding an XML declaration to the HTML parser.
                protected.append(" ")
            else:
                protected.append(tag_text)
            cursor = match.end()
        tail = text[cursor:].replace("<", "&lt;").replace(">", "&gt;")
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
        unescaped = html.unescape(text)
        cleaned = "\n".join(" ".join(line.split()) for line in unescaped.splitlines()).strip()
    if max_chars <= 0 or len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]
    return cleaned[: max_chars - 3].rstrip() + "..."


def strip_hidden_html(html: str) -> str:
    """Remove scripts/styles and hidden elements before trusting visible HTML text."""
    if not html or "<" not in html:
        return html or ""
    soup = BeautifulSoup(html, "html.parser")
    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    for node in list(soup.find_all(True)):
        if getattr(node, "decomposed", False) or node.attrs is None:
            continue
        if node.name == "input" and str(node.get("type") or "").strip().lower() == "hidden":
            node.decompose()
            continue
        style = re.sub(r"\s+", "", str(node.get("style") or "").lower())
        if node.has_attr("hidden") or "display:none" in style or "visibility:hidden" in style:
            node.decompose()
    return str(soup)


def _is_personal_scalar(value: Any) -> bool:
    """Return True for non-blank string or non-bool numeric personal values."""
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        return True
    return isinstance(value, str) and bool(value.strip())


def _normalize_exempt_keys(exempt_keys: Iterable[str] | None) -> frozenset[str]:
    """Normalize a caller-provided exemption collection once per traversal level."""
    if not exempt_keys:
        return frozenset()
    if isinstance(exempt_keys, str):
        return frozenset({normalize_key_name(exempt_keys)})
    return frozenset(normalize_key_name(str(key)) for key in exempt_keys)


def scrub_sensitive_fields(
    obj: Any,
    *,
    depth: int = 8,
    parent_key: str = "",
    strip_html_fields: bool = False,
    exempt_keys: Iterable[str] | None = frozenset(),
    _personal_context: bool = False,
) -> Any:
    """Redact credential/PII keys (including personal-container names), strip HTML, and bound depth.

    ``exempt_keys`` names non-sensitive fields that should not be redacted merely
    because the key also appears in ``PERSONAL_OWNER_CONTAINERS`` (for example, a
    Primo book's ``author``). Exemption is context-scoped: it applies only outside
    a personal-owner context, so ``user.author``, structured ``author.name`` /
    ``author.id``, explicit sensitive-key rules, and personal-container scalars or
    lists remain redacted.
    """
    normalized_exempt = _normalize_exempt_keys(exempt_keys)
    if depth <= 0:
        return (
            "<truncated>"
            if isinstance(obj, (dict, list, tuple, set, frozenset))
            else obj
        )
    if isinstance(obj, (list, tuple, set, frozenset)):
        normalized_parent = normalize_key_name(parent_key) if parent_key else ""
        exempt_parent = normalized_parent in normalized_exempt and not _personal_context
        redact_scalars = (
            bool(normalized_parent)
            and normalized_parent in PERSONAL_OWNER_CONTAINERS
            and not exempt_parent
        )
        return [
            "<redacted>"
            if redact_scalars and _is_personal_scalar(item)
            else scrub_sensitive_fields(
                item,
                depth=depth - 1,
                parent_key=parent_key,
                strip_html_fields=strip_html_fields,
                exempt_keys=normalized_exempt,
                _personal_context=_personal_context,
            )
            for item in obj
        ]
    if isinstance(obj, dict):
        own_key = normalize_key_name(parent_key)
        if own_key in NON_PERSONAL_CONTEXT_CONTAINERS:
            personal_here = False
        elif own_key in PERSONAL_OWNER_CONTAINERS:
            personal_here = True
        elif own_key == "info":
            personal_here = _personal_context
        else:
            personal_here = _personal_context
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            normalized = normalize_key_name(key_str)
            exempt_here = normalized in normalized_exempt and not personal_here
            if is_sensitive_key(key_str) or (
                personal_here
                and (normalized in PERSONAL_NAME_KEYS or normalized in PERSONAL_ID_KEYS)
            ):
                cleaned[key_str] = "<redacted>" if v not in (None, "") else v
            elif (
                normalized in PERSONAL_OWNER_CONTAINERS
                and not exempt_here
                and _is_personal_scalar(v)
            ):
                cleaned[key_str] = "<redacted>"
            elif strip_html_fields and normalized in RICH_TEXT_KEYS and isinstance(v, str):
                cleaned[key_str] = html_to_plain_text(v)
            else:
                cleaned[key_str] = scrub_sensitive_fields(
                    v,
                    depth=depth - 1,
                    parent_key=key_str,
                    strip_html_fields=strip_html_fields,
                    exempt_keys=normalized_exempt,
                    _personal_context=personal_here,
                )
        return cleaned
    return obj
