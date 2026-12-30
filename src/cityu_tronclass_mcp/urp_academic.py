"""Parsers and helpers for additional URP academic services."""

from __future__ import annotations

import re
from collections.abc import Callable
from html.parser import HTMLParser
from itertools import groupby
from typing import Any
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from .config import URP_HOST
from .errors import AppError
from .privacy import (
    STUDENT_UID_TOKEN_RE,
    html_to_plain_text,
    sanitize_path_identifiers,
    scrub_private_text,
    scrub_sensitive_fields,
    strip_hidden_html,
)
from .urp_base import extract_js_json_value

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
    "論文出版年": "publication_year",
    "語言別": "language",
    "論文頁數": "page_count",
    "論文中文題目": "title_cn",
    "論文英文題目": "title_en",
    "中文關鍵詞": "keywords_cn",
    "英文關鍵詞": "keywords_en",
    "電子全文": "fulltext_status",
    "中文摘要": "abstract_cn",
    "英文摘要": "abstract_en",
}

THESIS_DETAIL_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "author": (
        "作者",
        "作者姓名",
        "研究生",
        "學生",
        "学生",
        "author",
        "authors",
        "author name",
        "student",
        "student name",
    ),
    "advisor": (
        "指導教授",
        "指导教授",
        "指導老師",
        "指导老师",
        "指導教師",
        "指导教师",
        "論文指導教授",
        "论文指导教授",
        "指導教授姓名",
        "指导教授姓名",
        "advisor",
        "adviser",
        "advisors",
        "advisers",
        "supervisor",
        "supervisors",
        "thesis advisor",
        "thesis adviser",
        "thesis supervisor",
        "academic advisor",
        "academic adviser",
    ),
    "college": (
        "學院",
        "学院",
        "學院名稱",
        "学院名称",
        "所屬學院",
        "所属学院",
        "院系",
        "college",
        "faculty",
        "school",
        "faculty/college",
        "faculty / college",
        "college/school",
        "college / school",
    ),
    "program": (
        "課程",
        "课程",
        "課程名稱",
        "课程名称",
        "課程類別",
        "课程类别",
        "專業",
        "专业",
        "學系",
        "学系",
        "系所",
        "program",
        "programme",
        "programs",
        "programmes",
        "course",
        "courses",
        "major",
        "department",
        "study programme",
        "study program",
        "degree programme",
        "degree program",
        "programme name",
        "program name",
    ),
    "degree": (
        "學位類別",
        "学位类别",
        "學位",
        "学位",
        "學位種類",
        "学位种类",
        "學位類型",
        "学位类型",
        "學位名稱",
        "学位名称",
        "授予學位",
        "授予学位",
        "degree",
        "degrees",
        "degree type",
        "degree category",
        "degree classification",
        "degree awarded",
        "degree name",
        "type of degree",
        "category of degree",
        "degree level",
    ),
    "graduation_year": (
        "畢業學年度",
        "毕业学年度",
        "畢業年度",
        "毕业年度",
        "畢業年份",
        "毕业年份",
        "學年度",
        "学年度",
        "畢業學年",
        "毕业学年",
        "graduation year",
        "graduation academic year",
        "graduate year",
        "graduate academic year",
        "academic year of graduation",
        "year of graduation",
        "graduating year",
        "academic year",
        "year graduated",
    ),
    "publication_year": (
        "論文出版年",
        "论文出版年",
        "publication year",
        "year of publication",
        "thesis publication year",
    ),
    "language": ("語言別", "语言别", "語言", "语言", "language", "thesis language"),
    "page_count": ("論文頁數", "论文页数", "number of pages", "page count", "thesis pages"),
    "title_cn": (
        "論文中文題目",
        "论文中文题目",
        "論文中文題名",
        "论文中文题名",
        "中文題目",
        "中文题目",
        "中文題名",
        "中文题名",
        "中文論文題目",
        "中文论文题目",
        "thesis title (chinese)",
        "thesis title in chinese",
        "thesis title chinese",
        "chinese thesis title",
        "chinese title of thesis",
        "chinese title of the thesis",
        "thesis chinese title",
        "title (chinese)",
        "title in chinese",
        "chinese title",
        "paper title (chinese)",
        "paper title in chinese",
        "chinese paper title",
        "dissertation title (chinese)",
        "dissertation title in chinese",
        "chinese dissertation title",
    ),
    "title_en": (
        "論文英文題目",
        "论文英文题目",
        "論文英文題名",
        "论文英文题名",
        "英文題目",
        "英文题目",
        "英文題名",
        "英文题名",
        "英文論文題目",
        "英文论文题目",
        "thesis title (english)",
        "thesis title in english",
        "thesis title english",
        "english thesis title",
        "english title of thesis",
        "english title of the thesis",
        "thesis english title",
        "title (english)",
        "title in english",
        "english title",
        "paper title (english)",
        "paper title in english",
        "english paper title",
        "dissertation title (english)",
        "dissertation title in english",
        "english dissertation title",
    ),
    "keywords_cn": (
        "中文關鍵詞",
        "中文关键词",
        "中文關鍵字",
        "中文关键字",
        "論文中文關鍵詞",
        "论文中文关键词",
        "論文中文關鍵字",
        "论文中文关键字",
        "chinese keywords",
        "chinese keyword",
        "keywords (chinese)",
        "keywords in chinese",
        "keyword (chinese)",
        "keywords chinese",
        "chinese key words",
        "key words (chinese)",
        "key words in chinese",
    ),
    "keywords_en": (
        "英文關鍵詞",
        "英文关键词",
        "英文關鍵字",
        "英文关键字",
        "論文英文關鍵詞",
        "论文英文关键词",
        "論文英文關鍵字",
        "论文英文关键字",
        "english keywords",
        "english keyword",
        "keywords (english)",
        "keywords in english",
        "keyword (english)",
        "keywords english",
        "english key words",
        "key words (english)",
        "key words in english",
    ),
    "fulltext_status": (
        "電子全文",
        "电子全文",
        "電子全文狀態",
        "电子全文状态",
        "電子檔",
        "电子档",
        "全文",
        "全文下載",
        "全文下载",
        "electronic full text",
        "electronic full-text",
        "electronic fulltext",
        "e-full text",
        "e full text",
        "full text",
        "full-text",
        "fulltext",
        "full text status",
        "full text availability",
        "availability of electronic full text",
        "electronic full text status",
    ),
    "abstract_cn": (
        "中文摘要",
        "論文中文摘要",
        "论文中文摘要",
        "中文論文摘要",
        "中文论文摘要",
        "chinese abstract",
        "abstract (chinese)",
        "abstract in chinese",
        "chinese abstract of thesis",
        "chinese abstract of the thesis",
    ),
    "abstract_en": (
        "英文摘要",
        "論文英文摘要",
        "论文英文摘要",
        "英文論文摘要",
        "英文论文摘要",
        "english abstract",
        "abstract (english)",
        "abstract in english",
        "english abstract of thesis",
        "english abstract of the thesis",
    ),
}


def _clean_text(value: Any, *, max_chars: int = 8000) -> str:
    if value is None:
        return ""
    return html_to_plain_text(str(value), max_chars=max_chars)


