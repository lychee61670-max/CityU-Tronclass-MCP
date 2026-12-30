"""Conservative extraction of public Faculty of Business final-exam grids.

Dates, times and subjects occupy merged cells. Each class/room pair is one
output row. Never assign a subject or a time by nearest text baseline.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from datetime import date, time
from io import BytesIO
from itertools import pairwise
from typing import Any
from unicodedata import normalize

from pypdf import PdfReader
from pypdf.generic import ContentStream, NameObject, NumberObject

from .config import DEFAULT_TIMEZONE
from .errors import AppError

_HEADERS = ("考試日期", "時間", "課程", "考試班別", "科目", "考試地點")
_TERM = re.compile(r"(20\d\d)[/-](20\d\d)學年第([一二])學期")
_CLOCK = r"\d\d:\d\d-\d\d:\d\d"
_ROOM = r"[A-Z]{1,4}[0-9]{2,4}[A-Z]?"
_Run = tuple[float, float, str]
_Rect = tuple[float, float, float, float]


def _read_geometry(data: bytes) -> tuple[list[_Run], list[_Rect]]:
    """Return glyph anchors and table rules in PDF points with y increasing down."""
    if not data.startswith(b"%PDF-") or len(data) > 3 * 1024**2:
        raise ValueError
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted or len(reader.pages) != 1:
        raise ValueError
    page = reader.pages[0]
    if page.rotation:
        raise ValueError
    # Preserve font decoding while separating adjacent text placements. Without
    # a flush, pypdf sometimes combines e.g. programme, time and half of a year.
    # The identity transforms exist only in this in-memory extraction stream.
    stream = ContentStream(page["/Contents"], reader, forced_encoding="bytes")
    if len(stream.operations) > 20_000:
        raise ValueError
    operations = []
    identity = [NumberObject(i) for i in (1, 0, 0, 1, 0, 0)]
    for args, op in stream.operations:
        operations.append((args, op))
        if op in (b"Tm", b"Td", b"TD", b"T*"):
            operations.append((identity, b"cm"))
    stream.operations = operations
    page[NameObject("/Contents")] = stream
    runs: list[_Run] = []
    rects: list[_Rect] = []
    path: list[tuple[float, float]] = []

    def point(cm, x, y):
        return (x * cm[0] + y * cm[2] + cm[4], -(x * cm[1] + y * cm[3] + cm[5]))

    def add_rect(start, end):
        x1, y1 = start
        x2, y2 = end
        rects.append((min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)))

    def geometry(op, args, cm, tm):
        if op == b"re":
            x, y, w, h = map(float, args)
            add_rect(point(cm, x, y), point(cm, x + w, y + h))
        elif op in (b"m", b"l"):
            if op == b"m":
                path.clear()
            path.append(point(cm, *map(float, args)))
        elif op == b"h" and len(path) == 4:
            add_rect(path[0], path[2])
            path.clear()

    def text(value, cm, tm, font, size):
        if value.strip():
            runs.append((*point(cm, tm[4], tm[5]), normalize("NFKC", value.strip()).replace("㇐", "一")))

    page.extract_text(visitor_operand_before=geometry, visitor_text=text)
    if len(runs) > 2000 or len(rects) > 2000:
        raise ValueError
    return sorted(runs, key=lambda v: (v[1], v[0])), rects


def _cells(runs: list[_Run], rects: list[_Rect]) -> tuple[str, list[list[str]]]:
    headers = [(x, y, text) for x, y, text in runs if text in _HEADERS]
    if tuple(t for _, _, t in headers) != _HEADERS or len({round(y) for _, y, _ in headers}) != 1:
        raise ValueError
    xs = [x for x, _, _ in headers]
    top = headers[0][1]
    title = "".join(t for _, y, t in runs if y < top)
    # Require one vertical rule between every pair of headers, and detect each
    # column's own horizontal boundaries. Missing rules must not merge courses.
    vertical = [(x + r) / 2 for x, y, r, b in rects if 0 < r - x < 2 and y < top < b]
    dividers = []
    for left, right in pairwise(xs):
        (divider,) = [x for x in vertical if left < x < right]
        dividers.append(divider)
    cuts = [
        sorted(
            {round((y + b) / 2, 2) for left, y, r, b in rects if left < x < r and 0 < b - y < 2 and y > top}
        )
        for x in xs
    ]
    class_cuts = cuts[3]
    if (
        not 2 <= len(class_cuts) <= 100
        or class_cuts != cuts[5]
        or any(
            not col or col[0] != class_cuts[0] or col[-1] != class_cuts[-1] or not set(col) <= set(class_cuts)
            for col in cuts
        )
    ):
        raise ValueError
    cells: dict[tuple[int, int], list[str]] = {}

    def put(col: int, y: float, text: str) -> None:
        cells.setdefault((col, bisect_right(cuts[col], y)), []).append(text)

    for x, y, text in runs:
        if not class_cuts[0] < y < class_cuts[-1]:
            # A missing top/bottom rule can otherwise silently drop an entire
            # exam block while the rest of the grid still looks consistent.
            if y > top and re.search(rf"{_CLOCK}|[MB]BAC[FN]|(?:BA\d{{3}}|MA\d{{4}})\b", text):
                raise ValueError
            continue
        col = bisect_right(dividers, x)
        # A few printed rows use a single kerning array spanning two columns.
        # Split only the unambiguous date+time/programme or class+room pair.
        if col == 0 and (match := re.fullmatch(rf"(\d{{4}}/\d\d/\d\d) ({_CLOCK}|[MB]BAC[FN])", text)):
            put(0, y, match[1])
            put(1 if ":" in match[2] else 2, y, match[2])
        elif col == 3 and (match := re.fullmatch(rf"(.+) ({_ROOM})", text)):
            put(3, y, match[1])
            put(5, y, match[2])
        else:
            put(col, y, text)
    rows = []
    for y in class_cuts[:-1]:
        row = []
        for col, boundaries in enumerate(cuts):
            values = cells.get((col, bisect_right(boundaries, y)), [])
            row.append((" " if col in (4, 5) else "").join(values))
        if any(row):
            if not all(row):
                raise ValueError
            rows.append(row)
    if not rows:
        raise ValueError
    return title, rows


def _parse_row(row: list[str], programme: str, years: tuple[int, int]) -> dict[str, Any]:
    raw_date, interval, codes, classes, subject, room = row
    parts = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})|(\d{4})年(\d{1,2})月(\d{1,2})日", raw_date)
    if not parts or not re.fullmatch(_CLOCK, interval):
        raise ValueError
    day = date(*(int(i) for i in parts.groups() if i))
    start, end = interval.split("-")
    if day.year not in years or time.fromisoformat(start) >= time.fromisoformat(end):
        raise ValueError
    codes = codes.replace(" ", "")
    if not all(re.fullmatch(programme + r"C[FN]", code) for code in codes.split(",")):
        raise ValueError
    if not re.fullmatch(
        r"(?:[1-9][A-Za-z](?:\(\d{1,3}\))?|夜間)(?:[+,](?:[1-9][A-Za-z](?:\(\d{1,3}\))?|夜間))*,?", classes
    ):
        raise ValueError
    if not re.fullmatch(rf"(?:金龍校區 )?{_ROOM}|展覽廳(?: \(CLG201A&B\)| Exhibition Hall)?", room):
        raise ValueError
    course_codes = re.findall(r"(?<![A-Za-z0-9])(?:BA\d{3}|MA\d{4})(?![A-Za-z0-9])", subject)
    if (
        len(course_codes) > 1
        or (not course_codes and codes != "BBACN")
        or (course_codes and not course_codes[0].startswith(programme[0] + "A"))
        or not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 ()&-]{2,140}", subject)
        or not re.search(r"[\u3400-\u9fff]", subject)
    ):
        raise ValueError
    subject = re.sub(r"\s*\(\s*(BA\d{3})\s*\)", r" (\1)", subject)
    return {
        "date": day.isoformat(),
        "start_time": start,
        "end_time": end,
        "programme_codes": codes.split(","),
        "class_label": classes,
        "subject": subject,
        "course_code": course_codes[0] if course_codes else None,
        "location": room,
    }


def parse_exam_table(data: bytes, programme: str, label: str) -> dict[str, Any]:
    """Accept only an intact six-column grid for the selected programme and term."""
    try:
        title, rows = _cells(*_read_geometry(data))
        term = _TERM.search(title)
        linked_term = _TERM.search(normalize("NFKC", label))
        degree = {"BBA": "學士", "MBA": "碩士"}[programme]
        if (
            not term
            or not linked_term
            or term.groups() != linked_term.groups()
            or "商學院工商管理" + degree not in title
            or "期末考試" not in title
            or ("夜間" in label) != ("夜間" in title)
        ):
            raise ValueError
        years = (int(term[1]), int(term[2]))
        if years[1] != years[0] + 1:
            raise ValueError
        entries = [_parse_row(row, programme, years) for row in rows]
        if programme == "BBA":
            expected = ["BBACN"] if "夜間" in title else ["BBACF"]
            if any(item["programme_codes"] != expected for item in entries):
                raise ValueError
    except Exception as exc:
        # Different PDF generators and versions of pypdf raise different errors.
        # Never relay PDF content, guess missing cells or return a partial table.
        raise AppError("exam_layout_unverified", "無法核實整份考試表，請開啟學院原附件。") from exc
    return {
        "status": "parsed",
        "academic_year": f"{years[0]}/{years[1]}",
        "semester": {"一": 1, "二": 2}[term[3]],
        "page": 1,
        "timezone": DEFAULT_TIMEZONE,
        "count": len(entries),
        "entries": entries,
    }
