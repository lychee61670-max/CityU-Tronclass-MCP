"""Synthetic, in-memory PDF checks for merged cells and changed layouts."""

from io import BytesIO

import httpx
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from cityu_tronclass_mcp.campus_notices import search_campus_notices
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.faculty_exams import parse_exam_table

_LABEL = "2030-2031學年第一學期BBA日間期末考試週時間表.pdf"


def synthetic_exam_pdf(
    *,
    omit="",
    room="G777",
    day="2030/12/20",
    interval="17:00-19:00",
    programme="BBACF",
    subject="測試科目 (BA919)",
):
    writer = PdfWriter()
    page = writer.add_blank_page(width=620, height=820)
    # Generate embedded ToUnicode codes to avoid relying on installed CJK fonts.
    codes = {}
    ops = []

    def show(x, y, text):
        encoded = "".join(f"{codes.setdefault(char, len(codes) + 1):02x}" for char in text)
        ops.append(f"BT /F1 8 Tf 1 0 0 1 {x} {y} Tm <{encoded}> Tj ET")

    show(30, 795, "2030/2031學年第一學期商學院工商管理學士 (日間班) 期末考試週時間表")
    for i, title in enumerate(("考試日期", "時間", "課程", "考試班別", "科目", "考試地點")):
        show(i * 100 + 22, 765, title)
    for x in range(10, 611, 100):
        ops.append(f"{x} 680 1 100 re f")
    ops.extend(["10 750 600 1 re f", "10 680 600 1 re f", "310 715 100 1 re f"])
    if omit != "divider":
        ops.append("510 715 m 610 715 l 610 716 l 510 716 l h f")
    show(20, 712, day)
    show(120, 712, interval)
    show(220, 712, programme)
    show(320, 732, "1A+1B")
    show(320, 700, "1C")
    show(420, 712, subject)
    show(520, 732, "T101")
    if omit != "room":
        show(520, 700, room)
    if omit == "last_block":
        show(120, 670, "19:00-21:00")
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    cmap = DecodedStreamObject()
    mappings = "\n".join(f"<{number:02X}> <{ord(char):04X}>" for char, number in codes.items())
    cmap.set_data(
        f"1 begincodespacerange\n<00> <FF>\nendcodespacerange\n{len(codes)} beginbfchar\n{mappings}\nendbfchar\n".encode()
    )
    font[NameObject("/ToUnicode")] = cmap
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    content = DecodedStreamObject()
    content.set_data("\n".join(ops).encode())
    page[NameObject("/Contents")] = content
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_merged_subject_with_multiple_classrooms():
    result = parse_exam_table(synthetic_exam_pdf(), "BBA", _LABEL)
    assert result["count"] == 2 and result["page"] == 1 and result["semester"] == 1
    assert result["academic_year"] == "2030/2031" and result["timezone"] == "Asia/Macau"
    first, second = result["entries"]
    assert first["date"] == second["date"] == "2030-12-20"
    assert first["course_code"] == second["course_code"] == "BA919"
    assert first["start_time"] == "17:00" and first["end_time"] == "19:00"
    assert [(item["class_label"], item["location"]) for item in result["entries"]] == [
        ("1A+1B", "T101"),
        ("1C", "G777"),
    ]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"omit": "room"},
        {"omit": "divider"},
        {"omit": "last_block"},
        {"room": "ROOM UNKNOWN"},
        {"day": "2030/13/99"},
        {"day": "2021/09/01"},
        {"interval": "19:00-18:00"},
        {"interval": "17:00-25:00"},
        {"programme": "MBACF"},
        {"programme": "BBACN"},
        {"subject": "測試 (MA9999)"},
        {"subject": "測試 (BA0001)"},
        {"subject": "測試 BA002 BA004"},
    ],
)
def test_no_partial_grid_when_a_single_cell_changes(kwargs):
    with pytest.raises(AppError) as exc:
        parse_exam_table(synthetic_exam_pdf(**kwargs), "BBA", _LABEL)
    assert exc.value.code == "exam_layout_unverified"


def test_programme_and_term_must_match_the_linked_schedule():
    data = synthetic_exam_pdf()
    with pytest.raises(AppError):
        parse_exam_table(data, "MBA", _LABEL)
    with pytest.raises(AppError):
        parse_exam_table(data, "BBA", _LABEL.replace("第一", "第二"))
    with pytest.raises(AppError):
        parse_exam_table(data, "BBA", _LABEL.replace("日間", "夜間"))


def test_explicit_exam_request_fetches_exactly_one_document_and_retains_stage_conflict():
    base = "https://fob.cityu.edu.mo/notice"
    attachment = "/uploads/ueditor/file/20301010/12345678.pdf"
    heading = "第一段考試通知"
    listing = f'<div id="content"><div class="list-layout"><p class="title"><a href="{base}/90">{heading}</a></p></div></div>'
    body = f'<div id="content"><h2 class="page-title">{heading}</h2><article class="enter-content"><p>第4段考試</p><a href="{attachment}">{_LABEL}</a></article></div>'
    mapping = {
        base: listing.encode(),
        base + "/90": body.encode(),
        "https://fob.cityu.edu.mo" + attachment: synthetic_exam_pdf(),
    }
    seen = []

    def serve(req):
        seen.append(str(req.url))
        assert not {"cookie", "authorization"} & set(req.headers)
        return httpx.Response(200, content=mapping[seen[-1]], headers={"set-cookie": "test=hidden; Path=/"})

    result = search_campus_notices(
        source="business", notice_id="90", exam_programme="BBA", transport=httpx.MockTransport(serve)
    )
    assert list(mapping) == seen
    assert result["exam_schedule"]["stage_conflict"] == [1, 4]
    assert result["exam_schedule"]["count"] == 2
    assert result["exam_schedule"]["status"] == "parsed"