SENSITIVE_TABLE_HEADER_RE = re.compile(
    r"(?:學號|学号|學生姓名|学生姓名|姓名|學生編號|学生编号|申請人|申请人|"
    r"student\s*(?:no\.?|id|number|name)|student_id|student_no|"
    r"e-?mail|email|電郵|电邮|郵箱|邮箱|電子郵件|电子邮件|電子郵箱|电子邮箱|"
    r"電話|电话|手機|手机|聯絡電話|联系电话|phone|mobile|"
    r"身份證|身份证|id\s*card|passport|護照|护照)",
    re.IGNORECASE,
)
# Compound field names such as 中文姓名 and 聯絡電郵 are stronger evidence
# of a key/value form than a status that merely mentions a field (電郵確認).
SENSITIVE_FIELD_SUFFIX_RE = re.compile(SENSITIVE_TABLE_HEADER_RE.pattern + r"$", re.IGNORECASE)
TABLE_HEADER_LABEL_RE = re.compile(
    r"(?:"
    r"科目(?:名稱|代號|編號|類別)?|學分(?:數)?|狀態|備註|"
    r"專業(?:名稱)?|學院(?:名稱)?|學系(?:名稱)?|課程(?:名稱|代號|編號|類別)?|"
    r"年級|班別|年度|年份|學期|成績|分數|等級|學位|類別|項目|日期|時間|地點|"
    r"教室|教師|老師|指導教授|任課老師|論文題目|電子全文|作者|題目|編號|序號|"
    r"名稱|說明|內容|操作|結果|原因|收費項目|收費金額|應繳金額|上傳日期|檔案|"
    r"文件名|性別|出生日期|國籍|籍貫|地址|通訊地址|郵遞區號|監護人|緊急聯絡人|"
    r"階段(?:名稱)?|進度|自傳|系所|分機|修別|選別|必選修(?:別)?|節次|星期|週次|"
    r"上課地點|授課教師|辦公地點|聯絡電話|聯繫電話|電子郵件|電子郵箱|手機|"
    r"修讀模式|修業年限|畢業學年度|入學年份|學籍狀態|註冊狀態|就讀狀態|"
    r"學生類別|聯絡方式|通訊方式|行動電話|住址|戶籍地址|出生地|年齡|"
    r"論文狀態|目前進度|研究方向|專長|主修|副修|班級|組別|導師|輔導老師|"
    r"辦公時間|研究室|實驗室|必修|選修|"
    r"student\s*(?:no\.?|id|number|name)|student_id|student_no|"
    r"name|subject|course|credits?|status|remark|remarks|note|notes|date|time|"
    r"type|category|department|program(?:me)?|year|semester|grade|score|"
    r"teacher|instructor|advisor|supervisor|title|author|email|e-mail|phone|"
    r"mobile|gender|birthday|address|no\.?|seq(?:uence)?|code|class|room|"
    r"location|file(?:name)?|result|reason|fee|amount|action|description"
    r")",
    re.IGNORECASE,
)
_NON_PERSON_NAME_PREFIXES = (
    "Course",
    "Program",
    "Programme",
    "Advisor",
    "Adviser",
    "Supervisor",
    "File",
    "Department",
    "Faculty",
    "College",
    "School",
    "Degree",
    "Thesis",
    "Subject",
    "Category",
    "Field",
    "Report",
    "Document",
)
_NON_PERSON_NAME_PREFIX_PATTERN = "|".join(
    sorted((re.escape(prefix) for prefix in _NON_PERSON_NAME_PREFIXES), key=len, reverse=True)
)
LABELED_PII_RE = re.compile(
    rf"(?P<skip>(?<![A-Za-z0-9_])(?:{_NON_PERSON_NAME_PREFIX_PATTERN})[ \t\r\n]+Name\s*[:：])"
    r"|(?P<label>學號|学号|學生姓名|学生姓名|姓名|學生編號|学生编号|申請人|申请人|"
    r"電郵|电邮|電子郵件|电子邮件|電子郵箱|电子邮箱|郵箱|邮箱|聯絡電話|联系电话|電話|电话|手機|手机|"
    r"身份證|身份证|護照|护照|(?<![A-Za-z0-9_])(?:E-?mail|Name|Student[\s_]*(?:No\.?|ID|Number|Name)|"
    r"Phone|Mobile|ID\s*Card|Passport))"
    r"\s*[:：]\s*(?P<value>[^\n]+)",
    re.IGNORECASE,
)


def _replace_labeled_pii(match: re.Match[str]) -> str:
    if match.group("skip"):
        return match.group(0)
    return f"{match.group('label')}：<redacted>"


def sanitize_student_text(value: Any) -> str:
    """Redact inline labeled PII and standalone student-number tokens in table text."""
    text = "" if value is None else str(value)
    if not text:
        return text
    text = LABELED_PII_RE.sub(_replace_labeled_pii, text)
    return STUDENT_UID_TOKEN_RE.sub("<redacted>", text)


def _is_sensitive_table_header(value: Any) -> bool:
    return bool(SENSITIVE_TABLE_HEADER_RE.search(str(value or "")))


def _clean_label_text(value: Any) -> str:
    return " ".join(str(value or "").split()).strip(":：")


def _looks_like_table_header_label(value: Any) -> bool:
    text = _clean_label_text(value)
    if not text or "@" in text:
        return False
    if _is_sensitive_table_header(text):
        return True
    return TABLE_HEADER_LABEL_RE.fullmatch(text) is not None


def _looks_like_exact_field_label(value: Any) -> bool:
    """Return True for exact field/column labels, not statuses merely containing a keyword."""
    text = _clean_label_text(value)
    if not text or "@" in text:
        return False
    return (
        SENSITIVE_TABLE_HEADER_RE.fullmatch(text) is not None
        or TABLE_HEADER_LABEL_RE.fullmatch(text) is not None
    )


def _redact_vertical_pairs(cells: list[str]) -> list[str]:
    """Redact value cells in `(label, value)` pairs whose label is sensitive."""
    cleaned = list(cells)
    for index in range(0, len(cleaned) - 1, 2):
        if _is_sensitive_table_header(cleaned[index]) and str(cleaned[index + 1]).strip():
            cleaned[index + 1] = "<redacted>"
    return cleaned


class _TableCell(tuple):
    """Keep the public pair shape while tracking HTML table spans."""

    colspan: int
    rowspan: int

    def __new__(cls, text: str, is_th: bool, colspan: int = 1, rowspan: int = 1):
        obj = super().__new__(cls, (text, is_th))
        obj.colspan = min(1000, max(1, int(colspan)))
        obj.rowspan = max(1, int(rowspan))
        return obj


TableCell = _TableCell | tuple[str, bool]


def _html_cell_span(cell: Any, attribute: str) -> int:
    raw = cell.get(attribute) if hasattr(cell, "get") else None
    if raw is None or isinstance(raw, (dict, list, tuple, set)):
        return 1
    text = str(raw).strip()
    if not text.isascii() or not text.isdigit():
        return 1
    try:
        if attribute == "rowspan" and int(text) == 0:
            return 65534
        return max(1, int(text))
    except ValueError:
        return 1


def _table_cell_rows(
    rows: list[Any], cell_text: Callable[[Any, int], str]
) -> list[list[_TableCell]]:
    """Bound spans to their actual row group, including repeated tbody elements."""
    result: list[list[_TableCell]] = []
    for _, group in groupby(rows, key=lambda row: id(row.parent)):
        group_rows = list(group)
        for index, row in enumerate(group_rows):
            remaining = len(group_rows) - index
            cells = [
                _TableCell(
                    cell_text(cell, len(result)),
                    cell.name == "th",
                    _html_cell_span(cell, "colspan"),
                    min(remaining, _html_cell_span(cell, "rowspan")),
                )
                for cell in row.find_all(["th", "td"], recursive=False)
            ]
            # Empty rows still consume a row of any active rowspan.
            result.append(cells)
    return result


def _is_pair_shaped_row(row: list[TableCell]) -> bool:
    """Return True when a row is laid out as one or more `(label, value)` pairs."""
    if len(row) < 2 or len(row) % 2 != 0:
        return False
    return all(str(row[index][0]).strip() for index in range(0, len(row), 2))


def _row_has_label_value_tags(row: list[TableCell]) -> bool:
    """Return True when even cells are `<th>` labels and odd cells are `<td>` values."""
    if len(row) < 2 or len(row) % 2 != 0:
        return False
    return all(
        row[index][1] and not row[index + 1][1] and str(row[index][0]).strip()
        for index in range(0, len(row), 2)
    )


def _row_has_non_header_value(row: list[TableCell]) -> bool:
    if len(row) < 2 or len(row) % 2 != 0:
        return False
    return any(
        str(row[index + 1][0]).strip() and not _looks_like_table_header_label(row[index + 1][0])
        for index in range(0, len(row), 2)
    )


def _is_empty_value_pair_row(row: list[TableCell]) -> bool:
    """Return True for a key/value row whose value cells are all empty."""
    if not _is_pair_shaped_row(row):
        return False
    return all(
        not str(row[index + 1][0]).strip()
        for index in range(0, len(row), 2)
    )


def _is_sensitive_pair_row(row: list[TableCell]) -> bool:
    if not _is_pair_shaped_row(row):
        return False
    for index in range(0, len(row), 2):
        label = str(row[index][0])
        value = str(row[index + 1][0]).strip()
        if not value or not _is_sensitive_table_header(label):
            continue
        if not _looks_like_table_header_label(value):
            return True
    return False


def _looks_like_vertical_pair_row(row: list[str]) -> bool:
    return _is_sensitive_pair_row([(cell, False) for cell in row])


def _orientation_rows(rows: list[list[TableCell]]) -> list[list[TableCell]]:
    nonempty_rows = [
        row for row in rows if row and any(str(text).strip() for text, _ in row)
    ]
    if not nonempty_rows:
        return []
    # Single-cell rows are usually colspan banners or section separators,
    # whether they appear before, between, or after key/value pairs. Ignore
    # them for orientation while retaining them in the sanitized output.
    multi_cell_rows = [row for row in nonempty_rows if len(row) > 1]
    return multi_cell_rows or nonempty_rows


def _looks_like_vertical_pair_table(rows: list[list[TableCell]]) -> bool:
    if not rows:
        return False
    if not all(_is_pair_shaped_row(row) for row in rows):
        return False
    if not any(_is_sensitive_pair_row(row) for row in rows):
        return False
    if all(_row_has_label_value_tags(row) for row in rows):
        # A blank field can also be an empty operation column next to a
        # sensitive header. Require a clear field name in that ambiguous case.
        sensitive_first_row = any(_is_sensitive_table_header(text) for text, _ in rows[0])
        if not sensitive_first_row or any(
            SENSITIVE_FIELD_SUFFIX_RE.search(_clean_label_text(row[index][0]))
            for row in rows[1:]
            for index in range(0, len(row), 2)
            if row[index + 1][0].strip()
        ):
            return True
    if len(rows) > 1:
        later_even_texts = [
            str(row[index][0]).strip()
            for row in rows[1:]
            for index in range(0, len(row), 2)
            if str(row[index][0]).strip()
        ]
        if later_even_texts:
            label_hits = sum(
                1 for text in later_even_texts if _looks_like_exact_field_label(text)
            )
            if label_hits * 2 < len(later_even_texts):
                return False
    return True


def _is_vertical_table(rows: list[list[TableCell]]) -> bool:
    if not rows:
        return False
    effective_rows = _orientation_rows(rows)
    if not effective_rows:
        return False
    first = effective_rows[0]
    first_texts = [str(text).strip() for text, _ in first if str(text).strip()]

    # A row made entirely of `<th>` cells is normally a horizontal header
    # whenever a later row uses non-`<th>` cells. Keep this guard ahead of the
    # empty-value pair heuristic: even-column horizontal headers can contain
    # empty operation `<th>` cells, which would otherwise look like an empty
    # key/value row and bypass column-level redaction. Legacy all-`<th>`
    # vertical tables still fall through because every row uses `<th>`.
    if (
        first
        and all(is_th for _, is_th in first)
        and not all(all(is_th for _, is_th in row) for row in effective_rows)
    ):
        return _looks_like_vertical_pair_table(effective_rows)

    if _is_empty_value_pair_row(first):
        # Empty operation columns look like blank form values. Require later
        # label/value evidence before treating these rows as a vertical form.
        return _looks_like_vertical_pair_table(effective_rows)
    if _row_has_label_value_tags(first) and _row_has_non_header_value(first):
        return True

    # A first row whose cells all read like column labels is a horizontal
    # header row. Decide this from the first row only: a later data cell such
    # as "電郵確認" must never flip a horizontal table into vertical mode.
    if first_texts and all(_looks_like_table_header_label(text) for text in first_texts):
        # Exception: every row is a key/value pair and later rows are clearly
        # sensitive pairs keyed by field labels, e.g. ['修別', '必修'] followed
        # by ['姓名', '陳大文'] and ['電郵', '...'].
        return _looks_like_vertical_pair_table(effective_rows)
    # A single header-only row with a majority of recognized column labels (and
    # one unknown label) is still a horizontal header. Genuine single-row
    # vertical key/value tables such as ["姓名", "張三"] have at most half of
    # their cells matching header words and remain vertical below.
    if len(effective_rows) == 1 and first_texts:
        header_hits = sum(
            1 for text in first_texts if _looks_like_exact_field_label(text)
        )
        if header_hits * 2 > len(first_texts):
            return False
    # Content fallback for legacy tables without th/td semantics, including
    # keyword-valued key/value rows and tables with leading banner rows.
    return _looks_like_vertical_pair_table(effective_rows)


def _redact_vertical_rows(rows: list[list[TableCell]]) -> list[list[str]]:
    return [
        _redact_vertical_pairs([sanitize_student_text(text) for text, _ in row])
        for row in rows
    ]


def _horizontal_header_index(rows: list[list[TableCell]]) -> int:
    first_nonempty = None
    for index, row in enumerate(rows):
        if not any(text for text, _ in row):
            continue
        if len(row) > 1:
            return index
        if first_nonempty is None:
            first_nonempty = index
    return first_nonempty or 0


def _sanitize_horizontal_rows(rows: list[list[TableCell]]) -> list[list[str]]:
    header_index = _horizontal_header_index(rows)
    # Track logical columns without expanding the output or duplicating cell values.
    sensitive: set[int] = set()
    occupied_until: dict[int, int] = {}
    cleaned_rows: list[list[str]] = []
    header_until = 0
    table_width = 0
    for index, row in enumerate(rows):
        header = index == header_index or (
            index < header_until and bool(row) and (
                all(is_th for _, is_th in row)
                or all(_looks_like_table_header_label(text) for text, _ in row if text)
            )
        )
        if not header and any(text for text, _ in row):
            header_until = 0
        column = 0
        cleaned = []
        for cell in row:
            while occupied_until.get(column, 0) > index:
                column += 1
            width = getattr(cell, "colspan", 1)
            height = getattr(cell, "rowspan", 1)
            columns = range(column, column + width)
            if height > 1:
                occupied_until.update(dict.fromkeys(columns, index + height))
            text = sanitize_student_text(cell[0])
            if header:
                # A higher header can span several levels of unmerged cells.
                header_until = max(header_until, index + height, index + (2 if width > 1 else 1))
                if _is_sensitive_table_header(text):
                    sensitive.update(columns)
            elif (
                index > header_index
                and not (len(row) == 1 and column == 0 and width > 1 and width >= table_width)
                and text.strip() and not sensitive.isdisjoint(columns)
            ):
                text = "<redacted>"
            cleaned.append(text)
            column += width
        table_width = max(table_width, column)
        cleaned_rows.append(cleaned)
    return cleaned_rows


def _sanitize_cell_rows(rows: list[list[TableCell]]) -> list[list[str]]:
    if not rows:
        return []
    if _is_vertical_table(rows):
        return _redact_vertical_rows(rows)
    return _sanitize_horizontal_rows(rows)


def sanitize_table_cell_rows(rows: list[list[TableCell]]) -> list[list[str]]:
    """Sanitize a table whose rows retain `(text, is_th)` HTML cell semantics."""
    return _sanitize_cell_rows(rows)


def sanitize_table_with_headers(
    headers: list[str],
    rows: list[list[str]],
) -> tuple[list[str], list[list[str]]]:
    """Mask sensitive columns (student ID/name) and student identifiers in table output."""
    return sanitize_table_with_header_cells(
        [(header, False) for header in headers],
        [[(cell, False) for cell in row] for row in rows],
    )


def sanitize_table_with_header_cells(
    headers: list[TableCell],
    rows: list[list[TableCell]],
) -> tuple[list[str], list[list[str]]]:
    """Sanitize a table while preserving `<th>`/`<td>` semantics for orientation checks."""
    grid = [headers, *rows]
    cleaned_grid = _sanitize_cell_rows(grid)
    if not cleaned_grid:
        return [], []
    return cleaned_grid[0], cleaned_grid[1:]


def sanitize_table_rows(rows: list[list[str]]) -> list[list[str]]:
    """Mask sensitive columns/labels in a table whose first row is its header row."""
    if not rows:
        return []
    return _sanitize_cell_rows([[(cell, False) for cell in row] for row in rows])


def format_semester_code(value: Any) -> str:
    code = str(value or "").strip()
    return SEMESTER_LABELS.get(code, code)


def extract_js_json_assignment(html: str, variable: str) -> Any:
    """Read a JSON collection assigned to an active script variable."""
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(variable)}\s*=\s*(?=[{{\[])"
    return extract_js_json_value(html, pattern)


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
                "is_latest": _portal_flag(item.get("Sdrg_NewestStatus")) is True,
            }
        )
    return {"count": len(records), "records": records}


def _portal_flag(value: Any) -> bool | None:
    """Do not interpret a nonempty string such as 'false' as permission."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, str)):
        return {"true": True, "false": False, "1": True, "0": False}.get(str(value).strip().casefold())
    return None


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
        has_score = _portal_flag(item.get("IsScoreExist"))
        can_download = _portal_flag(item.get("CanDownloadTranscript"))
        if can_download:
            downloadable_count += 1
        if has_score is None or can_download is None or (not has_score and can_download):
            status_text = "狀態待核實"
        elif not has_score:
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
                "has_score": has_score is True,
                "can_download_transcript": can_download is True,
                "download_status": status_text,
                "is_latest": _portal_flag(item.get("SdrgNewestStatus")) is True,
                "open_date": _clean_text(item.get("OpenDate"), max_chars=80),
            }
        )

    limited_semesters: list[dict[str, Any]] = []
    if isinstance(limited_raw, list):
        for item in limited_raw:
            if isinstance(item, dict) and _portal_flag(item.get("IsLimitedCheckScore")) is True:
                limited_semesters.append(
                    {
                        "academic_year": item.get("SemeYear"),
                        "semester": format_semester_code(item.get("Semester")),
                    }
                )

    return {
        "transcript_count": len(transcripts),
        "downloadable_count": downloadable_count,
        "pending_survey_warning": bool(limited_semesters)
        or "尚有未完成的問卷" in strip_hidden_html(html),
        "score_view_limited_semesters": limited_semesters,
        "transcripts": transcripts,
    }


def _direct_table_rows(table: Any) -> list[Any]:
    rows: list[Any] = []
    for child in table.children:
        name = getattr(child, "name", None)
        if name == "tr":
            rows.append(child)
        elif name in {"thead", "tbody", "tfoot"}:
            rows.extend(child.find_all("tr", recursive=False))
    return rows


def _cell_text_without_nested_tables(cell: Any, *, max_chars: int) -> str:
    if cell.find("table") is None:
        return _clean_text(cell.get_text(" ", strip=True), max_chars=max_chars)
    fragment = BeautifulSoup(str(cell), "html.parser")
    for nested in fragment.find_all("table"):
        if nested.find_parent("table") is None:
            nested.decompose()
    return _clean_text(fragment.get_text(" ", strip=True), max_chars=max_chars)


THESIS_NO_PLAN_MARKERS = (
    "目前暫無計畫",
    "暫無計畫",
    "目前暫無計劃",
    "暫無計劃",
    "暫无计划",
    "目前暂无计划",
    "暂无计划",
    "尚無計畫",
    "尚無計劃",
    "尚无计划",
)
THESIS_NO_PLAN_EN_RE = re.compile(
    r"\bno[\s-]+(?:thesis[\s-]+)?plans?\b",
    re.IGNORECASE,
)


def _has_thesis_no_plan_marker(value: Any) -> bool:
    text = " ".join(str(value or "").split())
    if not text:
        return False
    if any(marker in text for marker in THESIS_NO_PLAN_MARKERS):
        return True
    return bool(THESIS_NO_PLAN_EN_RE.search(text))


def parse_thesis_plan_html(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    content = soup.select_one("#content-body") or soup.select_one(".contentpanel") or soup.body
    if content is None:
        raise AppError("urp_parse_error", "未能解析論文計劃頁面。")
    tables: list[dict[str, Any]] = []

    def _is_no_plan_placeholder_table(
        headers: list[TableCell], rows: list[list[TableCell]]
    ) -> bool:
        body_texts = [
            str(text).strip()
            for row in rows
            for text, _ in row
            if text and str(text).strip()
        ]
        if body_texts:
            return all(_has_thesis_no_plan_marker(text) for text in body_texts)
        header_texts = [
            str(text).strip()
            for text, _ in headers
            if text and str(text).strip()
        ]
        return bool(header_texts) and all(
            _has_thesis_no_plan_marker(text) for text in header_texts
        )

    for table in content.find_all("table")[:10]:
        rows = _direct_table_rows(table)
        if not rows:
            continue
        raw_headers, *raw_rows = _table_cell_rows(
            rows[:101],
            lambda cell, index: _cell_text_without_nested_tables(cell, max_chars=100 if index == 0 else 300),
        )
        if not any(text for text, _ in raw_headers) and not raw_rows:
            continue
        if _is_no_plan_placeholder_table(raw_headers, raw_rows):
            continue
        headers, body_rows = sanitize_table_with_header_cells(raw_headers, raw_rows)
        body_rows = [row for row in body_rows if any(row)]
        if any(headers) or body_rows:
            tables.append({"headers": headers, "rows": body_rows})

    text = " ".join(content.get_text(" ", strip=True).split())
    has_no_plan_copy = _has_thesis_no_plan_marker(text)
    if has_no_plan_copy and tables and not any(table["rows"] for table in tables):
        # A normal-looking header-only table is an empty placeholder when the
        # page explicitly says there is no plan. Without that copy, preserve
        # the legacy header-only table result (has_plan=True).
        tables = []
    no_plan = has_no_plan_copy and not tables

    links: list[dict[str, str]] = []
    seen_links: set[str] = set()
    for link in content.find_all("a", href=True):
        href = str(link.get("href") or "").strip()
        if not href:
            continue
        try:
            parsed = urlparse(href)
        except ValueError:
            continue
        scheme = (parsed.scheme or "").lower()
        if parsed.netloc:
            host = (parsed.hostname or "").lower().rstrip(".")
            if scheme != "https" or host != URP_HOST:
                continue
            path = parsed.path or ""
        else:
            if scheme:
                continue
            path = parsed.path or href.split("?", 1)[0].split("#", 1)[0]
        if not path.startswith("/thesisManagement/"):
            continue
        if any(part in href for part in ("SetLanguage", "Manual", "Manual_MCU")):
            continue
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
        try:
            parsed = urlparse(href)
        except ValueError:
            continue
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
        count_match = re.search(r"\[([0-9]+)\]", label_raw)
        count = int(count_match.group(1)) if count_match else None
        label = re.sub(r"\s*\[[0-9]+\]\s*$", "", label_raw).strip()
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


THESIS_SEARCH_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "title": (
        "論文題目",
        "论文题目",
        "論文名稱",
        "论文名称",
        "論文標題",
        "论文标题",
        "論文中文題目",
        "论文中文题目",
        "題目",
        "题目",
        "題名",
        "题名",
        "thesis title",
        "thesis name",
        "paper title",
        "dissertation title",
        "title",
    ),
    "author": (
        "作者",
        "研究生",
        "學生",
        "学生",
        "author",
        "authors",
        "student",
        "student name",
    ),
    "advisor": (
        "指導教授",
        "指导教授",
        "指導老師",
        "指导老师",
        "指導教師",
        "指导教师",
        "論文指導教授",
        "论文指导教授",
        "advisor",
        "adviser",
        "advisors",
        "advisers",
        "supervisor",
        "supervisors",
        "thesis advisor",
        "thesis adviser",
    ),
    "year": (
        "年度",
        "年份",
        "學年度",
        "学年度",
        "畢業年度",
        "毕业年度",
        "year",
        "academic year",
        "graduation year",
    ),
    "degree": (
        "學位",
        "学位",
        "學位類別",
        "学位类别",
        "學位種類",
        "学位种类",
        "degree",
        "degree type",
        "degree awarded",
    ),
    "fulltext": (
        "電子全文",
        "电子全文",
        "全文",
        "電子檔",
        "电子档",
        "全文下載",
        "全文下载",
        "full text",
        "fulltext",
        "full-text",
        "electronic full text",
        "full text download",
    ),
}


def _normalize_thesis_header_label(value: Any) -> str:
    return re.sub(r"[\W_]+", "", _clean_text(value, max_chars=80).casefold())


def _thesis_search_header_field(label: Any) -> str | None:
    normalized = _normalize_thesis_header_label(label)
    if not normalized:
        return None
    for field_name, aliases in THESIS_SEARCH_HEADER_ALIASES.items():
        for alias in aliases:
            if normalized == _normalize_thesis_header_label(alias):
                return field_name
    matches: list[tuple[int, str]] = []
    for field_name, aliases in THESIS_SEARCH_HEADER_ALIASES.items():
        for alias in aliases:
            normalized_alias = _normalize_thesis_header_label(alias)
            if normalized_alias and normalized_alias in normalized:
                matches.append((len(normalized_alias), field_name))
    if not matches:
        return None
    # Prefer the most specific alias so bilingual or annotated headers still map
    # to the intended column (for example "Degree Title Type" -> degree).
    return max(matches, key=lambda item: item[0])[1]


_THESIS_ERROR = re.compile(
    r"對不起|对不起|[網网][路絡络][問问][題题]|系[統统](?:[錯错][誤误]|[異异]常)|"
    r"(?:查[詢询]|[檢检]索)(?:失[敗败]|(?:[發发]生)?[錯错][誤误])|"
    r"\b(?:search failed|(?:internal server|system|network|search) error|service unavailable)\b",
    re.I,
)
_THESIS_SEARCH_HEADING = re.compile(r"(?:(?:[檢检]索|查[詢询]|搜[尋寻索])[結结]果|search results)\s*$", re.I)
_THESIS_EMPTY = re.compile(
    r"(?:查[無无]|[沒没]有|[暫暂]?[無无]|未找到)(?:符合[條条]件的?)?(?:[資资]料|[記记][錄录]|"
    r"[論论]文|(?:查[詢询])?[結结]果)|no (?:matching )?(?:records|results|data)(?: found| available in table)?",
    re.I,
)
_THESIS_TOTAL = re.compile(
    r"(?:共(?:[計计有]|找到)?|[總总][計计])\s*([0-9][0-9,]{0,18})\s*[筆笔條条篇項项]|"
    r"\b(?:of|total\s*:?)\s*([0-9][0-9,]{0,18})\s*(?:entries|records|results|items)\b",
    re.I,
)
_THESIS_PAGE = re.compile(
    r"(?:第\s*|\bpage\s+)([0-9]{1,9})\s*(?:[頁页][\s,，]*共|of|/)\s*([0-9]{1,9})(?:\s*[頁页])?",
    re.I,
)


class _ThesisTableBoundary(HTMLParser):
    """Check the source before BeautifulSoup implicitly closes a truncated table."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.closed = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table" and (self.depth or dict(attrs).get("id") == "tblList"):
            self.depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self.depth:
            self.depth -= 1
            if not self.depth:
                self.closed = True


def _check_thesis_message(text: str) -> None:
    # Inline markup can split a single CJK word into separate text nodes.
    text = re.sub(r"(?<=[\u3400-\u9fff]) (?=[\u3400-\u9fff])", "", " ".join(text.split()))
    if _THESIS_ERROR.search(text):
        raise AppError(
            "thesis_search_failed",
            "URP 論文庫查詢端點回傳系統錯誤，無法確認本次結果。",
            hint="可改用學院／學科瀏覽（faculty / subject）或直接查看論文詳情。",
        )


def _thesis_result_identifier(title_cell: Any) -> int | None:
    links = title_cell.find_all("a", href=True)
    if not links:
        return None
    error = AppError("urp_parse_error", "論文庫結果含無法確認的論文詳情連結。")
    if len(links) != 1:
        raise error
    href = str(links[0]["href"])
    try:
        url = urlparse(href)
    except ValueError as exc:
        raise error from exc
    trusted_url = url.scheme == "https" and url.netloc.lower() in {URP_HOST, f"{URP_HOST}:443"}
    if (
        href.startswith("//")
        or any(ord(c) <= 0x20 for c in href)
        or url.params
        or ((url.scheme or url.netloc) and not trusted_url)
    ):
        raise error
    match = re.fullmatch(r"(?:/thesisManagement/ThesBase/|/?)TopicDetail/([0-9]{1,19})/?", url.path)
    if not match or not (identifier := int(match[1])):
        raise error
    return identifier


def _thesis_coverage(
    soup: BeautifulSoup, outside: str, count: int, category_count: int | None, explicit_empty: bool
) -> dict[str, Any]:
    """Only look for upstream paging evidence outside the bibliographic rows."""
    totals = {int((match[1] or match[2]).replace(",", "")) for match in _THESIS_TOTAL.finditer(outside)}
    reported = next(iter(totals)) if len(totals) == 1 else None
    next_page = previous_page = False
    for current, last in _THESIS_PAGE.findall(outside):
        next_page |= int(current) < int(last)
        previous_page |= int(current) > 1
    for node in soup.select("a, link, button"):
        if any(
            item.has_attr("disabled")
            or item.get("aria-disabled") == "true"
            or "disabled" in item.get("class", [])
            for item in (node, *node.parents)
        ):
            continue
        classes = set(node.get("class", []))
        rels = set(node.get("rel", [])) | classes
        label = str(node.get("aria-label") or node.get_text(strip=True)).strip().casefold()
        next_page |= "next" in rels or label in {"下一頁", "下一页", "next", "next page"}
        previous_page |= bool(rels & {"prev", "previous"}) or label in {
            "上一頁",
            "上一页",
            "prev",
            "previous",
        }
    issues = []
    if next_page:
        issues.append("upstream_next_page")
    if previous_page:
        issues.append("upstream_previous_page")
    if len(totals) > 1:
        issues.append("conflicting_reported_totals")
    if reported is not None and reported != count:
        issues.append("reported_total_mismatch")
    if category_count is not None and category_count != count:
        issues.append("category_count_mismatch")
    confirmed = explicit_empty or reported == count or category_count == count
    return {
        "scope": "fetched_result_table",
        "fetched_count": count,
        "reported_total": reported,
        "category_count": category_count,
        "has_next_page": next_page or None,
        "has_previous_page": previous_page or None,
        "complete": False if issues else True if confirmed else None,
        "issues": issues,
        "notice": "total_results 僅計已取得表格內的匹配筆數。offset 僅在此範圍分頁，未讀取其他頁或驗證全庫。",
    }


def parse_thesis_search_result_html(
    html: str, *, include_coverage: bool = False, category_count: int | None = None
) -> dict[str, Any]:
    soup = BeautifulSoup(strip_hidden_html(html), "html.parser")
    for hidden in soup.select('[aria-hidden="true"]'):
        hidden.decompose()
    tables = [table.extract() for table in soup.select("table#tblList")]
    for table in tables:
        for caption in table.find_all("caption"):
            soup.append(caption.extract())
    outside = " ".join(soup.get_text(" ", strip=True).split())
    # A query such as "network error" may appear in a result heading. An
    # explicit error banner still takes precedence, even beside that heading.
    for alert in soup.select("[role=alert], .alert-danger, .error"):
        _check_thesis_message(alert.get_text(" ", strip=True))
    messages = []
    for text in soup.strings:
        heading = text.find_parent(["title", "h1", "h2", "h3", "h4", "h5", "h6"])
        if heading and _THESIS_SEARCH_HEADING.search(heading.get_text(" ", strip=True)):
            continue
        messages.append(text)
    _check_thesis_message(" ".join(messages))
    boundary = _ThesisTableBoundary()
    boundary.feed(html)
    boundary.close()
    if len(tables) != 1 or not boundary.closed or boundary.depth:
        raise AppError("urp_parse_error", "無法確認完整且唯一的論文庫查詢結果表格。")
    table = tables[0]
    table_rows = table.find_all("tr")
    if not table_rows or table.find("table"):
        raise AppError("urp_parse_error", "論文庫查詢結果表格為空或結構異常。")
    for message in table.select("[role=alert], .alert-danger, [colspan]"):
        _check_thesis_message(message.get_text(" ", strip=True))
    headers = [
        _clean_text(cell.get_text(" ", strip=True), max_chars=50)
        for cell in table_rows[0].find_all(["th", "td"], recursive=False)
    ]
    col: dict[str, int] = {}
    for idx, name in enumerate(headers):
        field_name = _thesis_search_header_field(name)
        if field_name is not None and field_name not in col:
            col[field_name] = idx
    if "title" not in col or len(headers) < 4:
        raise AppError("urp_parse_error", "未能識別論文庫查詢結果的標題欄位。")

    def _cell_text(cells: list[Any], field_name: str, max_chars: int = 120) -> str:
        idx = col.get(field_name)
        if idx is None:
            return ""
        return _clean_text(cells[idx].get_text(" ", strip=True), max_chars=max_chars)

    results: list[dict[str, Any]] = []
    explicit_empty = False
    rows = table_rows[1:]
    for row in rows:
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) == 1:
            message = cells[0].get_text(" ", strip=True).strip("。.!！")
            _check_thesis_message(message)
            if len(rows) == 1 and _THESIS_EMPTY.fullmatch(message):
                explicit_empty = True
                continue
        if len(cells) != len(headers) or any(
            cell.get(attr, "1") != "1" for cell in cells for attr in ("colspan", "rowspan")
        ):
            raise AppError("urp_parse_error", "論文庫查詢結果有殘缺或錯位的資料列。")
        if (
            all(cell.name == "th" for cell in cells)
            and [_clean_text(cell.get_text(" ", strip=True), max_chars=50) for cell in cells] == headers
        ):
            continue
        title_cell = cells[col["title"]]
        title = _clean_text(title_cell.get_text(" ", strip=True), max_chars=500)
        if not re.sub(r"[\s\u200b-\u200f\ufeff]", "", title):
            raise AppError("urp_parse_error", "論文庫查詢結果含空白題目。")
        thesis_id = _thesis_result_identifier(title_cell)
        results.append(
            {
                "thesis_id": thesis_id,
                "title": title,
                "author": _cell_text(cells, "author"),
                "advisor": _cell_text(cells, "advisor"),
                "year": _cell_text(cells, "year", 20),
                "degree": _cell_text(cells, "degree", 40),
                "fulltext_status": _cell_text(cells, "fulltext"),
            }
        )
    coverage = _thesis_coverage(soup, outside, len(results), category_count, explicit_empty)
    payload = {"total_results": len(results), "results": results}
    if include_coverage or coverage["complete"] is not None:
        payload["coverage"] = coverage
    return payload


def _normalize_thesis_detail_label(value: Any) -> str:
    text = " ".join(str(value or "").split())
    text = text.casefold()
    text = re.sub(r"[\s:：]+$", "", text).strip()
    return text.replace("（", "(").replace("）", ")").replace("－", "-")


def _build_thesis_detail_field_lookup() -> dict[str, str]:
    lookup: dict[str, str] = {}
    for label, field_name in THESIS_DETAIL_FIELD_MAP.items():
        normalized = _normalize_thesis_detail_label(label)
        lookup[normalized] = field_name
        lookup[normalized.replace(" ", "")] = field_name
    for field_name, aliases in THESIS_DETAIL_FIELD_ALIASES.items():
        for alias in aliases:
            normalized = _normalize_thesis_detail_label(alias)
            if not normalized:
                continue
            for candidate in {normalized, normalized.replace(" ", "")}:
                existing = lookup.get(candidate)
                if existing is not None and existing != field_name:
                    raise ValueError(f"ambiguous thesis detail label alias: {alias!r}")
                lookup[candidate] = field_name
    return lookup


THESIS_DETAIL_FIELD_LOOKUP = _build_thesis_detail_field_lookup()


def _thesis_detail_field_key(label: Any) -> str | None:
    normalized = _normalize_thesis_detail_label(label)
    if not normalized:
        return None
    key = THESIS_DETAIL_FIELD_LOOKUP.get(normalized)
    if key is not None:
        return key
    return THESIS_DETAIL_FIELD_LOOKUP.get(normalized.replace(" ", ""))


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
        label = label_el.get_text(" ", strip=True)
        key = _thesis_detail_field_key(label)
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


def _ensure_graduation_status_not_error_envelope(payload: dict[str, Any]) -> None:
    context = "URP 畢業狀態"
    error_message = f"{context}回傳錯誤資料，無法確認畢業文件下載資格。"
    entries = [
        (re.sub(r"[^a-z0-9]", "", key.casefold()), value)
        for key, value in payload.items()
        if isinstance(key, str)
    ]
    normalized_keys = {key for key, _ in entries}
    true_tokens = {"true", "1", "yes", "y", "ok", "success", "succeeded"}
    false_tokens = {"false", "0", "no", "n", "failed", "fail", "error", "ko"}
    error_status_tokens = {
        "error",
        "errors",
        "failed",
        "fail",
        "failure",
        "ko",
        "unauthorized",
        "forbidden",
    }
    uri_scheme_re = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)

    def _is_problem_type_value(value: Any) -> bool:
        if not isinstance(value, str):
            return False
        token = value.strip()
        if not token:
            return False
        if token.startswith(("/", "./", "../")) or uri_scheme_re.match(token):
            return True
        normalized_type = re.sub(r"[^a-z0-9]", "", token.casefold())
        return normalized_type in {
            "problem",
            "problemdetail",
            "problemdetails",
            "rfc7807",
        }

    for key, value in entries:
        if key in {"success", "ok", "issuccess"}:
            failed = False
            if value is False:
                failed = True
            elif value is None or isinstance(value, bool):
                pass
            elif isinstance(value, (int, float)):
                failed = value == 0
            elif isinstance(value, str):
                token = value.strip().lower()
                failed = token in false_tokens or (bool(token) and token not in true_tokens)
            else:
                failed = True
            if failed:
                raise AppError("urp_parse_error", error_message)

        if key in {"error", "errors", "errormessage"} and value not in (
            None,
            False,
            0,
            "",
            [],
            {},
        ):
            raise AppError("urp_parse_error", error_message)

        if key in {"errorcode", "errcode"} and value not in (None, False, 0, "", [], {}):
            if isinstance(value, str):
                token = value.strip().lower()
                if token in {"", "0", "ok", "success"} or re.fullmatch(r"[+-]?0+", token):
                    continue
            raise AppError("urp_parse_error", error_message)

    if (
        any(
            key in {"problemdetails", "problem", "rfc7807"}
            and value not in (None, False, "", [], {})
            for key, value in entries
        )
        or (
            any(
                _is_problem_type_value(value)
                for key, value in entries
                if key == "type"
            )
            and normalized_keys & {"title", "detail", "instance", "traceid"}
        )
    ):
        raise AppError("urp_parse_error", error_message)

    for key, value in entries:
        if key == "status" and isinstance(value, str):
            token = value.strip().lower()
            if token in error_status_tokens:
                raise AppError("urp_parse_error", error_message)
            if token and re.fullmatch(r"[+-]?[0-9]+", token):
                numeric = int(token)
                if not (numeric == 0 or 200 <= numeric < 300):
                    raise AppError("urp_parse_error", error_message)
            continue
        if key not in {"code", "status", "statuscode", "httpstatus", "httpcode"}:
            continue
        if value is None:
            continue
        failed = False
        if isinstance(value, bool):
            failed = value is False
        elif isinstance(value, (int, float)):
            failed = not (value == 0 or 200 <= value < 300)
        elif isinstance(value, str):
            token = value.strip().lower()
            if not token or token in {"ok", "success", "succeeded", "true"}:
                failed = False
            elif re.fullmatch(r"[+-]?[0-9]+", token):
                numeric = int(token)
                failed = not (numeric == 0 or 200 <= numeric < 300)
            else:
                failed = True
        else:
            failed = True
        if failed:
            raise AppError("urp_parse_error", error_message)


def parse_graduation_status(payload: Any) -> dict[str, Any]:
    error_message = "URP 畢業狀態回傳格式異常，無法確認畢業文件下載資格。"
    messages = {
        "graduated": "可下載畢業文件",
        "notGraduated": "僅開放畢業學生下載",
        "outOfThreshold": "此功能不適用",
    }
    if isinstance(payload, dict):
        _ensure_graduation_status_not_error_envelope(payload)
        raw_status = payload.get("status")
        if raw_status is None or raw_status == "":
            raw_status = payload.get("Status")
        if not isinstance(raw_status, str):
            raise AppError("urp_parse_error", error_message)
        status = raw_status.strip()
        # Do not let key order or casing turn contradictory evidence into permission.
        for key, value in payload.items():
            if not isinstance(key, str):
                continue
            field = re.sub(r"[^a-z0-9]", "", key.casefold())
            if (
                field == "status"
                and value not in (None, "")
                and (not isinstance(value, str) or value.strip() != status)
            ):
                raise AppError("urp_parse_error", error_message)
            if field in {"eligible", "iseligible", "downloadable", "candownload"} and (
                not isinstance(value, bool) or value != (status == "graduated")
            ):
                raise AppError("urp_parse_error", error_message)
    elif isinstance(payload, str):
        status = payload.strip()
        # Some deployments return a string enclosed in one additional quote pair.
        if status.startswith('"') and status.endswith('"'):
            status = status[1:-1].strip()
    else:
        raise AppError("urp_parse_error", error_message)
    if not status or '"' in status or status.casefold() in {"null", "undefined", "none"}:
        raise AppError("urp_parse_error", error_message)
    if not status.isascii():
        raise AppError("urp_parse_error", error_message)
    lowered_status = status.casefold()
    if any(
        token in lowered_status
        for token in (
            "error",
            "failed",
            "failure",
            "unauthorized",
            "forbidden",
            "denied",
        )
    ):
        raise AppError("urp_parse_error", error_message)
    try:
        _ensure_graduation_status_not_error_envelope({"status": status})
    except AppError:
        raise AppError("urp_parse_error", error_message) from None
    return {
        "status": status,
        "eligible": status == "graduated",
        "message": messages.get(status, ""),
    }


def parse_graduation_documents(payload: Any) -> list[dict[str, Any]]:
    error_message = "URP 畢業文件清單格式異常。"
    if not isinstance(payload, list):
        raise AppError("unexpected_upstream_schema", error_message)
    documents: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict) or not isinstance(item.get("Para_PhsiName"), str):
            raise AppError("unexpected_upstream_schema", error_message)
        # This identifier will be used as a single path component for issuance.
        document_id = item["Para_PhsiName"].strip()
        if not re.fullmatch(r"[\w~-][\w.~-]*", document_id):
            raise AppError("unexpected_upstream_schema", error_message)
        for key in ("Para_DispName", "Para_DispNameInEnglish"):
            if item.get(key) is not None and not isinstance(item[key], str):
                raise AppError("unexpected_upstream_schema", error_message)
        documents.append(
            {
                "document_id": document_id,
                "name": _clean_text(item.get("Para_DispName"), max_chars=120),
                "name_en": _clean_text(item.get("Para_DispNameInEnglish"), max_chars=160),
                "iso": _clean_text(item.get("Para_ISO"), max_chars=20),
            }
        )
    return scrub_sensitive_fields(documents)


def sanitize_survey_text(value: str, max_chars: int = 300) -> str:
    """Clean a whole bounded label before clipping it mid-address or mid-token."""
    text = _clean_text(value[:4096], max_chars=4096)
    text = scrub_private_text(text, "<redacted>")
    text = re.sub(r"(?i)(?:\.\.?/|/|(?<![a-z0-9]))downloads?[/?#][^\s<>]+", "<redacted>", text)
    return sanitize_student_text(text)[:max_chars]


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
            if isinstance(value, str):
                output[target] = sanitize_survey_text(value)
            elif (type(value) is int and target != "name") or (
                target == "is_expired" and isinstance(value, bool)
            ):
                output[target] = value

    def target_fields(target: dict[str, Any]) -> dict[str, Any]:
        tid = target.get("targetId")
        if isinstance(tid, str):
            tid = sanitize_survey_text(tid)
        name = target.get("name")
        return {
            "target_id": tid if type(tid) in (int, str) else None,
            "name": sanitize_survey_text(name, 200) if isinstance(name, str) else "",
        }

    targets = item.get("targets")
    if isinstance(targets, dict):
        output["target"] = target_fields(targets)
    elif isinstance(targets, list):
        output["targets"] = [target_fields(t) for t in targets[:20] if isinstance(t, dict)]
        if len(targets) > 20:
            output["targets_truncated"] = True
    return scrub_sensitive_fields(output)


def _check_student_survey_page(payload: dict[str, Any], count: int, *, depth: int = 0) -> None:
    """Refuse to treat partial envelopes as a complete personal count."""
    error = AppError("urp_parse_error", "URP 問卷清單不完整，無法確認問卷總數。")
    if depth > 4:
        raise error
    for name, value in payload.items():
        key = re.sub(r"[^a-z0-9]", "", str(name).casefold())
        if key in {"meta", "metadata", "pagination", "paging", "pageinfo", "pager", "links"} or (
            key == "page" and isinstance(value, dict)
        ):
            if not isinstance(value, dict):
                raise error
            _check_student_survey_page(value, count, depth=depth + 1)
            continue
        if key in {"items", "plans", "data"}:
            continue
        token = str(value).strip().casefold() if type(value) in (bool, str, int) else ""
        if key in {"count", "total", "totalcount", "totalitems", "totalrecords", "totalelements"}:
            complete = token == str(count)
        elif key in {"pages", "pagecount", "totalpages", "lastpage"}:
            complete = token == "1" or (token == "0" and not count)
        elif key in {"page", "currentpage", "pagenumber", "pageno", "current"}:
            complete = token == "1"
        elif key in {"offset", "skip", "startindex", "pageindex"}:
            complete = token == "0"
        elif key in {
            "hasmore", "hasmorepages", "hasnext", "hasnextpage", "hasprevious", "haspreviouspage", "truncated"
        }:
            complete = token in {"false", "0"}
        elif key in {
            "next", "nextpage", "nextpagetoken", "nextcursor", "continuationtoken", "previous", "nextpageurl"
        }:
            complete = value is None or value is False or value == ""
        elif key in {"complete", "iscomplete", "islastpage"}:
            complete = token in {"true", "1"}
        else:
            continue
        if not complete:
            raise error


def parse_survey_plans(payload: Any, *, student_list: bool = False) -> list[dict[str, Any]]:
    if not isinstance(payload, (dict, list)):
        raise AppError("urp_parse_error", "URP 問卷端點回傳格式異常，無法確認問卷狀態。")
    if isinstance(payload, list):
        items = payload
    else:
        entries = [
            (re.sub(r"[^a-z0-9]", "", key.casefold()), value)
            for key, value in payload.items()
            if isinstance(key, str)
        ]
        normalized_keys = {key for key, _ in entries}

        # The success and ok flags are independent; a null success value must
        # not hide an explicit ok: false (or vice versa).
        success_key_names = {"success", "ok", "issuccess"}
        true_flag_tokens = {"true", "1", "yes", "y", "ok", "success", "succeeded"}
        false_flag_tokens = {"false", "0", "no", "n", "failed", "fail", "error", "ko"}
        for key, value in entries:
            if key not in success_key_names:
                continue
            flag_failed = False
            if value is False:
                flag_failed = True
            elif value is None or isinstance(value, bool):
                pass
            elif isinstance(value, (int, float)):
                flag_failed = value == 0
            elif isinstance(value, str):
                token = value.strip().lower()
                if token in false_flag_tokens or (token and token not in true_flag_tokens):
                    flag_failed = True
            else:
                flag_failed = True
            if flag_failed:
                raise AppError(
                    "urp_parse_error", "URP 問卷端點回傳錯誤資料，無法確認問卷狀態。"
                )

        error_key_names = {"error", "errors", "errormessage", "errorcode", "errcode"}

        def _error_value_failed(error_key: str, value: Any) -> bool:
            if value in (None, False, 0, "", [], {}):
                return False
            if error_key in {"errorcode", "errcode"} and isinstance(value, str):
                token = value.strip().lower()
                if token in {"", "0", "ok", "success"} or re.fullmatch(r"[+-]?0+", token):
                    return False
            return True

        if any(key in error_key_names and _error_value_failed(key, value) for key, value in entries):
            raise AppError("urp_parse_error", "URP 問卷端點回傳錯誤資料，無法確認問卷狀態。")

        # RFC 7807 / ASP.NET Core ProblemDetails, either nested or direct.
        if any(
            key in {"problem", "problemdetails", "rfc7807"}
            and value not in (None, False, "", [], {})
            for key, value in entries
        ) or (
            "type" in normalized_keys
            and any(
                key in normalized_keys
                for key in ("title", "detail", "status", "instance", "traceid")
            )
        ):
            raise AppError("urp_parse_error", "URP 問卷端點回傳錯誤資料，無法確認問卷狀態。")

        numeric_status_key_names = {
            "code",
            "status",
            "statuscode",
            "httpstatus",
            "httpcode",
        }
        status_success_tokens = {"ok", "success", "succeeded", "true"}
        for key, value in entries:
            if key not in numeric_status_key_names:
                continue
            failed = False
            if isinstance(value, bool):
                failed = value is False
            elif isinstance(value, (int, float)):
                failed = not (value == 0 or 200 <= value < 300)
            elif isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in status_success_tokens:
                    failed = False
                elif re.fullmatch(r"[+-]?[0-9]+", lowered):
                    numeric = int(lowered)
                    failed = not (numeric == 0 or 200 <= numeric < 300)
                elif lowered:
                    failed = True
            elif value is not None:
                failed = True
            if failed:
                raise AppError(
                    "urp_parse_error", "URP 問卷端點回傳錯誤資料，無法確認問卷狀態。"
                )

        lists = [
            value
            for target_key in ("items", "plans", "data")
            for key, value in entries
            if key == target_key and isinstance(value, list)
        ]
        if student_list and len(lists) > 1:
            raise AppError("urp_parse_error", "URP 回傳多個問卷清單，無法核實目前範圍。")
        if lists:
            items = lists[0]
        elif not payload and not student_list:
            items = []
        else:
            # Whitelist: a non-empty envelope without a recognized list
            # container cannot prove there are no pending surveys, even if its
            # keys look like unknown error/message fields.
            raise AppError("urp_parse_error", "URP 問卷端點回傳格式異常，無法確認問卷狀態。")
    plans = [plan for plan in (_sanitize_survey_plan(item) for item in items) if plan]
    # Gate the student page separately so the generic parser retains its
    # legacy empty-envelope behavior. A hollow target is not a questionnaire.
    if (items and not plans) or (
        student_list
        and (
            len(plans) != len(items)
            or any(not (plan.get("plan_id") or plan.get("name")) for plan in plans)
        )
    ):
        raise AppError("urp_parse_error", "URP 問卷清單缺少可辨識欄位，無法確認問卷狀態。")
    if student_list and isinstance(payload, dict):
        _check_student_survey_page(payload, len(plans))
    return plans


def ensure_json_not_error_envelope(payload: dict[str, Any], *, context: str) -> None:
    """Reject successful-looking HTTP responses that carry an application-level error."""
    entries = [
        (re.sub(r"[^a-z0-9]", "", key.casefold()), value)
        for key, value in payload.items()
        if isinstance(key, str)
    ]
    normalized_keys = {key for key, _ in entries}
    true_tokens = {"true", "1", "yes", "y", "ok", "success", "succeeded"}
    false_tokens = {"false", "0", "no", "n", "failed", "fail", "error", "ko"}

    for key, value in entries:
        if key in {"success", "ok", "issuccess"}:
            failed = False
            if value is False:
                failed = True
            elif value is None or isinstance(value, bool):
                pass
            elif isinstance(value, (int, float)):
                failed = value == 0
            elif isinstance(value, str):
                token = value.strip().lower()
                failed = token in false_tokens or (bool(token) and token not in true_tokens)
            else:
                failed = True
            if failed:
                raise AppError("urp_parse_error", f"{context}回傳錯誤資料，無法確認結果。")

        if key in {"error", "errors", "errormessage"} and value not in (
            None,
            False,
            0,
            "",
            [],
            {},
        ):
            raise AppError("urp_parse_error", f"{context}回傳錯誤資料，無法確認結果。")

        if key in {"errorcode", "errcode"} and value not in (None, False, 0, "", [], {}):
            if isinstance(value, str):
                token = value.strip().lower()
                if token in {"", "0", "ok", "success"} or re.fullmatch(r"[+-]?0+", token):
                    continue
            raise AppError("urp_parse_error", f"{context}回傳錯誤資料，無法確認結果。")

    if (
        any(
            key in {"problemdetails", "problem"} and value not in (None, False, "", [], {})
            for key, value in entries
        )
        or (
            "type" in normalized_keys
            and normalized_keys
            & {"title", "detail", "status", "instance", "traceid"}
        )
    ):
        raise AppError("urp_parse_error", f"{context}回傳錯誤資料，無法確認結果。")

    for key, value in entries:
        if key not in {"code", "status", "statuscode", "httpstatus", "httpcode"}:
            continue
        failed = False
        if value is None:
            continue
        if isinstance(value, bool):
            failed = value is False
        elif isinstance(value, (int, float)):
            failed = not (value == 0 or 200 <= value < 300)
        elif isinstance(value, str):
            token = value.strip().lower()
            if not token or token in {"ok", "success", "succeeded", "true"}:
                failed = False
            elif re.fullmatch(r"[+-]?[0-9]+", token):
                numeric = int(token)
                failed = not (numeric == 0 or 200 <= numeric < 300)
            else:
                failed = True
        else:
            failed = True
        if failed:
            raise AppError("urp_parse_error", f"{context}回傳錯誤資料，無法確認結果。")


def parse_course_selection_step(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise AppError("unexpected_upstream_schema", "URP 選課階段資料格式異常。")
    ensure_json_not_error_envelope(payload, context="URP 選課階段")
    selection_fields = {
        "SemeYear",
        "SemeSter",
        "ScasNo",
        "StepNo",
        "StepEnterType",
        "ScasTitle",
        "StepTitle",
        "StepStatus",
        "StepStartDate",
        "StepEndDate",
        "IsInClassSelectStep",
        "UserTime",
        "UserLimit",
        "ScasAnnouncement",
        "StepAnnouncement",
        "ScasStepTargetDtos",
    }
    if not selection_fields.intersection(payload):
        raise AppError(
            "unexpected_upstream_schema",
            "URP 選課階段資料缺少可解析欄位，無法確認目前選課狀態。",
        )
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
